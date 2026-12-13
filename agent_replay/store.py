"""SQLite cassette store for runs and events."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    parent_run_id TEXT,
    fork_step INTEGER,
    scenario_id TEXT,
    model TEXT,
    prompt_hash TEXT,
    status TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    occurrence INTEGER NOT NULL,
    request_json TEXT NOT NULL,
    response_json TEXT,
    stream_chunks_json TEXT,
    latency_ms REAL DEFAULT 0,
    tokens_in INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0,
    error TEXT,
    UNIQUE (run_id, seq)
);
CREATE INDEX IF NOT EXISTS events_match
    ON events (run_id, kind, request_hash, occurrence);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Run:
    id: str
    parent_run_id: str | None = None
    fork_step: int | None = None
    scenario_id: str | None = None
    model: str = "mock"
    prompt_hash: str = ""
    status: str = "recorded"
    created_at: str = field(default_factory=_now)


@dataclass
class Event:
    run_id: str
    seq: int
    kind: str
    request_hash: str
    occurrence: int
    request: Any
    response: Any = None
    stream_chunks: list[Any] | None = None
    latency_ms: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    error: str | None = None
    id: int | None = None

    def response_text(self) -> str:
        search: list[Any] = [self.response]
        while search:
            item = search.pop(0)
            if isinstance(item, dict):
                if isinstance(item.get("content"), str) and item["content"]:
                    return item["content"]
                search.extend(item.values())
            elif isinstance(item, list):
                search.extend(item)
        return ""


class CassetteStore:
    def __init__(self, path: str | Path = "agent_replay.db") -> None:
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # runs -----------------------------------------------------------------
    def create_run(
        self,
        scenario_id: str | None = None,
        model: str = "mock",
        prompt_hash: str = "",
        parent_run_id: str | None = None,
        fork_step: int | None = None,
        status: str = "recording",
        run_id: str | None = None,
    ) -> Run:
        run = Run(
            id=run_id or uuid.uuid4().hex[:12],
            parent_run_id=parent_run_id,
            fork_step=fork_step,
            scenario_id=scenario_id,
            model=model,
            prompt_hash=prompt_hash,
            status=status,
        )
        self.conn.execute(
            "INSERT INTO runs (id, parent_run_id, fork_step, scenario_id, model, prompt_hash, status, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run.id,
                run.parent_run_id,
                run.fork_step,
                run.scenario_id,
                run.model,
                run.prompt_hash,
                run.status,
                run.created_at,
            ),
        )
        self.conn.commit()
        return run

    def finish_run(self, run_id: str, status: str) -> None:
        self.conn.execute("UPDATE runs SET status = ? WHERE id = ?", (status, run_id))
        self.conn.commit()

    def get_run(self, run_id: str) -> Run | None:
        row = self.conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        return Run(**{key: row[key] for key in row.keys()})

    def list_runs(self, limit: int = 100) -> list[Run]:
        rows = self.conn.execute(
            "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [Run(**{key: row[key] for key in row.keys()}) for row in rows]

    # events ---------------------------------------------------------------
    def append_event(self, event: Event) -> int:
        cursor = self.conn.execute(
            "INSERT INTO events (run_id, seq, kind, request_hash, occurrence, request_json,"
            " response_json, stream_chunks_json, latency_ms, tokens_in, tokens_out, error)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event.run_id,
                event.seq,
                event.kind,
                event.request_hash,
                event.occurrence,
                json.dumps(event.request, sort_keys=True),
                json.dumps(event.response, sort_keys=True) if event.response is not None else None,
                json.dumps(event.stream_chunks) if event.stream_chunks is not None else None,
                event.latency_ms,
                event.tokens_in,
                event.tokens_out,
                event.error,
            ),
        )
        self.conn.commit()
        return int(cursor.lastrowid or 0)

    def get_events(self, run_id: str) -> list[Event]:
        rows = self.conn.execute(
            "SELECT * FROM events WHERE run_id = ? ORDER BY seq", (run_id,)
        ).fetchall()
        events: list[Event] = []
        for row in rows:
            events.append(
                Event(
                    id=row["id"],
                    run_id=row["run_id"],
                    seq=row["seq"],
                    kind=row["kind"],
                    request_hash=row["request_hash"],
                    occurrence=row["occurrence"],
                    request=json.loads(row["request_json"]),
                    response=json.loads(row["response_json"]) if row["response_json"] else None,
                    stream_chunks=json.loads(row["stream_chunks_json"])
                    if row["stream_chunks_json"]
                    else None,
                    latency_ms=row["latency_ms"] or 0.0,
                    tokens_in=row["tokens_in"] or 0,
                    tokens_out=row["tokens_out"] or 0,
                    error=row["error"],
                )
            )
        return events

    def get_event_by_seq(self, run_id: str, seq: int) -> Event | None:
        for event in self.get_events(run_id):
            if event.seq == seq:
                return event
        return None

    def find_event(self, run_id: str, kind: str, req_hash: str, occurrence: int) -> Event | None:
        row = self.conn.execute(
            "SELECT id FROM events WHERE run_id = ? AND kind = ? AND request_hash = ? AND occurrence = ?",
            (run_id, kind, req_hash, occurrence),
        ).fetchone()
        if row is None:
            return None
        for event in self.get_events(run_id):
            if event.id == row["id"]:
                return event
        return None

    def nearest_event(self, run_id: str, kind: str, payload: Any) -> Event | None:
        """Nearest recording of the same kind, for a readable replay-miss diff."""
        from .canonical import field_diff

        candidates = [event for event in self.get_events(run_id) if event.kind == kind]
        if not candidates:
            return None
        return min(candidates, key=lambda e: len(field_diff(e.request, payload)))


def default_store(root: str | Path = ".") -> CassetteStore:
    return CassetteStore(Path(root) / "agent_replay.db")
