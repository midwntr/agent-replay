"""Record / replay / fork driver shared by the agent loop and the proxy."""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Any, Callable

from .canonical import field_diff, request_hash
from .errors import ReplayMiss
from .store import CassetteStore, Event, Run


class Session:
    """One run's view of the cassette.

    Modes:
    - ``record``: call live and append every event.
    - ``replay``: never call live; match on (kind, hash, occurrence).
    - ``fork``: replay events before ``fork_step`` and go live afterwards.
    """

    def __init__(
        self,
        store: CassetteStore,
        run: Run,
        mode: str,
        model: Any = None,
        fork_step: int | None = None,
    ) -> None:
        self.store = store
        self.run = run
        self.mode = mode
        self.model = model
        self.fork_step = fork_step
        self.seq = 0
        self.occurrences: dict[tuple[str, str], int] = defaultdict(int)
        self.live_calls = 0
        self.replayed = 0

    # helpers --------------------------------------------------------------
    def _next_occurrence(self, kind: str, payload: Any) -> tuple[str, int]:
        digest = request_hash(payload)
        occurrence = self.occurrences[(kind, digest)]
        self.occurrences[(kind, digest)] += 1
        return digest, occurrence

    def _should_replay(self) -> bool:
        return self.mode == "replay"

    def _before_fork(self) -> bool:
        return self.mode == "fork" and self.fork_step is not None and self.seq < self.fork_step

    def _replay_before_fork(self) -> Any:
        event = self.store.get_event_by_seq(self.run.id, self.seq)
        if event is None:
            raise ReplayMiss(self.run.id, "step", {"seq": self.seq}, [])
        self.replayed += 1
        self.seq += 1
        return event.response

    def _lookup(self, kind: str, digest: str, occurrence: int, payload: Any) -> Any:
        event = self.store.find_event(self.run.id, kind, digest, occurrence)
        if event is None:
            nearest = self.store.nearest_event(self.run.id, kind, payload)
            diff = field_diff(nearest.request, payload) if nearest else []
            raise ReplayMiss(self.run.id, kind, payload, diff, nearest)
        self.replayed += 1
        return event

    def _record(
        self,
        kind: str,
        digest: str,
        occurrence: int,
        payload: Any,
        response: Any,
        latency_ms: float,
        stream_chunks: list[Any] | None = None,
        error: str | None = None,
    ) -> Event:
        tokens_in = tokens_out = 0
        if isinstance(response, dict) and isinstance(response.get("usage"), dict):
            tokens_in = int(response["usage"].get("prompt_tokens") or 0)
            tokens_out = int(response["usage"].get("completion_tokens") or 0)
        event = Event(
            run_id=self.run.id,
            seq=self.seq,
            kind=kind,
            request_hash=digest,
            occurrence=occurrence,
            request=payload,
            response=response,
            stream_chunks=stream_chunks,
            latency_ms=latency_ms,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            error=error,
        )
        self.store.append_event(event)
        return event

    # model ----------------------------------------------------------------
    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        payload = {"model": getattr(self.model, "name", self.run.model), "messages": messages, "tools": tools}
        digest, occurrence = self._next_occurrence("model", payload)
        if self._before_fork():
            return self._replay_before_fork()
        if self._should_replay():
            event = self._lookup("model", digest, occurrence, payload)
            self.seq += 1
            if event.response is None:
                raise ReplayMiss(self.run.id, "model", payload, [], event)
            return event.response
        started = time.perf_counter()
        response = self.model.chat(messages, tools)
        latency = (time.perf_counter() - started) * 1000
        self.live_calls += 1
        self._record("model", digest, occurrence, payload, response, latency)
        self.seq += 1
        return response

    # tools ----------------------------------------------------------------
    def tool(
        self,
        name: str,
        arguments: dict[str, Any],
        call: Callable[..., Any],
        side_effect: bool = False,
    ) -> Any:
        payload = {"tool": name, "arguments": arguments, "side_effect": side_effect}
        digest, occurrence = self._next_occurrence("tool", payload)
        if self._before_fork():
            return self._replay_before_fork()
        if self._should_replay():
            event = self._lookup("tool", digest, occurrence, payload)
            self.seq += 1
            # Side-effect tools are never executed on replay; the recording is
            # returned verbatim.
            return event.response
        started = time.perf_counter()
        error = None
        try:
            response = call(**arguments)
        except Exception as exc:  # recorded and replayed like any other result
            error = f"{type(exc).__name__}: {exc}"
            response = {"error": str(exc), "error_type": type(exc).__name__}
        latency = (time.perf_counter() - started) * 1000
        self.live_calls += 1
        self._record("tool", digest, occurrence, payload, response, latency, error=error)
        self.seq += 1
        return response

    def record_error(self, kind: str, payload: dict[str, Any], message: str) -> Any:
        """Record a failure that happened before a tool could be invoked."""
        digest, occurrence = self._next_occurrence(kind, payload)
        if self._before_fork():
            return self._replay_before_fork()
        if self._should_replay():
            event = self._lookup(kind, digest, occurrence, payload)
            self.seq += 1
            return event.response
        response = {"error": message}
        self._record(kind, digest, occurrence, payload, response, 0.0, error=message)
        self.seq += 1
        return response
