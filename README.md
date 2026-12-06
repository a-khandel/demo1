# Engramme take-home: memory service + statistics

**Video:** _TODO: add the unlisted link here (covers both parts)._

- Part 1, the memory service: [`service/`](service/), described below.
- Part 2, statistics: [`STATISTICS.md`](STATISTICS.md), with code in [`statistics.py`](statistics.py).
- The brief and starter kit are unchanged in [`engramme-eng-take-home 3/`](engramme-eng-take-home%203/).

## Running it

From the repo root (the harness needs `docker` on the `PATH` for the crash scenario):

```bash
docker compose up -d --build
"./engramme-eng-take-home 3/starter-kit/harness" run --scenario all
```

The harness finds `takehome.json` and `docker-compose.yml` in the current directory.

[`docker-compose.yml`](docker-compose.yml) has two services:

| Service | What it is | Survives the crash scenario? |
| --- | --- | --- |
| `memkit` | The sidecar, on port 7070, built from the starter kit | Yes. It is labelled `takehome.persistent=true`. |
| `app` | This service, on port 8080, built from [`Dockerfile`](Dockerfile) | No. The harness SIGKILLs and restarts it. |

The SQLite database is at `/data/memkit.db` on the named volume `app-data`:

- **Data survives crashes:** the volume outlives the container, so data survives every kill even though the app itself isn't labelled persistent.
- **Fresh start:** `docker compose down -v` wipes the database.

The image copies the starter kit's `memkit` package, `service/` and [`takehome.json`](takehome.json), and needs nothing from PyPI.

### Without Docker

```bash
export PYTHONPATH="$PWD/engramme-eng-take-home 3/starter-kit:$PWD"
python3 -m memkit.sidecar &
DB_PATH=/tmp/memsvc/memkit.db MEMKIT_URL=http://localhost:7070 python3 -m service.app &
cd "engramme-eng-take-home 3/starter-kit"
./harness run --scenario all --config ../../takehome.json \
  --kill-cmd "pkill -9 -f 'python3 -m service.app'" --start-cmd /path/to/start-script.sh
```

The service uses only the Python 3.10+ standard library, plus the starter kit's `memkit` package.

| Env var | Default | Meaning |
| --- | --- | --- |
| `PORT` | `8080` | HTTP port |
| `DB_PATH` | `/data/memkit.db` | SQLite file. Put it on a persistent volume. |
| `MEMKIT_URL` | `http://localhost:7070` | Sidecar |
| `MEMKIT_SLOTS` | `20` | Concurrent `extract`/`consolidate` calls |
| `CONSOLIDATE_DEBOUNCE_S` | `0.3` | How long a changed topic waits before its summary is rebuilt |
| `TAKEHOME_CONFIG` | `./takehome.json` | Where `redelete_policy` is read from |

## Results

All 8 public scenarios pass both ways:

- **Under `docker compose`:** the crash scenario used real `docker kill` SIGKILLs, 4 of them.
- **Outside Docker:** the crash scenario used `--kill-cmd`/`--start-cmd`.

The numbers below are from the run outside Docker, on a laptop:

| Scenario | Result |
| --- | --- |
| basic, dupes, reorder, cross-source, edit | PASS. Converges in 1–3 s. |
| backfill | PASS. Live events are recallable in **0.28 s** (p95) during a 3,000-item backfill. |
| delete | PASS. **0 leaks** across 4,408 read probes taken while deletes and disconnects ran. |
| crash | PASS. 4 SIGKILLs mid-run, then converges. |

A load check over HTTP with 4,000 events from 50 users at 32 concurrent requests:

- Ingest ran at **~1,240 events/s**. The floor is 200.
- Recall p95 was **72 ms** while the backlog was still being extracted. The floor is 150 ms.

This was not run at the full 200k-item, 500-user scale.

## Design

### Process and storage layout

One Python process runs a threaded HTTP server (`service/app.py`) and the background worker (`service/worker.py`). State lives in one SQLite database (`service/store.py`) in WAL mode with `synchronous=FULL`. Writes go through one lock. Reads use per-thread connections and see consistent snapshots.

Why SQLite rather than Postgres:

- It runs in-process, so there is no network hop.
- Its transactions are durable on a volume.
- Write throughput (~1,200 events/s) is far above the 200/s floor.

### Data model and lineage

| Table | Holds |
| --- | --- |
| `items` | The latest accepted version of each `(user, source, item)`, its content, its kind (`upsert` or upstream `delete`), the user-delete tombstone `user_deleted_version`, and `needs_extract`, which is the durable extract queue. |
| `facts` | One row per `(user, fact_key)`: topic, text and a **stable memory ID** `mem_<hash(user, fact_key)>`. |
| `edges` | Lineage: `(user, fact_key, source, item)` for each fact the item's extracted version states. Indexed both by fact and by item. |
| `disconnected` | The `(user, source)` pairs that are currently disconnected. |
| `summaries` | One row per `(user, topic)`: text and the exact `fact_keys` merged. ID `sum_<hash(user, topic)>`. |
| `dirty_topics` | The durable consolidate queue. `gen` increases on every change to the topic. |
| `extract_cache`, `consolidate_cache` | Results keyed by input hash. Both functions are deterministic. |

How the API's memories are derived from these tables:

