from __future__ import annotations

import copy
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from agent_replay import (
    SCENARIO_BY_ID,
    SCENARIOS,
    CassetteStore,
    Event,
    MockLLM,
    Shop,
    Toolbox,
    fork_run,
    record_scenario,
    replay_run,
    seed_database,
)
from agent_replay.agent import TOOLS, SchemaError, validate_tool_schema
from agent_replay.diff import first_divergence
from agent_replay.errors import ReplayMiss
from agent_replay.proxy import ProxyRecorder, make_server
from agent_replay.session import Session
from agent_replay.shop import Outbox
from agent_replay.web import render_comparison


def temp_store() -> tuple[CassetteStore, str]:
    handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    handle.close()
    return CassetteStore(handle.name), handle.name


class ProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store, self.path = temp_store()
        self.run = self.store.create_run(scenario_id="proxy", model="mock")
        self.server = None

    def tearDown(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        self.store.close()
        Path(self.path).unlink(missing_ok=True)

    def _serve(self, mode: str, upstream=None) -> int:
        recorder = ProxyRecorder(self.store, self.run, mode, upstream)
        self.server = make_server(recorder)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return int(self.server.server_address[1])

    def _post(self, port: int, body: dict) -> bytes:
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"content-type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.read()

    def test_non_stream_record_then_replay(self) -> None:
        body = {"model": "mock", "messages": [{"role": "user", "content": "hello"}]}
        port = self._serve("record", MockLLM())
        recorded = json.loads(self._post(port, body))
        self.assertIn("choices", recorded)

        replay_port = self._serve("replay", None)
        replayed = json.loads(self._post(replay_port, body))
        self.assertEqual(recorded, replayed)

    def test_streaming_record_then_replay(self) -> None:
        body = {"model": "mock", "messages": [{"role": "user", "content": "hello"}], "stream": True}
        port = self._serve("record", MockLLM())
        raw = self._post(port, body).decode("utf-8")
        chunks = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:") and line[5:].strip() != "[DONE]"]
        self.assertTrue(chunks)
        self.assertIn("chunk", json.loads(chunks[0])["object"])

        replay_port = self._serve("replay", None)
        raw_replay = self._post(replay_port, body).decode("utf-8")
        replayed = [line[5:].strip() for line in raw_replay.splitlines() if line.startswith("data:") and line[5:].strip() != "[DONE]"]
        self.assertEqual(chunks, replayed)

    def test_replay_miss_returns_409_and_never_calls_upstream(self) -> None:
        port = self._serve("replay", None)
        body = {"model": "mock", "messages": [{"role": "user", "content": "never recorded"}]}
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._post(port, body)
        self.assertEqual(caught.exception.code, 409)
        payload = json.loads(caught.exception.read())
        caught.exception.close()
        self.assertEqual(payload["error"], "replay_miss")


class CassetteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store, self.path = temp_store()

    def tearDown(self) -> None:
        self.store.close()
        Path(self.path).unlink(missing_ok=True)

    def test_repeated_identical_calls_use_occurrence(self) -> None:
        run = self.store.create_run(scenario_id="repeat")
        counter = {"n": 0}

        def call() -> dict:
            counter["n"] += 1
            return {"n": counter["n"]}

        payload = {"tool": "counter", "arguments": {}, "side_effect": False}
        from agent_replay.canonical import request_hash

        digest = request_hash(payload)
        self.store.append_event(
            Event(run_id=run.id, seq=0, kind="tool", request_hash=digest, occurrence=0, request=payload, response={"n": 1})
        )
        self.store.append_event(
            Event(run_id=run.id, seq=1, kind="tool", request_hash=digest, occurrence=1, request=payload, response={"n": 2})
        )
        replay = Session(self.store, run, "replay")
        self.assertEqual(replay.tool("counter", {}, call), {"n": 1})
        self.assertEqual(replay.tool("counter", {}, call), {"n": 2})
        self.assertEqual(counter["n"], 0)

    def test_parallel_calls_match_by_hash_not_order(self) -> None:
        run = self.store.create_run(scenario_id="parallel")
        session = Session(self.store, run, "record")
        session.tool("lookup", {"id": "a"}, lambda **_: {"value": "A"})
        session.tool("lookup", {"id": "b"}, lambda **_: {"value": "B"})
        from agent_replay.canonical import request_hash

        event_b = self.store.find_event(run.id, "tool", request_hash({"tool": "lookup", "arguments": {"id": "b"}, "side_effect": False}), 0)
        event_a = self.store.find_event(run.id, "tool", request_hash({"tool": "lookup", "arguments": {"id": "a"}, "side_effect": False}), 0)
        # Lookup order is independent of completion/recording order.
        self.assertEqual(event_b.response, {"value": "B"})
        self.assertEqual(event_a.response, {"value": "A"})

    def test_replay_of_all_scenarios(self) -> None:
        for scenario in SCENARIOS:
            recorded = record_scenario(self.store, scenario)
            result = replay_run(self.store, recorded.run.id)
            self.assertTrue(result.matches, scenario.id)
            self.assertTrue(result.untouched, scenario.id)

    def test_replay_miss_reports_field_diff(self) -> None:
        recorded = record_scenario(self.store, SCENARIO_BY_ID["s01"])
        run = self.store.get_run(recorded.run.id)
        session = Session(self.store, run, "replay")
        with self.assertRaises(ReplayMiss) as caught:
            session.chat(
                [
                    {"role": "system", "content": "a different prompt"},
                    {"role": "user", "content": "My order A1001 arrived damaged. Please refund it."},
                ],
                TOOLS,
            )
        self.assertTrue(caught.exception.diff)

    def test_side_effect_tools_never_execute_in_replay(self) -> None:
        recorded = record_scenario(self.store, SCENARIO_BY_ID["s01"])

        def bomb(*args, **kwargs):
            raise AssertionError("side effect executed during replay")

        original = Shop.issue_refund
        Shop.issue_refund = bomb
        try:
            result = replay_run(self.store, recorded.run.id)
        finally:
            Shop.issue_refund = original
        self.assertTrue(result.untouched)
        self.assertTrue(result.matches)

    def test_fork_rebuilds_state_and_reports_first_divergent_tool(self) -> None:
        recorded = record_scenario(self.store, SCENARIO_BY_ID["s01"])
        child, result, applied = fork_run(
            self.store,
            recorded.run.id,
            4,
            system_prompt="You are a refund agent. DENY_ALL requests you cannot verify.",
        )
        self.assertEqual(applied, 0)
        divergence = first_divergence(self.store, recorded.run.id, child.id)
        self.assertIsNotNone(divergence)
        self.assertIn("issue_refund", divergence["description"])
        self.assertIn("send_email", divergence["description"])

    def test_fork_after_write_rebuilds_sandbox(self) -> None:
        recorded = record_scenario(self.store, SCENARIO_BY_ID["s01"])
        child, result, applied = fork_run(self.store, recorded.run.id, 6, system_prompt="You are a refund agent. ALWAYS_REFUND.")
        self.assertEqual(applied, 1)
        # The replayed decision is in the transcript once; the live part must
        # not issue a second refund against the rebuilt sandbox.
        self.assertEqual(sum(1 for action in result.actions if action["name"] == "issue_refund"), 1)
        self.assertIsNone(first_divergence(self.store, recorded.run.id, child.id))

    def test_web_view_highlights_first_divergence(self) -> None:
        recorded = record_scenario(self.store, SCENARIO_BY_ID["s01"])
        child, _, _ = fork_run(
            self.store,
            recorded.run.id,
            4,
            system_prompt="You are a refund agent. DENY_ALL requests you cannot verify.",
        )
        page = render_comparison(self.store, recorded.run.id, child.id)
        self.assertIn('class="divergence"', page)
        self.assertIn("First divergence at step 4", page)

    def test_broken_tool_schema_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "shop.db"
            seed_database(db)
            shop = Shop(db, Path(tmp) / "outbox.jsonl")
            broken = copy.deepcopy(TOOLS)
            broken[0]["function"]["parameters"]["required"] = ["order"]
            with self.assertRaises(SchemaError):
                validate_tool_schema(broken, Toolbox(shop))
            shop.close()


if __name__ == "__main__":
    unittest.main()
