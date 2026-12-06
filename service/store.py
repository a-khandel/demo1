"""Durable state for the memory service: items, tombstones, lineage, summaries and work queues.

Everything lives in one SQLite database in WAL mode with synchronous=FULL, so a committed
write survives SIGKILL. Writes are serialized through one lock; reads use per-thread
connections and see a consistent snapshot.

Data model
- items: the latest accepted version of every source item, plus the user-delete tombstone
  (`user_deleted_version`) and a `needs_extract` flag that doubles as the durable extract queue.
- facts: one row per (user, fact_key) with a stable memory ID derived from both.
- edges: lineage. One row per (user, fact_key, source, item) for the item's extracted version.
  An atomic memory is live while it has at least one edge from a connected source.
- disconnected: sources that are hidden. Their edges stay, so reconnect needs no re-extraction.
- summaries: one row per (user, topic) with the fact_keys it merged. Reads hide a summary as
  soon as any of its members is no longer live, so forgetting is clean before it is rebuilt.
- dirty_topics: the durable consolidate queue. `gen` increases on every change to a topic so
  a slow consolidate cannot commit a result for a fact set that has since changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

from memkit import core

POLICIES = ("permanent", "newer_version_restores")
CONSOLIDATE_DEBOUNCE_S = float(os.environ.get("CONSOLIDATE_DEBOUNCE_S", "0.3"))
_ID = re.compile(r"^[A-Za-z0-9-]+$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    user_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    kind TEXT NOT NULL,
    content TEXT,
    user_deleted_version INTEGER,
    needs_extract INTEGER NOT NULL DEFAULT 0,
    seq INTEGER NOT NULL,
    PRIMARY KEY (user_id, source_id, item_id)
);
CREATE INDEX IF NOT EXISTS items_pending ON items (needs_extract, seq);
CREATE TABLE IF NOT EXISTS facts (
    user_id TEXT NOT NULL,
    fact_key TEXT NOT NULL,
    id TEXT NOT NULL,
    topic TEXT NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (user_id, fact_key)
);
CREATE INDEX IF NOT EXISTS facts_topic ON facts (user_id, topic);
CREATE TABLE IF NOT EXISTS edges (
    user_id TEXT NOT NULL,
    fact_key TEXT NOT NULL,
    source_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    PRIMARY KEY (user_id, fact_key, source_id, item_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS edges_item ON edges (user_id, source_id, item_id);
CREATE TABLE IF NOT EXISTS disconnected (
    user_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    PRIMARY KEY (user_id, source_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS summaries (
    user_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    id TEXT NOT NULL,
    text TEXT NOT NULL,
    fact_keys TEXT NOT NULL,
    PRIMARY KEY (user_id, topic)
);
CREATE TABLE IF NOT EXISTS dirty_topics (
    user_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    gen INTEGER NOT NULL,
    due_at REAL NOT NULL,
    PRIMARY KEY (user_id, topic)
);
CREATE TABLE IF NOT EXISTS extract_cache (content_hash TEXT PRIMARY KEY, facts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS consolidate_cache (keys_hash TEXT PRIMARY KEY, text TEXT NOT NULL);
"""


@dataclass(frozen=True)
class ExtractJob:
    user_id: str
    source_id: str
    item_id: str
    version: int

    @property
    def lane(self) -> tuple[str, str]:
        return (self.user_id, self.source_id)


@dataclass(frozen=True)
class TopicJob:
    user_id: str
    topic: str
    due_at: float


@dataclass(frozen=True)
class TopicState:
    gen: int
    facts: list[dict]  # live atomic facts of the topic, as extract() returned them
    summary_keys: frozenset[str] | None  # fact_keys of the stored summary, if any


@dataclass
class _UserView:
    memories: list[dict]  # sorted by id
    by_id: dict[str, dict]
    vectors: list[tuple[float, ...]]


