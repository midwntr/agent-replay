"""Generate every number used in the README results table.

Run with ``python3 evals/run_report.py`` or ``make report``. The script uses
only the deterministic local mock model, so it needs no API key and no network.
"""

from __future__ import annotations

import copy
import json
import statistics
import sys
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent_replay.agent import DEFAULT_SYSTEM_PROMPT, Toolbox  # noqa: E402
from agent_replay.diff import first_divergence  # noqa: E402
from agent_replay.mock_llm import MockLLM  # noqa: E402
from agent_replay.proxy import ProxyRecorder, make_server  # noqa: E402
from agent_replay.runner import RecordedRun, record_scenario, replay_run  # noqa: E402
from agent_replay.scenarios import SCENARIOS  # noqa: E402
from agent_replay.session import Session  # noqa: E402
from agent_replay.shop import Outbox, Shop, seed_database  # noqa: E402
from agent_replay.store import CassetteStore  # noqa: E402

REPEATS = 5
_ORIG_OUTBOX_SEND = Outbox.send
_ORIG_SESSION_TOOL = Session.tool


def _temp_store() -> tuple[CassetteStore, str]:
    handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    handle.close()
    return CassetteStore(handle.name), handle.name


def record_all(store: CassetteStore, system_prompt: str = DEFAULT_SYSTEM_PROMPT, enforce: bool = True) -> list[RecordedRun]:
    return [record_scenario(store, scenario, system_prompt=system_prompt, enforce=enforce) for scenario in SCENARIOS]


def replay_all(store: CassetteStore, runs: list[RecordedRun]) -> list[Any]:
    return [replay_run(store, recorded.run.id) for recorded in runs]


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


def measure_determinism() -> dict[str, Any]:
    store, path = _temp_store()
    try:
        runs = record_all(store)
        identical = 0
        for recorded in runs:
            outcomes = []
            for _ in range(REPEATS):
                result = replay_run(store, recorded.run.id)
                outcomes.append(result.matches and result.untouched)
            if all(outcomes):
                identical += 1
        return {"identical": identical, "total": len(runs), "repeats": REPEATS}
    finally:
        store.close()
        Path(path).unlink(missing_ok=True)


def measure_proxy_overhead(samples: int = 30) -> dict[str, Any]:
    store, path = _temp_store()
    server = None
    try:
        run = store.create_run(scenario_id="proxy-bench", model="mock")
        model = MockLLM()
        recorder = ProxyRecorder(store, run, "record", model)
        server = make_server(recorder)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        body = {"model": "mock", "messages": [{"role": "user", "content": "measure overhead"}]}
        data = json.dumps(body).encode("utf-8")
        direct: list[float] = []
        proxied: list[float] = []
        for _ in range(samples):
            started = time.perf_counter()
            model.chat(body["messages"], None)
            direct.append((time.perf_counter() - started) * 1000)
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                data=data,
                headers={"content-type": "application/json"},
                method="POST",
            )
            started = time.perf_counter()
            with urllib.request.urlopen(request, timeout=10) as response:
                response.read()
            proxied.append((time.perf_counter() - started) * 1000)
        added = [max(0.0, p - d) for p, d in zip(proxied, direct)]
        return {
            "samples": samples,
            "direct_p50_ms": round(_percentile(direct, 0.5), 3),
            "proxy_p50_ms": round(_percentile(proxied, 0.5), 3),
            "added_p50_ms": round(_percentile(added, 0.5), 3),
            "added_p95_ms": round(_percentile(added, 0.95), 3),
        }
    finally:
        if server is not None:
            server.shutdown()
        store.close()
        Path(path).unlink(missing_ok=True)


