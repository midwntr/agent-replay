"""Canonicalisation and hashing of recorded requests.

Requests are canonicalised before hashing so that two semantically equal
calls match even when a provider reorders keys, regenerates a request id or
assigns fresh tool-call ids. Matching is then done on
``(kind, request_hash, occurrence)`` which makes repeated identical calls and
parallel tool calls (which may finish in any order) unambiguous.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

# Keys that are volatile per request and must never influence matching.
VOLATILE_KEYS = {
    "timestamp",
    "created",
    "created_at",
    "request_id",
    "system_fingerprint",
    "latency_ms",
    "trace_id",
    "span_id",
}

# Tool-call ids are random per run; tool_call_id links a tool result back to
# the call. Both are rewritten to stable placeholders in encounter order. A
# plain "id" is only treated this way inside a tool-call object, so order ids
# and other business ids stay significant.
TOOL_CALL_ID_KEYS = {"tool_call_id", "call_id"}


def _normalise(value: Any, id_map: dict[str, str], counter: list[int], in_tool_call: bool = False) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        is_call = in_tool_call or ("function" in value and "type" in value)
        for key in sorted(value):
            if key in VOLATILE_KEYS:
                continue
            item = value[key]
            if key in TOOL_CALL_ID_KEYS and isinstance(item, str):
                if item not in id_map:
                    id_map[item] = f"toolcall-{counter[0]}"
                    counter[0] += 1
                out[key] = id_map[item]
            elif key == "id" and is_call and isinstance(item, str):
                if item not in id_map:
                    id_map[item] = f"toolcall-{counter[0]}"
                    counter[0] += 1
                out[key] = id_map[item]
            elif key == "tool_calls" and isinstance(item, list):
                out[key] = [_normalise(call, id_map, counter, True) for call in item]
            else:
                out[key] = _normalise(item, id_map, counter)
        return out
    if isinstance(value, list):
        return [_normalise(item, id_map, counter) for item in value]
    return value


def canonicalize(payload: Any) -> Any:
    """Return a stable, JSON-serialisable representation of *payload*."""
    return _normalise(payload, {}, [0])


def canonical_json(payload: Any) -> str:
    return json.dumps(canonicalize(payload), sort_keys=True, separators=(",", ":"))


def request_hash(payload: Any) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def prompt_hash(system_prompt: str) -> str:
    return hashlib.sha256(system_prompt.encode("utf-8")).hexdigest()[:16]


def match_key(kind: str, payload: Any, occurrence: int) -> tuple[str, str, int]:
    return (kind, request_hash(payload), occurrence)


def field_diff(left: Any, right: Any, path: str = "") -> list[dict[str, Any]]:
    """Return field-level differences between two JSON values."""
    diffs: list[dict[str, Any]] = []
    if type(left) is not type(right) and not (
        isinstance(left, (int, float)) and isinstance(right, (int, float))
    ):
        diffs.append({"path": path or "$", "left": left, "right": right})
        return diffs
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(set(left) | set(right)):
            child = f"{path}.{key}" if path else key
            if key not in left:
                diffs.append({"path": child, "left": None, "right": right[key]})
            elif key not in right:
                diffs.append({"path": child, "left": left[key], "right": None})
            else:
                diffs.extend(field_diff(left[key], right[key], child))
    elif isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            diffs.append({"path": f"{path}.length", "left": len(left), "right": len(right)})
        for index, (a, b) in enumerate(zip(left, right)):
            diffs.extend(field_diff(a, b, f"{path}[{index}]"))
    elif left != right:
        diffs.append({"path": path or "$", "left": left, "right": right})
    return diffs
