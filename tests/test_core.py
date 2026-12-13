from __future__ import annotations

import unittest

from agent_replay.canonical import (
    canonical_json,
    canonicalize,
    field_diff,
    match_key,
    request_hash,
)


class CanonicalisationTests(unittest.TestCase):
    def test_sorts_keys(self) -> None:
        self.assertEqual(canonical_json({"b": 1, "a": 2}), '{"a":2,"b":1}')

    def test_strips_volatile_fields(self) -> None:
        payload = {"model": "m", "timestamp": "now", "request_id": "abc", "messages": []}
        self.assertEqual(canonicalize(payload), {"messages": [], "model": "m"})

    def test_normalises_tool_call_ids_consistently(self) -> None:
        left = {
            "messages": [
                {"role": "assistant", "tool_calls": [{"id": "call_x", "function": {"name": "get_order"}}]},
                {"role": "tool", "tool_call_id": "call_x", "content": "{}"},
            ]
        }
        right = {
            "messages": [
                {"role": "assistant", "tool_calls": [{"id": "call_y", "function": {"name": "get_order"}}]},
                {"role": "tool", "tool_call_id": "call_y", "content": "{}"},
            ]
        }
        self.assertEqual(request_hash(left), request_hash(right))

    def test_hash_ignores_key_order(self) -> None:
        self.assertEqual(request_hash({"a": 1, "b": 2}), request_hash({"b": 2, "a": 1}))

    def test_match_key_includes_occurrence(self) -> None:
        self.assertEqual(match_key("tool", {"x": 1}, 0), match_key("tool", {"x": 1}, 0))
        self.assertNotEqual(match_key("tool", {"x": 1}, 0), match_key("tool", {"x": 1}, 1))
        self.assertNotEqual(match_key("tool", {"x": 1}, 0), match_key("model", {"x": 1}, 0))

    def test_field_diff_reports_paths(self) -> None:
        diffs = field_diff({"a": {"b": 1}}, {"a": {"b": 2}})
        self.assertEqual(diffs[0]["path"], "a.b")
        self.assertEqual(diffs[0]["left"], 1)
        self.assertEqual(diffs[0]["right"], 2)

    def test_field_diff_length(self) -> None:
        diffs = field_diff([1], [1, 2])
        self.assertEqual(diffs[0]["path"], ".length")


if __name__ == "__main__":
    unittest.main()