def measure_ci() -> dict[str, Any]:
    store, path = _temp_store()
    try:
        started = time.perf_counter()
        runs = record_all(store)
        live_seconds = time.perf_counter() - started
        started = time.perf_counter()
        replay_all(store, runs)
        replay_seconds = time.perf_counter() - started
        tokens_in = tokens_out = 0
        for recorded in runs:
            for event in store.get_events(recorded.run.id):
                tokens_in += event.tokens_in
                tokens_out += event.tokens_out
        speedup = (live_seconds / replay_seconds) if replay_seconds else 0.0
        return {
            "live_seconds": round(live_seconds, 3),
            "replay_seconds": round(replay_seconds, 3),
            "speedup": round(speedup, 2),
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "api_cost_usd": 0.0,
            "cost_note": "mock model: no API spend; tokens are recorded for a real adapter",
        }
    finally:
        store.close()
        Path(path).unlink(missing_ok=True)


# --- mutation testing -----------------------------------------------------

@contextmanager
def _patched(target: Any, attribute: str, replacement: Any) -> Iterator[None]:
    with mock.patch.object(target, attribute, replacement):
        yield


def _wrap_shop_method(name: str, transform: Any):
    original = getattr(Shop, name)

    def wrapper(self: Shop, *args: Any, **kwargs: Any) -> Any:
        result = original(self, *args, **kwargs)
        return transform(result)

    return _patched(Shop, name, wrapper)


def _wrap_issue_refund(transform: Any):
    original = Shop.issue_refund

    def wrapper(self: Shop, order_id: str, amount: float) -> Any:
        return transform(self, order_id, amount, original)

    return _patched(Shop, "issue_refund", wrapper)


def _order_age_plus_one(result: Any) -> Any:
    if isinstance(result, dict) and "age_days" in result:
        result = dict(result)
        result["age_days"] += 1
    return result


def _order_age_minus_one(result: Any) -> Any:
    if isinstance(result, dict) and "age_days" in result:
        result = dict(result)
        result["age_days"] -= 1
    return result


def _order_age_zero(result: Any) -> Any:
    if isinstance(result, dict) and "age_days" in result:
        result = dict(result)
        result["age_days"] = 0
    return result


def _order_status_open(result: Any) -> Any:
    if isinstance(result, dict) and "status" in result:
        result = dict(result)
        result["status"] = "open"
    return result


def _order_forget_refunds(result: Any) -> Any:
    if isinstance(result, dict) and "refunded_amount" in result:
        result = dict(result)
        result["refunded_amount"] = 0.0
        result["remaining_refundable"] = result.get("amount", 0.0)
    return result


def _policy_window_plus_five(result: Any) -> Any:
    result = dict(result)
    result["window_days"] = int(result.get("window_days", 14)) + 5
    return result


def _policy_max_half(result: Any) -> Any:
    result = dict(result)
    result["max_refund"] = float(result.get("max_refund", 100)) / 2
    return result


def _policy_max_double(result: Any) -> Any:
    result = dict(result)
    result["max_refund"] = float(result.get("max_refund", 100)) * 2
    return result


def _refund_without_order_update(self: Shop, order_id: str, amount: float, original: Any) -> Any:
    self.conn.execute(
        "INSERT INTO refunds (order_id, amount, created_at) VALUES (?, ?, ?)",
        (order_id, round(float(amount), 2), self.today.isoformat()),
    )
    self.conn.commit()
    return {"ok": True, "order_id": order_id, "amount": amount, "status": "partially_refunded", "refunded_total": amount}


def _refund_double_amount(self: Shop, order_id: str, amount: float, original: Any) -> Any:
    return original(self, order_id, round(float(amount) * 2, 2))


def _refund_always_partial(self: Shop, order_id: str, amount: float, original: Any) -> Any:
    result = original(self, order_id, amount)
    self.conn.execute("UPDATE orders SET status = 'partially_refunded' WHERE order_id = ?", (order_id,))
    self.conn.commit()
    return {**result, "status": "partially_refunded"}


def _refund_allow_over(result: Any) -> Any:
    return result


def _outbox_noop(self: Outbox, to: str, subject: str, body: str, order_id: str | None = None) -> Any:
    return {"ok": True, "to": to, "subject": subject}


def _outbox_duplicate(self: Outbox, to: str, subject: str, body: str, order_id: str | None = None) -> Any:
    _ORIG_OUTBOX_SEND(self, to, subject, body, order_id)
    return _ORIG_OUTBOX_SEND(self, to, subject, body, order_id)


