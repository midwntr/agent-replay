"""Errors raised by the replay harness."""

from __future__ import annotations

from typing import Any


class AgentReplayError(Exception):
    pass


class ReplayMiss(AgentReplayError):
    """A request had no matching recording. Never falls back to the network."""

    def __init__(self, run_id: str, kind: str, payload: Any, diff: list[dict[str, Any]], nearest: Any = None) -> None:
        self.run_id = run_id
        self.kind = kind
        self.payload = payload
        self.diff = diff
        self.nearest = nearest
        super().__init__(self._describe())

    def _describe(self) -> str:
        lines = [f"replay miss in run {self.run_id}: no recorded {self.kind} request matched"]
        if self.nearest is not None:
            lines.append(f"nearest recording (event seq {self.nearest.seq}):")
        for item in self.diff[:8]:
            lines.append(f"  {item['path']}: recorded={item['left']!r} replay={item['right']!r}")
        if not self.diff:
            lines.append("  (no field-level differences found; the recording may be absent entirely)")
        return "\n".join(lines)


class ToolReplayError(AgentReplayError):
    pass
