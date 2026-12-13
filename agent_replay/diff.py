"""First-divergence comparison between two runs."""

from __future__ import annotations

import json
from typing import Any

from .canonical import field_diff
from .store import CassetteStore, Event


def _model_call(event: Event) -> dict[str, Any] | None:
    if not event.response:
        return None
    message = event.response.get("choices", [{}])[0].get("message", {})
    calls = message.get("tool_calls") or []
    if calls:
        call = calls[0]
        try:
            arguments = json.loads(call["function"].get("arguments") or "{}")
        except json.JSONDecodeError:
            arguments = {"__raw__": call["function"].get("arguments")}
        return {"name": call["function"]["name"], "arguments": arguments}
    return {"name": None, "arguments": {}, "content": message.get("content")}


def first_divergence(store: CassetteStore, left_id: str, right_id: str) -> dict[str, Any] | None:
    left = store.get_events(left_id)
    right = store.get_events(right_id)
    for index in range(max(len(left), len(right))):
        if index >= len(left):
            return {"seq": index, "description": "left run ended first", "left": None, "right": _summary(right[index])}
        if index >= len(right):
            return {"seq": index, "description": "right run ended first", "left": _summary(left[index]), "right": None}
        a, b = left[index], right[index]
        if a.kind != b.kind:
            return {"seq": index, "description": f"event kind {a.kind} vs {b.kind}", "left": a.kind, "right": b.kind}
        if a.kind == "model":
            call_a, call_b = _model_call(a), _model_call(b)
            if call_a and call_b:
                if call_a.get("name") != call_b.get("name"):
                    return {
                        "seq": index,
                        "description": f"first divergent tool name: {call_a.get('name')} vs {call_b.get('name')}",
                        "left": call_a.get("name"),
                        "right": call_b.get("name"),
                    }
                diffs = field_diff(call_a.get("arguments"), call_b.get("arguments"))
                if diffs:
                    item = diffs[0]
                    return {
                        "seq": index,
                        "description": f"first divergent tool argument {item['path']}: {item['left']!r} vs {item['right']!r}",
                        "left": call_a.get("arguments"),
                        "right": call_b.get("arguments"),
                    }
                if call_a.get("content") != call_b.get("content"):
                    return {
                        "seq": index,
                        "description": "first divergent final answer",
                        "left": call_a.get("content"),
                        "right": call_b.get("content"),
                    }
        else:
            diffs = field_diff(a.request, b.request)
            if diffs:
                item = diffs[0]
                return {
                    "seq": index,
                    "description": f"first divergent tool request {item['path']}: {item['left']!r} vs {item['right']!r}",
                    "left": a.request,
                    "right": b.request,
                }
    return None


def _summary(event: Event) -> Any:
    return event.request