def _hash(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def atomic_id(user_id: str, fact_key: str) -> str:
    return "mem_" + _hash("atomic", user_id, fact_key)[:20]


def summary_id(user_id: str, topic: str) -> str:
    return "sum_" + _hash("summary", user_id, topic)[:20]


@lru_cache(maxsize=200_000)
def embedding(text: str) -> tuple[float, ...]:
    return tuple(core.embed(text))


def validate_event(event: object) -> dict:
    """Raise ValueError if the event is malformed; return it otherwise."""
    if not isinstance(event, dict):
        raise ValueError("event must be a JSON object")
    for field in ("user_id", "source_id", "item_id"):
        value = event.get(field)
        if not isinstance(value, str) or not _ID.match(value):
            raise ValueError(f"`{field}` must be a string of letters, digits and -")
    version = event.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ValueError("`version` must be a positive integer")
    if event.get("kind") not in ("upsert", "delete"):
        raise ValueError("`kind` must be upsert or delete")
    if event["kind"] == "upsert" and not isinstance(event.get("content"), str):
        raise ValueError("`content` is required for upsert")
    return event


def validate_id(value: object, field: str) -> str:
    if not isinstance(value, str) or not _ID.match(value):
        raise ValueError(f"`{field}` must be a string of letters, digits and -")
    return value


class Store:
    def __init__(self, path: str | None = None, policy: str = "permanent"):
        if policy not in POLICIES:
            raise ValueError(f"redelete_policy must be one of {POLICIES}, got {policy!r}")
        self.path = path or os.environ.get("DB_PATH", "/data/memkit.db")
        self.policy = policy
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.Lock()
        self._seq = 0
        self._listeners: list[Callable[[str, object], None]] = []
        # Per-user read cache, invalidated by a generation counter bumped after each commit.
        self._gen: dict[str, int] = {}
        self._views: dict[str, tuple[int, _UserView]] = {}
        self._views_lock = threading.Lock()

        conn = self._conn()
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM items").fetchone()
        self._seq = max(row[0], time.time_ns())

    # ---- plumbing -------------------------------------------------------------------------

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, isolation_level=None, timeout=30, check_same_thread=False)
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA busy_timeout=30000")
            self._local.conn = conn
        return conn

    def subscribe(self, listener: Callable[[str, object], None]) -> None:
        """listener(kind, job) is called after commit with ("extract", ExtractJob) or ("topic", TopicJob)."""
        self._listeners.append(listener)

    def _notify(self, jobs: list[tuple[str, object]]) -> None:
        for kind, job in jobs:
            for listener in self._listeners:
                listener(kind, job)

    def _next_seq(self) -> int:
        self._seq = max(self._seq + 1, time.time_ns())
        return self._seq

    def _write(self, users: set[str], fn: Callable[[sqlite3.Connection, list], object]) -> object:
        """Run fn(conn, jobs) in one durable transaction, then invalidate caches and notify."""
        jobs: list[tuple[str, object]] = []
        with self._write_lock:
            conn = self._conn()
            conn.execute("BEGIN IMMEDIATE")
            try:
                result = fn(conn, jobs)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            with self._views_lock:
                for user in users:
                    self._gen[user] = self._gen.get(user, 0) + 1
        self._notify(jobs)
        return result

    def _mark_dirty(self, conn: sqlite3.Connection, jobs: list, user_id: str, topics: set[str]) -> None:
        due = time.time() + CONSOLIDATE_DEBOUNCE_S
        for topic in topics:
            # gen increments on every change; due_at is kept so bursts cannot postpone a rebuild forever.
            conn.execute(
                "INSERT INTO dirty_topics (user_id, topic, gen, due_at) VALUES (?, ?, 1, ?) "
                "ON CONFLICT (user_id, topic) DO UPDATE SET gen = gen + 1",
                (user_id, topic, due),
            )
            jobs.append(("topic", TopicJob(user_id, topic, due)))

    def _purge_item(self, conn: sqlite3.Connection, jobs: list, user_id: str, source_id: str, item_id: str) -> None:
        topics = {
            row[0]
            for row in conn.execute(
                "SELECT f.topic FROM edges e JOIN facts f ON f.user_id = e.user_id AND f.fact_key = e.fact_key "
                "WHERE e.user_id = ? AND e.source_id = ? AND e.item_id = ?",
                (user_id, source_id, item_id),
            )
        }
        conn.execute(
            "DELETE FROM edges WHERE user_id = ? AND source_id = ? AND item_id = ?", (user_id, source_id, item_id)
        )
        self._mark_dirty(conn, jobs, user_id, topics)

    def _source_topics(self, conn: sqlite3.Connection, user_id: str, source_id: str) -> set[str]:
        return {
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT f.topic FROM edges e JOIN facts f ON f.user_id = e.user_id AND f.fact_key = e.fact_key "
                "WHERE e.user_id = ? AND e.source_id = ?",
                (user_id, source_id),
            )
        }

    # ---- writes from the API --------------------------------------------------------------

    def ingest_event(self, event: dict) -> bool:
        """Apply one source event. Returns False if it was ignored (stale, duplicate or forgotten)."""
        validate_event(event)
        user_id, source_id, item_id = event["user_id"], event["source_id"], event["item_id"]
        version, kind = event["version"], event["kind"]

        def apply(conn: sqlite3.Connection, jobs: list) -> bool:
            row = conn.execute(
                "SELECT version, user_deleted_version FROM items WHERE user_id = ? AND source_id = ? AND item_id = ?",
                (user_id, source_id, item_id),
            ).fetchone()
            if row is not None:
                current, tombstone = row
                if version <= current:
                    return False
                if tombstone is not None and (self.policy == "permanent" or version <= tombstone):
                    return False
            if kind == "upsert":
                conn.execute(
                    "INSERT INTO items (user_id, source_id, item_id, version, kind, content, user_deleted_version, "
                    "needs_extract, seq) VALUES (?, ?, ?, ?, 'upsert', ?, NULL, 1, ?) "
                    "ON CONFLICT (user_id, source_id, item_id) DO UPDATE SET version = excluded.version, "
                    "kind = 'upsert', content = excluded.content, user_deleted_version = NULL, needs_extract = 1, "
                    "seq = excluded.seq",
                    (user_id, source_id, item_id, version, event["content"], self._next_seq()),
                )
                # Old edges stay until the new version is extracted, so unchanged facts never flicker.
                jobs.append(("extract", ExtractJob(user_id, source_id, item_id, version)))
            else:
                conn.execute(
                    "INSERT INTO items (user_id, source_id, item_id, version, kind, content, user_deleted_version, "
                    "needs_extract, seq) VALUES (?, ?, ?, ?, 'delete', NULL, NULL, 0, ?) "
                    "ON CONFLICT (user_id, source_id, item_id) DO UPDATE SET version = excluded.version, "
                    "kind = 'delete', content = NULL, user_deleted_version = NULL, needs_extract = 0",
                    (user_id, source_id, item_id, version, self._next_seq()),
                )
                self._purge_item(conn, jobs, user_id, source_id, item_id)
            return True

        return bool(self._write({user_id}, apply))

    def user_delete(self, user_id: str, source_id: str, item_id: str) -> None:
        """Forget an item: tombstone it and purge its lineage in the same transaction."""
        for value, field in ((user_id, "user_id"), (source_id, "source_id"), (item_id, "item_id")):
            validate_id(value, field)

        def apply(conn: sqlite3.Connection, jobs: list) -> None:
            row = conn.execute(
                "SELECT version, user_deleted_version FROM items WHERE user_id = ? AND source_id = ? AND item_id = ?",
                (user_id, source_id, item_id),
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO items (user_id, source_id, item_id, version, kind, content, user_deleted_version, "
                    "needs_extract, seq) VALUES (?, ?, ?, 0, 'delete', NULL, 0, 0, ?)",
                    (user_id, source_id, item_id, self._next_seq()),
                )
                return
            conn.execute(
                "UPDATE items SET user_deleted_version = ?, content = NULL, needs_extract = 0 "
                "WHERE user_id = ? AND source_id = ? AND item_id = ?",
                (row[0], user_id, source_id, item_id),
            )
            self._purge_item(conn, jobs, user_id, source_id, item_id)

        self._write({user_id}, apply)

    def disconnect(self, user_id: str, source_id: str) -> None:
        validate_id(user_id, "user_id")
        validate_id(source_id, "source_id")

        def apply(conn: sqlite3.Connection, jobs: list) -> None:
            cur = conn.execute("INSERT OR IGNORE INTO disconnected VALUES (?, ?)", (user_id, source_id))
            if cur.rowcount:
                self._mark_dirty(conn, jobs, user_id, self._source_topics(conn, user_id, source_id))

        self._write({user_id}, apply)

    def connect(self, user_id: str, source_id: str) -> None:
        validate_id(user_id, "user_id")
        validate_id(source_id, "source_id")

        def apply(conn: sqlite3.Connection, jobs: list) -> None:
            cur = conn.execute("DELETE FROM disconnected WHERE user_id = ? AND source_id = ?", (user_id, source_id))
            if cur.rowcount:
                self._mark_dirty(conn, jobs, user_id, self._source_topics(conn, user_id, source_id))

        self._write({user_id}, apply)

    # ---- reads for the API ----------------------------------------------------------------

    def _view(self, user_id: str) -> _UserView:
        with self._views_lock:
            gen = self._gen.get(user_id, 0)
            cached = self._views.get(user_id)
        if cached is not None and cached[0] == gen:
            return cached[1]
        view = self._build_view(user_id)
        with self._views_lock:
            self._views[user_id] = (gen, view)
        return view

    def _build_view(self, user_id: str) -> _UserView:
        conn = self._conn()
        conn.execute("BEGIN")
        try:
            edge_rows = conn.execute(
                "SELECT f.fact_key, f.id, f.topic, f.text, e.source_id, e.item_id "
                "FROM edges e JOIN facts f ON f.user_id = e.user_id AND f.fact_key = e.fact_key "
                "WHERE e.user_id = ? AND e.source_id NOT IN (SELECT source_id FROM disconnected WHERE user_id = ?)",
                (user_id, user_id),
            ).fetchall()
            summary_rows = conn.execute(
                "SELECT id, topic, text, fact_keys FROM summaries WHERE user_id = ?", (user_id,)
            ).fetchall()
        finally:
            conn.execute("COMMIT")

        atomics: dict[str, dict] = {}
        for fact_key, memory_id, topic, text, source_id, item_id in edge_rows:
            memory = atomics.get(fact_key)
            if memory is None:
                memory = atomics[fact_key] = {
                    "id": memory_id,
                    "kind": "atomic",
                    "topic": topic,
                    "text": text,
                    "fact_key": fact_key,
                    "lineage": {"items": [], "memories": []},
                }
            memory["lineage"]["items"].append({"source_id": source_id, "item_id": item_id})

        memories = list(atomics.values())
        for memory_id, topic, text, fact_keys_json in summary_rows:
            keys = json.loads(fact_keys_json)
            # Hide a summary the moment any member stops being live: its text would leak forgotten facts.
            if len(keys) < core.MIN_FACTS_PER_SUMMARY or any(k not in atomics for k in keys):
                continue
            items = {(i["source_id"], i["item_id"]) for k in keys for i in atomics[k]["lineage"]["items"]}
            memories.append(
                {
                    "id": memory_id,
                    "kind": "summary",
                    "topic": topic,
                    "text": text,
                    "lineage": {
                        "items": [{"source_id": s, "item_id": i} for s, i in sorted(items)],
                        "memories": sorted(atomics[k]["id"] for k in keys),
                    },
                }
            )
        memories.sort(key=lambda m: m["id"])
        return _UserView(
            memories=memories,
            by_id={m["id"]: m for m in memories},
            vectors=[embedding(m["text"]) for m in memories],
        )

    def recall(self, user_id: str, query: str, k: int = 10) -> list[dict]:
        k = max(1, min(int(k), 100))
        view = self._view(user_id)
        q = embedding(query)
        scored = [(sum(a * b for a, b in zip(q, vec)), i) for i, vec in enumerate(view.vectors)]
        scored.sort(key=lambda pair: (-pair[0], view.memories[pair[1]]["id"]))
        return [dict(view.memories[i], score=round(score, 6)) for score, i in scored[:k]]

    def list_memories(self, user_id: str, limit: int = 500, cursor: str | None = None) -> tuple[list[dict], str | None]:
        """Returns (page, next_cursor). The cursor is an offset into an ID-sorted list."""
        limit = max(1, min(int(limit), 5000))
        offset = int(cursor) if cursor else 0
        memories = self._view(user_id).memories
        page = memories[offset : offset + limit]
        nxt = offset + limit
        return page, (str(nxt) if nxt < len(memories) else None)

    def get_memory(self, user_id: str, memory_id: str) -> dict | None:
        return self._view(user_id).by_id.get(memory_id)

    def queue_depths(self) -> dict:
        conn = self._conn()
        return {
            "pending_extractions": conn.execute("SELECT COUNT(*) FROM items WHERE needs_extract = 1").fetchone()[0],
            "dirty_topics": conn.execute("SELECT COUNT(*) FROM dirty_topics").fetchone()[0],
        }

    # ---- work queue for the worker --------------------------------------------------------

    def pending_extractions(self) -> list[ExtractJob]:
        rows = self._conn().execute(
            "SELECT user_id, source_id, item_id, version FROM items WHERE needs_extract = 1 ORDER BY seq"
        ).fetchall()
        return [ExtractJob(*row) for row in rows]

    def pending_topics(self) -> list[TopicJob]:
        rows = self._conn().execute("SELECT user_id, topic, due_at FROM dirty_topics").fetchall()
        return [TopicJob(*row) for row in rows]

    def extraction_input(self, job: ExtractJob) -> str | None:
        """The content to extract, or None if the job is stale (newer version, deleted or done)."""
        row = self._conn().execute(
            "SELECT content FROM items WHERE user_id = ? AND source_id = ? AND item_id = ? AND version = ? "
            "AND needs_extract = 1 AND kind = 'upsert' AND user_deleted_version IS NULL",
            (job.user_id, job.source_id, job.item_id, job.version),
        ).fetchone()
        return row[0] if row else None

    def cached_extraction(self, content: str) -> list[dict] | None:
        row = self._conn().execute(
            "SELECT facts FROM extract_cache WHERE content_hash = ?", (_hash(content),)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def save_extraction(self, content: str, facts: list[dict]) -> None:
        with self._write_lock:
            self._conn().execute(
                "INSERT OR REPLACE INTO extract_cache VALUES (?, ?)", (_hash(content), json.dumps(facts))
            )

    def commit_extraction(self, job: ExtractJob, facts: list[dict]) -> bool:
        """Replace the item's lineage edges with `facts` if the job is still current. Returns success."""
        user_id = job.user_id

        def apply(conn: sqlite3.Connection, jobs: list) -> bool:
            current = conn.execute(
                "SELECT 1 FROM items WHERE user_id = ? AND source_id = ? AND item_id = ? AND version = ? "
                "AND needs_extract = 1 AND kind = 'upsert' AND user_deleted_version IS NULL",
                (user_id, job.source_id, job.item_id, job.version),
            ).fetchone()
            if current is None:
                return False  # a newer version, a delete or a duplicate job got here first
            old = {
                row[0]: row[1]
                for row in conn.execute(
                    "SELECT e.fact_key, f.topic FROM edges e JOIN facts f "
                    "ON f.user_id = e.user_id AND f.fact_key = e.fact_key "
                    "WHERE e.user_id = ? AND e.source_id = ? AND e.item_id = ?",
                    (user_id, job.source_id, job.item_id),
                )
            }
            new = {f["fact_key"]: f for f in facts}
            for fact_key, fact in new.items():
                conn.execute(
                    "INSERT OR IGNORE INTO facts (user_id, fact_key, id, topic, text) VALUES (?, ?, ?, ?, ?)",
                    (user_id, fact_key, atomic_id(user_id, fact_key), fact["topic"], fact["text"]),
                )
            touched: set[str] = set()
            for fact_key in old.keys() - new.keys():
                conn.execute(
                    "DELETE FROM edges WHERE user_id = ? AND fact_key = ? AND source_id = ? AND item_id = ?",
                    (user_id, fact_key, job.source_id, job.item_id),
                )
                touched.add(old[fact_key])
            for fact_key in new.keys() - old.keys():
                conn.execute(
                    "INSERT OR IGNORE INTO edges VALUES (?, ?, ?, ?)", (user_id, fact_key, job.source_id, job.item_id)
                )
                touched.add(new[fact_key]["topic"])
            conn.execute(
                "UPDATE items SET needs_extract = 0 WHERE user_id = ? AND source_id = ? AND item_id = ?",
                (user_id, job.source_id, job.item_id),
            )
            self._mark_dirty(conn, jobs, user_id, touched)
            return True

        return bool(self._write({user_id}, apply))

    def topic_state(self, user_id: str, topic: str) -> TopicState | None:
        """Snapshot of a dirty topic, or None if it is no longer dirty."""
        conn = self._conn()
        conn.execute("BEGIN")
        try:
            dirty = conn.execute(
                "SELECT gen FROM dirty_topics WHERE user_id = ? AND topic = ?", (user_id, topic)
            ).fetchone()
            if dirty is None:
                return None
            facts = [
                {"fact_key": row[0], "topic": topic, "text": row[1]}
                for row in conn.execute(
                    "SELECT f.fact_key, f.text FROM facts f WHERE f.user_id = ? AND f.topic = ? AND EXISTS ("
                    "SELECT 1 FROM edges e WHERE e.user_id = f.user_id AND e.fact_key = f.fact_key "
                    "AND e.source_id NOT IN (SELECT source_id FROM disconnected WHERE user_id = ?))",
                    (user_id, topic, user_id),
                )
            ]
            summary = conn.execute(
                "SELECT fact_keys FROM summaries WHERE user_id = ? AND topic = ?", (user_id, topic)
            ).fetchone()
        finally:
            conn.execute("COMMIT")
        keys = frozenset(json.loads(summary[0])) if summary else None
        return TopicState(gen=dirty[0], facts=facts, summary_keys=keys)

    @staticmethod
    def _keys_hash(topic: str, fact_keys: list[str]) -> str:
        return _hash(topic, *sorted(fact_keys))

    def cached_summary(self, topic: str, fact_keys: list[str]) -> str | None:
        row = self._conn().execute(
            "SELECT text FROM consolidate_cache WHERE keys_hash = ?", (self._keys_hash(topic, fact_keys),)
        ).fetchone()
        return row[0] if row else None

    def save_summary_cache(self, topic: str, fact_keys: list[str], text: str) -> None:
        with self._write_lock:
            self._conn().execute(
                "INSERT OR REPLACE INTO consolidate_cache VALUES (?, ?)", (self._keys_hash(topic, fact_keys), text)
            )

    def commit_summary(self, user_id: str, topic: str, gen: int, fact_keys: list[str] | None, text: str | None) -> bool:
        """Store (or with text=None, delete) the topic's summary if the topic is unchanged since `gen`."""

        def apply(conn: sqlite3.Connection, jobs: list) -> bool:
            row = conn.execute(
                "SELECT gen FROM dirty_topics WHERE user_id = ? AND topic = ?", (user_id, topic)
            ).fetchone()
            if row is None or row[0] != gen:
                return False
            if text is None:
                conn.execute("DELETE FROM summaries WHERE user_id = ? AND topic = ?", (user_id, topic))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO summaries (user_id, topic, id, text, fact_keys) VALUES (?, ?, ?, ?, ?)",
                    (user_id, topic, summary_id(user_id, topic), text, json.dumps(sorted(fact_keys or []))),
                )
            conn.execute("DELETE FROM dirty_topics WHERE user_id = ? AND topic = ?", (user_id, topic))
            return True

        return bool(self._write({user_id}, apply))