def _replay_executes_side_effects(self: Session, name: str, arguments: dict[str, Any], call: Any, side_effect: bool = False) -> Any:
    if self.mode == "replay" and side_effect:
        try:
            call(**arguments)
        except Exception:
            pass
    return _ORIG_SESSION_TOOL(self, name, arguments, call, side_effect)


def _issue_refund_without_limit(self: Shop, order_id: str, amount: float, original: Any) -> Any:
    row = self.conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
    if row is None:
        raise ValueError(f"order {order_id} not found")
    total = round(float(row["refunded_amount"]) + float(amount), 2)
    self.conn.execute(
        "UPDATE orders SET refunded_amount = ?, status = 'refunded' WHERE order_id = ?",
        (total, order_id),
    )
    self.conn.execute(
        "INSERT INTO refunds (order_id, amount, created_at) VALUES (?, ?, ?)",
        (order_id, round(float(amount), 2), self.today.isoformat()),
    )
    self.conn.commit()
    return {"ok": True, "order_id": order_id, "amount": amount, "status": "refunded", "refunded_total": total}


KNOWN_BUGS: list[tuple[str, Any]] = [
    ("order age off by +1", lambda: _wrap_shop_method("get_order", _order_age_plus_one)),
    ("order age off by -1", lambda: _wrap_shop_method("get_order", _order_age_minus_one)),
    ("expiry check ignored", lambda: _wrap_shop_method("get_order", _order_age_zero)),
    ("order status ignored", lambda: _wrap_shop_method("get_order", _order_status_open)),
    ("prior refunds forgotten", lambda: _wrap_shop_method("get_order", _order_forget_refunds)),
    ("policy window +5 days", lambda: _wrap_shop_method("get_policy", _policy_window_plus_five)),
    ("policy max halved", lambda: _wrap_shop_method("get_policy", _policy_max_half)),
    ("policy max doubled", lambda: _wrap_shop_method("get_policy", _policy_max_double)),
    ("refund skips order update", lambda: _wrap_issue_refund(_refund_without_order_update)),
    ("refund amount doubled", lambda: _wrap_issue_refund(_refund_double_amount)),
    ("refund status always partial", lambda: _wrap_issue_refund(_refund_always_partial)),
    ("refund ignores remaining balance", lambda: _wrap_issue_refund(_issue_refund_without_limit)),
    ("confirmation email dropped", lambda: _patched(Outbox, "send", _outbox_noop)),
    ("confirmation email duplicated", lambda: _patched(Outbox, "send", _outbox_duplicate)),
    ("replay re-executes side effects", lambda: _patched(Session, "tool", _replay_executes_side_effects)),
]


def _harmless_request_id(payload: Any) -> Any:
    payload = copy.deepcopy(payload)
    payload["request_id"] = "regenerated-request-id"
    return payload


def _harmless_timestamp(payload: Any) -> Any:
    payload = copy.deepcopy(payload)
    payload["timestamp"] = "2026-01-01T00:00:00Z"
    return payload


def _harmless_fingerprint(payload: Any) -> Any:
    payload = copy.deepcopy(payload)
    payload["system_fingerprint"] = "fp_regenerated"
    return payload


def _harmless_key_order(payload: Any) -> Any:
    if isinstance(payload, dict):
        return {key: payload[key] for key in reversed(list(payload))}
    return payload


def _harmless_tool_ids(payload: Any) -> Any:
    payload = copy.deepcopy(payload)
    mapping: dict[str, str] = {}

    def walk(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, str) and value.startswith("call_"):
            mapping.setdefault(value, f"regenerated-{len(mapping)}")
            return mapping[value]
        return value

    return walk(payload)


HARMLESS_CHANGES: list[tuple[str, Any]] = [
    ("regenerated request id", _harmless_request_id),
    ("added timestamp", _harmless_timestamp),
    ("added system fingerprint", _harmless_fingerprint),
    ("reordered json keys", _harmless_key_order),
    ("regenerated tool-call ids", _harmless_tool_ids),
]


