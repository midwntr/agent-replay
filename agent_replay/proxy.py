"""OpenAI-compatible model proxy that records or replays completions.

The proxy is a thin HTTP surface over the same cassette used by the agent.
It supports non-streaming and SSE streaming responses, including tool calls.
In replay mode it never constructs an upstream connection.
"""

from __future__ import annotations

import json
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .canonical import field_diff, request_hash
from .errors import ReplayMiss
from .mock_llm import assemble_stream
from .store import CassetteStore, Event, Run


class ProxyRecorder:
    def __init__(self, store: CassetteStore, run: Run, mode: str, upstream: Any = None, fork_step: int | None = None) -> None:
        self.store = store
        self.run = run
        self.mode = mode
        self.upstream = upstream
        self.fork_step = fork_step
        self.seq = 0
        self.occurrences: dict[str, int] = defaultdict(int)
        self.lock = threading.Lock()

    def handle(self, body: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            digest = request_hash(body)
            occurrence = self.occurrences[digest]
            self.occurrences[digest] += 1
            replay = self.mode == "replay" or (
                self.mode == "fork" and self.fork_step is not None and self.seq < self.fork_step
            )
            if replay:
                event = self.store.find_event(self.run.id, "model", digest, occurrence)
                if event is None:
                    nearest = self.store.nearest_event(self.run.id, "model", body)
                    diff = field_diff(nearest.request, body) if nearest else []
                    raise ReplayMiss(self.run.id, "model", body, diff, nearest)
                self.seq += 1
                if body.get("stream"):
                    return {"mode": "stream", "chunks": event.stream_chunks or []}
                return {"mode": "json", "response": event.response}

            if self.upstream is None:
                raise RuntimeError("live proxy call without an upstream client")
            started = time.perf_counter()
            if body.get("stream"):
                chunks = list(self.upstream.stream(body.get("messages", []), body.get("tools")))
                response = assemble_stream(chunks)
                latency = (time.perf_counter() - started) * 1000
                self._record(digest, occurrence, body, response, latency, chunks)
                self.seq += 1
                return {"mode": "stream", "chunks": chunks}
            response = self.upstream.chat(body.get("messages", []), body.get("tools"))
            latency = (time.perf_counter() - started) * 1000
            self._record(digest, occurrence, body, response, latency)
            self.seq += 1
            return {"mode": "json", "response": response}

    def _record(
        self,
        digest: str,
        occurrence: int,
        body: dict[str, Any],
        response: dict[str, Any],
        latency: float,
        chunks: list[Any] | None = None,
    ) -> None:
        usage = response.get("usage") or {}
        self.store.append_event(
            Event(
                run_id=self.run.id,
                seq=self.seq,
                kind="model",
                request_hash=digest,
                occurrence=occurrence,
                request=body,
                response=response,
                stream_chunks=chunks,
                latency_ms=latency,
                tokens_in=int(usage.get("prompt_tokens") or 0),
                tokens_out=int(usage.get("completion_tokens") or 0),
            )
        )


class ProxyHandler(BaseHTTPRequestHandler):
    recorder: ProxyRecorder

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass

    def do_GET(self) -> None:  # noqa: N802 - stdlib signature
        if self.path == "/health":
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - stdlib signature
        if self.path != "/v1/chat/completions":
            self._json(404, {"error": "not found"})
            return
        length = int(self.headers.get("content-length") or 0)
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except json.JSONDecodeError:
            self._json(400, {"error": "invalid json"})
            return
        try:
            outcome = self.recorder.handle(body)
        except ReplayMiss as miss:
            self._json(409, {"error": "replay_miss", "detail": str(miss), "diff": miss.diff})
            return
        if outcome["mode"] == "stream":
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("cache-control", "no-cache")
            self.end_headers()
            for chunk in outcome["chunks"]:
                self.wfile.write(f"data: {json.dumps(chunk, sort_keys=True)}\n\n".encode("utf-8"))
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        else:
            self._json(200, outcome["response"])

    def _json(self, status: int, payload: Any) -> None:
        data = json.dumps(payload, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def make_server(recorder: ProxyRecorder, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    handler = type("BoundProxyHandler", (ProxyHandler,), {"recorder": recorder})
    return ThreadingHTTPServer((host, port), handler)
