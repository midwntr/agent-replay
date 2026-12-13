"""Record, replay and fork scenarios end to end."""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .agent import DEFAULT_SYSTEM_PROMPT, AgentResult, Toolbox, run_agent
from .canonical import prompt_hash
from .mock_llm import MockLLM
from .scenarios import SCENARIO_BY_ID, Scenario
from .session import Session
from .shop import Shop, clone_sandbox, seed_database
from .store import CassetteStore, Event, Run
from .tools import use_session


@dataclass
class RecordedRun:
    run: Run
    result: AgentResult
    order_state: dict[str, Any] | None
    outbox_count: int
    refund_count: int
    expectations_ok: bool = True


@dataclass
class ReplayResult:
    run_id: str
    result: AgentResult
    untouched: bool
    matches: bool
    recorded_actions: list[dict[str, Any]]
    recorded_answer: str


def _seed_paths(root: Path, scenario: Scenario) -> tuple[Path, Path]:
    db = root / "seed.db"
    outbox = root / "seed_outbox.jsonl"
    seed_database(db, scenario.seed_orders())
    outbox.write_text("", encoding="utf-8")
    return db, outbox


def _working_copy(root: Path, seed_db: Path, seed_outbox: Path) -> tuple[Path, Path]:
    work_db, work_outbox = clone_sandbox(seed_db, seed_outbox, root / "work")
    return work_db, work_outbox


def check_expectations(scenario: Scenario, shop: Shop) -> None:
    state = shop.order_state(scenario.target_order) if scenario.target_order else None
    if scenario.target_order:
        assert state is not None, f"{scenario.id}: target order {scenario.target_order} missing"
        if scenario.expect_status is not None:
            assert state["status"] == scenario.expect_status, (
                f"{scenario.id}: status {state['status']} != {scenario.expect_status}"
            )
        assert abs(state["refunded_amount"] - scenario.expect_refunded) < 1e-6, (
            f"{scenario.id}: refunded {state['refunded_amount']} != {scenario.expect_refunded}"
        )
    assert shop.outbox.count() == scenario.expect_outbox, (
        f"{scenario.id}: outbox {shop.outbox.count()} != {scenario.expect_outbox}"
    )
    assert shop.refund_count() == scenario.expect_refunds, (
        f"{scenario.id}: refunds {shop.refund_count()} != {scenario.expect_refunds}"
    )


def record_scenario(
    store: CassetteStore,
    scenario: Scenario,
    model: Any = None,
    system_prompt: str = DEFAULT_SYSTEM_PROMPT,
    enforce: bool = True,
) -> RecordedRun:
    model = model or MockLLM()
    with tempfile.TemporaryDirectory(prefix=f"ar-{scenario.id}-") as tmp:
        root = Path(tmp)
        seed_db, seed_outbox = _seed_paths(root, scenario)
        work_db, work_outbox = _working_copy(root, seed_db, seed_outbox)
        shop = Shop(work_db, work_outbox)
        run = store.create_run(
            scenario_id=scenario.id,
            model=getattr(model, "name", "mock"),
            prompt_hash=prompt_hash(system_prompt),
        )
        session = Session(store, run, "record", model)
        toolbox = Toolbox(shop)
        with use_session(session):
            result = run_agent(session, toolbox, scenario.user_message, system_prompt)
        expectations_ok = True
        try:
            check_expectations(scenario, shop)
        except AssertionError:
            expectations_ok = False
            if enforce:
                store.finish_run(run.id, "failed")
                raise
        recorded = RecordedRun(
            run=run,
            result=result,
            order_state=shop.order_state(scenario.target_order) if scenario.target_order else None,
            outbox_count=shop.outbox.count(),
            refund_count=shop.refund_count(),
            expectations_ok=expectations_ok,
        )
        store.finish_run(run.id, "recorded" if expectations_ok else "failed")
        shop.close()
        return recorded


def system_prompt_from_run(store: CassetteStore, run_id: str) -> str:
    for event in store.get_events(run_id):
        if event.kind == "model":
            for message in event.request.get("messages", []):
                if message.get("role") == "system":
                    return message.get("content") or ""
    return DEFAULT_SYSTEM_PROMPT


def reconstruct(store: CassetteStore, run_id: str) -> tuple[list[dict[str, Any]], str]:
    actions: list[dict[str, Any]] = []
    answer = ""
    for event in store.get_events(run_id):
        if event.kind != "model" or not event.response:
            continue
        message = event.response.get("choices", [{}])[0].get("message", {})
        calls = message.get("tool_calls") or []
        if calls:
            for call in calls:
                try:
                    arguments = json.loads(call["function"].get("arguments") or "{}")
                except json.JSONDecodeError:
                    continue
                actions.append({"name": call["function"]["name"], "arguments": arguments})
        else:
            answer = message.get("content") or answer
    return actions, answer