- **An atomic memory** is live while it has at least one edge from a connected source. Its `lineage.items` is exactly those edges.
- **A summary** is shown only if every fact it merged is still live. Its `lineage.items` is the union of its members' edges, computed at read time, so it is always exact.
- **One memory per fact:** two sources stating one fact produce two edges to one `facts` row.
- **Stable IDs:** IDs come from `(user, fact_key)`. An edit that keeps a fact therefore keeps its ID automatically, with no ID-matching logic.

### What a 2xx promises

Each write runs as one `BEGIN IMMEDIATE … COMMIT` transaction with `synchronous=FULL` before the response is sent. That covers the item row, the tombstone, purged lineage and queued work. A SIGKILL right after a 2xx loses nothing.

Duplicate and stale events also return 2xx, because the harness retries freely. They change nothing.

### Ingest

An event is applied only if its version is newer than the stored version. A delete counts as a version.

- **Upsert:** store the content and set `needs_extract`. Old edges stay until the new version is extracted, so an edit never makes unchanged facts flicker.
- **Upstream delete:** purge the item's edges in the same transaction, and mark the affected topics dirty.

### Scheduling under the rate limit

- **The limit:** 20 slot threads, each holding at most one sidecar call. We never exceed the sidecar's 20 concurrent calls ourselves. 429s, 503s and unreachable errors are retried with jittered exponential backoff, capped at 2 s.
- **Fairness for extraction:** extraction is round-robin across `(user, source)` lanes. A backfill of 20,000 items in one lane delays a live event in another lane by at most one turn of the lanes, not 20,000 items. This is why live events become recallable in 0.28 s during the backfill.
- **Summary rebuilds:** rebuilds take priority once due, but use at most half the slots while extraction is waiting. Neither side can starve the other.
- **Caching:** extract and consolidate are deterministic, so results are cached by input. Replays, reconnect backfills and repeated content cost no extra calls.

### Incremental consolidation

- **Debounce:** a topic becomes dirty when any edge in it changes. Its rebuild is due 0.3 s after the *first* change, and later changes in a burst don't push that back. A burst costs about one consolidate call, and a steady stream can't postpone a rebuild forever.
- **Only affected topics:** only topics whose fact set actually changed are rebuilt. A topic with fewer than 3 live facts has its summary deleted without calling the sidecar.

### Edits, deletes and clean reads

- **User delete:** in one transaction, set the tombstone, purge the item's edges and mark the affected topics dirty.
  - A fact that only this item backed disappears immediately.
  - A fact other items back stays, with this item gone from its lineage.
- **Disconnect:** only hides the source. Edges stay, and reads filter out disconnected sources. **Connect** removes the filter, so backfilled items come back without being re-extracted. The replayed events carry existing versions and are ignored as stale.
- **Summaries:** a summary that merged a fact which is no longer live is **hidden at read time** until the worker rebuilds it. Its text would otherwise leak the forgotten fact.
- **The tradeoff:** purging lineage synchronously makes deletes cost a few index writes. In exchange, reads never consult a tombstone list and never show forgotten text. The cost is that a summary can briefly disappear, for one debounce plus one consolidate call (about 0.5 s), after a forget.

### Delete, then a newer version

Our policy is `redelete_policy: "permanent"`, declared in `takehome.json`. Once a user deletes an item, no event can bring it back: not a retry, not a newer upstream version, not a reconnect backfill. A user's request to forget should not be undone by the source editing the item.

The store also supports `newer_version_restores`. With that policy, the tombstone records the version that was current when the user deleted the item, and only a strictly higher version restores it.

Tombstones are kept forever. A tombstone is one small row, and dropping it would let a reconnect backfill bring the item back.

### Retries, stale results and crashes

- **Stale extractions:** an extract result commits only if the item still has the same version, still needs extraction and has no tombstone. A slow call for v1 can't overwrite v2 or bring back a deleted item.
- **Stale summaries:** a summary commits only if the topic's `gen` is unchanged since its facts were read. If the topic changed during the call, the result is dropped, and the change has already rescheduled the topic.
- **Crash recovery:** both queues live in the database. The in-memory queues are rebuilt from them at startup and re-swept every 10 s. A crash between a sidecar call and its commit just repeats the call, which the cache makes free. Every derivation commits in a single transaction, so no memory is ever half-derived.

### What would change at 100× the data

- **Storage:** move from SQLite to Postgres with partitions per user, and run several worker processes that claim jobs with `SELECT … FOR UPDATE SKIP LOCKED`. The rate limit would need a shared token bucket, for example in Redis.
- **Read cache:** the per-user cache is rebuilt in full after any write for that user. At 100× scale it should be updated incrementally, or replaced by a vector index (HNSW or pgvector) for users with many memories.
- **Caches:** the result caches would need eviction.
- **Scheduling:** lanes would get weights, such as user-facing sources above backfills, and per-user quotas.

## Known limitations

- **One process, one write lock.** Ingest is serialized, which is fine at this scale. Recall cost grows linearly with a user's memory count, using brute-force cosine over cached embeddings.
- **The read cache is in-process.** It is rebuilt per user after each write. Heavy write load on one user makes that user's reads rebuild often.
- **Summaries can briefly be missing** after a forget, as described above. This is by design: hiding a summary is never wrong, but showing a stale one could be.
- **No compaction.** Tombstones and caches grow forever.