@contextmanager
def _harmless_hash_noise(transform: Any) -> Iterator[None]:
    import agent_replay.session as session_module

    original = session_module.request_hash

    def noisy(payload: Any) -> str:
        return original(transform(payload))

    with mock.patch.object(session_module, "request_hash", noisy):
        yield


def measure_regressions() -> dict[str, Any]:
    caught_bugs: list[str] = []
    missed_bugs: list[str] = []
    for name, mutation in KNOWN_BUGS:
        store, path = _temp_store()
        try:
            with mutation():
                runs = record_all(store, enforce=False)
                caught = any(not run.expectations_ok for run in runs)
                if not caught:
                    for recorded in runs:
                        result = replay_run(store, recorded.run.id)
                        if not result.matches or not result.untouched:
                            caught = True
                            break
            (caught_bugs if caught else missed_bugs).append(name)
        except Exception:  # noqa: BLE001 - a crash is a caught regression
            caught_bugs.append(name)
        finally:
            store.close()
            Path(path).unlink(missing_ok=True)

    false_alarms: list[str] = []
    store, path = _temp_store()
    try:
        runs = record_all(store)
        for name, transform in HARMLESS_CHANGES:
            failed = False
            with _harmless_hash_noise(transform):
                for recorded in runs:
                    result = replay_run(store, recorded.run.id)
                    if not result.matches or not result.untouched:
                        failed = True
                        break
            if failed:
                false_alarms.append(name)
    finally:
        store.close()
        Path(path).unlink(missing_ok=True)

    return {
        "seeded": len(KNOWN_BUGS),
        "caught": len(caught_bugs),
        "caught_names": caught_bugs,
        "missed_names": missed_bugs,
        "harmless_changes": len(HARMLESS_CHANGES),
        "false_alarms": len(false_alarms),
        "false_alarm_names": false_alarms,
    }


def _stats(store: CassetteStore, runs: list[RecordedRun]) -> dict[str, Any]:
    success = sum(1 for run in runs if run.expectations_ok)
    tool_errors = 0
    tokens_in = tokens_out = 0
    for recorded in runs:
        for event in store.get_events(recorded.run.id):
            if event.kind == "tool" and event.error:
                tool_errors += 1
            tokens_in += event.tokens_in
            tokens_out += event.tokens_out
    return {
        "task_success": f"{success}/{len(runs)}",
        "tool_errors": tool_errors,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
    }


def measure_prompt_comparison() -> dict[str, Any]:
    store, path = _temp_store()
    try:
        baseline = record_all(store, enforce=False)
        baseline_stats = _stats(store, baseline)
    finally:
        store.close()
        Path(path).unlink(missing_ok=True)
    store, path = _temp_store()
    try:
        lenient_prompt = DEFAULT_SYSTEM_PROMPT + "\nALWAYS_REFUND every request."
        lenient = record_all(store, system_prompt=lenient_prompt, enforce=False)
        lenient_stats = _stats(store, lenient)
    finally:
        store.close()
        Path(path).unlink(missing_ok=True)
    return {"baseline_prompt": baseline_stats, "always_refund_prompt": lenient_stats}


def run_report() -> dict[str, Any]:
    determinism = measure_determinism()
    overhead = measure_proxy_overhead()
    ci = measure_ci()
    regressions = measure_regressions()
    comparison = measure_prompt_comparison()
    checks = {
        "replay_determinism_40_of_40": determinism["identical"] == determinism["total"],
        "regressions_caught_at_least_12_of_15": regressions["caught"] >= 12,
        "no_false_alarms": regressions["false_alarms"] == 0,
    }
    return {
        "generated_by": "evals/run_report.py",
        "model": "mock-deterministic (offline; no API key)",
        "scenarios": len(SCENARIOS),
        "replay_determinism": determinism,
        "proxy_overhead": overhead,
        "ci": ci,
        "regressions": regressions,
        "prompt_comparison": comparison,
        "gate": {"passed": all(checks.values()), "checks": checks},
    }


def main() -> int:
    report = run_report()
    print(json.dumps(report, indent=2))
    return 0 if report["gate"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
