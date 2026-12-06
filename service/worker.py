"""Background derivation: runs extract() and consolidate() under the sidecar's rate limit.

Scheduling
- `slots` threads (default 20, the sidecar's limit) each hold at most one sidecar call, so we
  never cause a 429 ourselves; any 429 or 503 is retried with jittered exponential backoff.
- Extraction is round-robin across (user, source) lanes, so a 20,000-item backfill in one lane
  cannot delay a live event in another by more than one turn of the lanes.
- Summary rebuilds go first once due, but use at most half the slots while extraction is
  pending, so neither side starves. A rebuild is due CONSOLIDATE_DEBOUNCE_S after the first
  change to a topic, so a burst of changes produces one consolidate call.

Safety
- Queues live in the database (items.needs_extract, dirty_topics); the in-memory queues are a
  cache rebuilt at startup and re-swept periodically, so a crash loses no work.
- A result commits only if the item version (extract) or topic generation (consolidate) is
  unchanged since the call started, so a slow call never commits a stale result.
- extract() and consolidate() are deterministic, so results are cached by input and retries
  or replays after a crash cost no extra calls.
"""

from __future__ import annotations

import heapq
import logging
import os
import random
import threading
import time
from collections import deque

from memkit import AtomicMemory, InvalidRequestError, MemkitClient, MemkitError
from memkit.core import MIN_FACTS_PER_SUMMARY

from .store import ExtractJob, Store, TopicJob

log = logging.getLogger("memsvc.worker")

SWEEP_INTERVAL_S = 10.0
MAX_BACKOFF_S = 2.0


