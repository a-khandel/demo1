"""HTTP API for the memory service (see starter-kit/API.md).

Run: python -m service.app  (PYTHONPATH must include the starter kit, so `memkit` imports)

Env: PORT (8080), DB_PATH (/data/memkit.db), MEMKIT_URL, MEMKIT_SLOTS (20),
TAKEHOME_CONFIG (takehome.json at the repo root).

Every write handler returns 2xx only after Store has committed it with synchronous=FULL, so a
2xx survives SIGKILL. The store and worker are fully started before the port is bound, so any
answer from /v1/health means the service is ready; pending work reloads from the database.
"""

from __future__ import annotations

import json
import logging
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .store import POLICIES, Store
from .worker import Worker

log = logging.getLogger("memsvc.app")

MAX_BODY_BYTES = 10 * 1024 * 1024
_SEG = r"([^/]+)"
ROUTES = [
    ("POST", re.compile(r"^/v1/events$"), "post_event"),
    ("DELETE", re.compile(rf"^/v1/users/{_SEG}/items/{_SEG}/{_SEG}$"), "delete_item"),
    ("POST", re.compile(rf"^/v1/users/{_SEG}/sources/{_SEG}/disconnect$"), "disconnect"),
    ("POST", re.compile(rf"^/v1/users/{_SEG}/sources/{_SEG}/connect$"), "connect"),
    ("GET", re.compile(rf"^/v1/users/{_SEG}/recall$"), "recall"),
    ("GET", re.compile(rf"^/v1/users/{_SEG}/memories$"), "list_memories"),
    ("GET", re.compile(rf"^/v1/users/{_SEG}/memories/{_SEG}$"), "get_memory"),
    ("GET", re.compile(r"^/v1/health$"), "health"),
]


class BadRequest(ValueError):
    pass


def load_policy(path: str | None = None) -> str:
    config = Path(path or os.environ.get("TAKEHOME_CONFIG") or Path(__file__).resolve().parent.parent / "takehome.json")
    if not config.exists():
        log.warning("%s not found; using redelete_policy permanent", config)
        return "permanent"
    policy = json.loads(config.read_text()).get("redelete_policy", "permanent")
    if policy not in POLICIES:
        raise SystemExit(f"{config}: redelete_policy must be one of {POLICIES}, got {policy!r}")
    return policy


def _int_param(query: dict, name: str, default: int) -> int:
    values = query.get(name)
    if not values or values[0] == "":
        return default
    try:
        return int(values[0])
    except ValueError:
        raise BadRequest(f"`{name}` must be an integer") from None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    store: Store  # set by make_server()
    worker: Worker | None

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - signature from the base class
        pass

    def _send(self, status: int, body: dict) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _read_json(self) -> object:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            raise BadRequest("request body too large")
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise BadRequest("request body must be JSON") from None

    def _dispatch(self, method: str) -> None:
        url = urlsplit(self.path)
        try:
            for route_method, pattern, name in ROUTES:
                match = pattern.match(url.path)
                if match and route_method == method:
                    args = [unquote(part) for part in match.groups()]
                    getattr(self, name)(*args, query=parse_qs(url.query))
                    return
            if any(pattern.match(url.path) for _, pattern, _ in ROUTES):
                self._send(405, {"error": "method not allowed"})
            else:
                self._send(404, {"error": "not found"})
        except ValueError as exc:  # BadRequest and Store's validation errors
            self._send(400, {"error": str(exc)})
        except Exception:
            log.exception("%s %s failed", method, self.path)
            self._send(500, {"error": "internal error"})

    def do_GET(self) -> None:  # noqa: N802 - name required by BaseHTTPRequestHandler
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802 - name required by BaseHTTPRequestHandler
        self._dispatch("POST")

    def do_DELETE(self) -> None:  # noqa: N802 - name required by BaseHTTPRequestHandler
        self._dispatch("DELETE")

    # ---- writes: 2xx means committed ------------------------------------------------------

    def post_event(self, query: dict) -> None:
        applied = self.store.ingest_event(self._read_json())  # validates; ValueError -> 400
        # Stale, duplicate and forgotten events are still accepted: the harness retries freely.
        self._send(202 if applied else 200, {"accepted": True, "applied": applied})

    def delete_item(self, user_id: str, source_id: str, item_id: str, query: dict) -> None:
        self.store.user_delete(user_id, source_id, item_id)
        self._send(200, {"deleted": True})

    def disconnect(self, user_id: str, source_id: str, query: dict) -> None:
        self.store.disconnect(user_id, source_id)
        self._send(200, {"connected": False})

    def connect(self, user_id: str, source_id: str, query: dict) -> None:
        self.store.connect(user_id, source_id)
        self._send(200, {"connected": True})

    # ---- reads ----------------------------------------------------------------------------

    def recall(self, user_id: str, query: dict) -> None:
        q = (query.get("q") or [None])[0]
        if q is None:
            raise BadRequest("`q` is required")
        k = _int_param(query, "k", 10)
        if not 1 <= k <= 100:
            raise BadRequest("`k` must be between 1 and 100")
        self._send(200, {"memories": self.store.recall(user_id, q, k)})

    def list_memories(self, user_id: str, query: dict) -> None:
        limit = _int_param(query, "limit", 500)
        if limit < 1:
            raise BadRequest("`limit` must be positive")
        cursor = (query.get("cursor") or [None])[0] or None
        if cursor is not None and not cursor.isdigit():
            raise BadRequest("invalid `cursor`")
        page, next_cursor = self.store.list_memories(user_id, limit, cursor)
        self._send(200, {"memories": page, "next_cursor": next_cursor})

    def get_memory(self, user_id: str, memory_id: str, query: dict) -> None:
        memory = self.store.get_memory(user_id, memory_id)
        if memory is None:
            self._send(404, {"error": "memory not found"})
        else:
            self._send(200, memory)

    def health(self, query: dict) -> None:
        body = {"ok": True, **self.store.queue_depths()}
        if self.worker is not None:
            body["worker_idle"] = self.worker.idle()
        self._send(200, body)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 512
    allow_reuse_address = True


def make_server(port: int, store: Store, worker: Worker | None) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"store": store, "worker": worker})
    return _Server(("0.0.0.0", port), handler)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    store = Store(os.environ.get("DB_PATH"), policy=load_policy())
    worker = Worker(store, os.environ.get("MEMKIT_URL"))
    worker.start()
    port = int(os.environ.get("PORT", "8080"))
    server = make_server(port, store, worker)
    log.info("memory service listening on :%d (policy %s, db %s)", port, store.policy, store.path)
    server.serve_forever()


if __name__ == "__main__":
    main()