def replay_run(store: CassetteStore, run_id: str) -> ReplayResult:
    run = store.get_run(run_id)
    if run is None:
        raise KeyError(f"run {run_id} not found")
    scenario = SCENARIO_BY_ID[run.scenario_id]
    system_prompt = system_prompt_from_run(store, run_id)
    with tempfile.TemporaryDirectory(prefix=f"ar-replay-{run_id}-") as tmp:
        root = Path(tmp)
        seed_db, seed_outbox = _seed_paths(root, scenario)
        work_db, work_outbox = _working_copy(root, seed_db, seed_outbox)
        shop = Shop(work_db, work_outbox)
        session = Session(store, run, "replay", None)
        toolbox = Toolbox(shop)
        with use_session(session):
            result = run_agent(session, toolbox, scenario.user_message, system_prompt)
        untouched = shop.refund_count() == 0 and shop.outbox.count() == 0
        for order in scenario.seed_orders():
            state = shop.order_state(order["order_id"])
            if state is None:
                continue
            if state["status"] != order["status"] or abs(state["refunded_amount"] - order["refunded_amount"]) > 1e-6:
                untouched = False
        shop.close()
        recorded_actions, recorded_answer = reconstruct(store, run_id)
        matches = result.actions == recorded_actions and result.final_answer == recorded_answer
        return ReplayResult(
            run_id=run_id,
            result=result,
            untouched=untouched,
            matches=matches,
            recorded_actions=recorded_actions,
            recorded_answer=recorded_answer,
        )


def _copy_events(store: CassetteStore, source: list[Event], run_id: str, before: int) -> int:
    copied = 0
    for event in source:
        if event.seq >= before:
            break
        store.append_event(
            Event(
                run_id=run_id,
                seq=event.seq,
                kind=event.kind,
                request_hash=event.request_hash,
                occurrence=event.occurrence,
                request=event.request,
                response=event.response,
                stream_chunks=event.stream_chunks,
                latency_ms=event.latency_ms,
                tokens_in=event.tokens_in,
                tokens_out=event.tokens_out,
                error=event.error,
            )
        )
        copied += 1
    return copied


def _rebuild_state(shop: Shop, parent_events: list[Event], before: int) -> int:
    applied = 0
    for event in parent_events:
        if event.seq >= before:
            break
        if event.kind != "tool" or not event.request.get("side_effect"):
            continue
        name = event.request.get("tool")
        arguments = event.request.get("arguments") or {}
        try:
            getattr(shop, name)(**arguments)
            applied += 1
        except Exception:
            # A recorded failed write leaves state unchanged, which is exactly
            # what the sandbox should show.
            continue
    return applied


def fork_run(
    store: CassetteStore,
    parent_id: str,
    at: int,
    system_prompt: str | None = None,
    model: Any = None,
) -> tuple[Run, AgentResult, int]:
    parent = store.get_run(parent_id)
    if parent is None:
        raise KeyError(f"run {parent_id} not found")
    scenario = SCENARIO_BY_ID[parent.scenario_id]
    parent_events = store.get_events(parent_id)
    if at < 0 or at > len(parent_events):
        raise ValueError(f"fork step {at} outside 0..{len(parent_events)}")
    prompt = system_prompt if system_prompt is not None else system_prompt_from_run(store, parent_id)
    model = model or MockLLM()
    child = store.create_run(
        scenario_id=parent.scenario_id,
        model=getattr(model, "name", parent.model),
        prompt_hash=prompt_hash(prompt),
        parent_run_id=parent_id,
        fork_step=at,
        status="forking",
    )
    _copy_events(store, parent_events, child.id, at)
    with tempfile.TemporaryDirectory(prefix=f"ar-fork-{child.id}-") as tmp:
        root = Path(tmp)
        seed_db, seed_outbox = _seed_paths(root, scenario)
        work_db, work_outbox = _working_copy(root, seed_db, seed_outbox)
        shop = Shop(work_db, work_outbox)
        applied = _rebuild_state(shop, parent_events, at)
        session = Session(store, child, "fork", model, fork_step=at)
        toolbox = Toolbox(shop)
        with use_session(session):
            result = run_agent(session, toolbox, scenario.user_message, prompt)
        shop.close()
    store.finish_run(child.id, "forked")
    return child, result, applied