class Worker:
    def __init__(self, store: Store, memkit_url: str | None = None, slots: int | None = None):
        self.store = store
        self.client = MemkitClient(memkit_url, timeout=10.0)
        self.slots = slots or int(os.environ.get("MEMKIT_SLOTS", "20"))
        self.topic_cap = max(1, self.slots // 2)
        self._cond = threading.Condition()
        self._lanes: dict[tuple[str, str], deque[ExtractJob]] = {}
        self._lane_order: deque[tuple[str, str]] = deque()
        self._queued: set[ExtractJob] = set()  # queued or in flight
        self._topics: list[tuple[float, str, str]] = []  # heap of (due_at, user_id, topic)
        self._scheduled: set[tuple[str, str]] = set()
        self._topics_running: set[tuple[str, str]] = set()
        self._stop = False
        self._threads: list[threading.Thread] = []

    # ---- lifecycle ------------------------------------------------------------------------

    def start(self) -> None:
        self.store.subscribe(self._on_job)
        self._sweep()
        for i in range(self.slots):
            thread = threading.Thread(target=self._run_slot, name=f"slot-{i}", daemon=True)
            thread.start()
            self._threads.append(thread)
        sweeper = threading.Thread(target=self._run_sweeper, name="sweeper", daemon=True)
        sweeper.start()
        self._threads.append(sweeper)

    def stop(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()

    def idle(self) -> bool:
        with self._cond:
            return not self._queued and not self._topics and not self._topics_running

    # ---- queueing -------------------------------------------------------------------------

    def _on_job(self, kind: str, job: object) -> None:
        with self._cond:
            if kind == "extract":
                self._enqueue_extract(job)  # type: ignore[arg-type]
            else:
                self._enqueue_topic(job)  # type: ignore[arg-type]
            self._cond.notify()

    def _enqueue_extract(self, job: ExtractJob) -> None:
        if job in self._queued:
            return
        self._queued.add(job)
        lane = self._lanes.get(job.lane)
        if lane is None:
            lane = self._lanes[job.lane] = deque()
            self._lane_order.append(job.lane)
        lane.append(job)

    def _enqueue_topic(self, job: TopicJob) -> None:
        key = (job.user_id, job.topic)
        if key in self._scheduled:
            return
        self._scheduled.add(key)
        heapq.heappush(self._topics, (job.due_at, job.user_id, job.topic))

    def _sweep(self) -> None:
        """Reload durable queues: covers startup after a crash and any job dropped by an error."""
        extractions = self.store.pending_extractions()
        topics = self.store.pending_topics()
        with self._cond:
            for job in extractions:
                self._enqueue_extract(job)
            for job in topics:
                self._enqueue_topic(job)
            self._cond.notify_all()

    def _run_sweeper(self) -> None:
        while not self._stop:
            time.sleep(SWEEP_INTERVAL_S)
            try:
                self._sweep()
            except Exception:
                log.exception("sweep failed")

    def _next_task(self) -> tuple[str, object] | None:
        with self._cond:
            while not self._stop:
                now = time.time()
                topic_ready = bool(self._topics) and self._topics[0][0] <= now
                may_take_topic = len(self._topics_running) < self.topic_cap or not self._lane_order
                if topic_ready and may_take_topic:
                    due, user_id, topic = heapq.heappop(self._topics)
                    key = (user_id, topic)
                    if key in self._topics_running:
                        # Another slot is rebuilding it; look again once that finishes.
                        heapq.heappush(self._topics, (now + 0.1, user_id, topic))
                    else:
                        self._scheduled.discard(key)
                        self._topics_running.add(key)
                        return ("topic", key)
                    continue
                if self._lane_order:
                    lane_key = self._lane_order.popleft()
                    lane = self._lanes[lane_key]
                    job = lane.popleft()
                    if lane:
                        self._lane_order.append(lane_key)
                    else:
                        del self._lanes[lane_key]
                    return ("extract", job)
                timeout = max(0.01, self._topics[0][0] - now) if self._topics else None
                self._cond.wait(timeout)
        return None

    def _run_slot(self) -> None:
        while True:
            task = self._next_task()
            if task is None:
                return
            kind, payload = task
            try:
                if kind == "extract":
                    self._extract(payload)  # type: ignore[arg-type]
                else:
                    self._consolidate(*payload)  # type: ignore[misc]
            except Exception:
                log.exception("%s task failed: %r", kind, payload)
            finally:
                with self._cond:
                    if kind == "extract":
                        self._queued.discard(payload)  # type: ignore[arg-type]
                    else:
                        self._topics_running.discard(payload)  # type: ignore[arg-type]
                    self._cond.notify_all()

    # ---- tasks ----------------------------------------------------------------------------

    def _call(self, fn, *args):
        """Call the sidecar, retrying retryable failures with jittered exponential backoff."""
        attempt = 0
        while True:
            try:
                return fn(*args)
            except InvalidRequestError:
                raise
            except MemkitError as exc:  # RetryableError (429, 503, unreachable) or an unexpected status
                attempt += 1
                delay = min(MAX_BACKOFF_S, 0.05 * 2 ** min(attempt, 6)) * random.uniform(0.5, 1.0)
                if attempt % 10 == 0:
                    log.warning("sidecar still failing after %d attempts: %s", attempt, exc)
                time.sleep(delay)
                if self._stop:
                    raise

    def _extract(self, job: ExtractJob) -> None:
        content = self.store.extraction_input(job)
        if content is None:
            return  # superseded by a newer version, deleted, or already done
        facts = self.store.cached_extraction(content)
        if facts is None:
            try:
                facts = [m.to_dict() for m in self._call(self.client.extract, content)]
            except InvalidRequestError:
                log.warning("extract rejected item %r; treating it as stating no facts", job)
                facts = []
            self.store.save_extraction(content, facts)
        self.store.commit_extraction(job, facts)

    def _consolidate(self, user_id: str, topic: str) -> None:
        state = self.store.topic_state(user_id, topic)
        if state is None:
            return
        keys = [f["fact_key"] for f in state.facts]
        if len(keys) < MIN_FACTS_PER_SUMMARY:
            self.store.commit_summary(user_id, topic, state.gen, None, None)
            return
        text = self.store.cached_summary(topic, keys)
        if text is None:
            try:
                summary = self._call(self.client.consolidate, [AtomicMemory.from_dict(f) for f in state.facts])
            except InvalidRequestError:
                log.exception("consolidate rejected topic %s for %s", topic, user_id)
                return
            text = summary.text
            self.store.save_summary_cache(topic, keys, text)
        # If the topic changed meanwhile this is a no-op; the change already rescheduled the topic.
        self.store.commit_summary(user_id, topic, state.gen, keys, text)
