"""Command line: record, replay, fork, diff, test, report, serve."""

from __future__ import annotations

import argparse
import copy
import json
import sys
import tempfile
from pathlib import Path

from .agent import TOOLS, SchemaError, Toolbox, validate_tool_schema
from .diff import first_divergence
from .runner import fork_run, record_scenario, replay_run
from .scenarios import SCENARIOS, SCENARIO_BY_ID
from .shop import Shop, seed_database
from .store import CassetteStore


def _store(path: str | None) -> CassetteStore:
    return CassetteStore(path or "agent_replay.db")


def cmd_record(args: argparse.Namespace) -> int:
    store = _store(args.db)
    scenarios = SCENARIOS if args.scenario == "all" else [SCENARIO_BY_ID[args.scenario]]
    for scenario in scenarios:
        recorded = record_scenario(store, scenario)
        print(f"recorded {scenario.id} run={recorded.run.id}")
    store.close()
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    store = _store(args.db)
    runs = store.list_runs() if args.run == "all" else [store.get_run(args.run)]
    failures = 0
    for run in runs:
        if run is None:
            print(f"run {args.run} not found", file=sys.stderr)
            return 2
        result = replay_run(store, run.id)
        status = "ok" if result.matches and result.untouched else "FAIL"
        if status == "FAIL":
            failures += 1
        print(f"replay {run.scenario_id} run={run.id} {status} untouched={result.untouched} matches={result.matches}")
    store.close()
    return 1 if failures else 0


def cmd_fork(args: argparse.Namespace) -> int:
    store = _store(args.db)
    child, result, applied = fork_run(store, args.run, args.at, system_prompt=args.system_prompt)
    divergence = first_divergence(store, args.run, child.id)
    print(json.dumps(
        {
            "child_run": child.id,
            "fork_step": args.at,
            "rebuilt_write_calls": applied,
            "final_answer": result.final_answer,
            "first_divergence": divergence,
        },
        indent=2,
    ))
    store.close()
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    store = _store(args.db)
    divergence = first_divergence(store, args.left, args.right)
    store.close()
    if divergence is None:
        print("runs are identical")
        return 0
    print(json.dumps(divergence, indent=2))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    store = _store(args.db)
    for run in store.list_runs():
        print(f"{run.id}  {run.scenario_id}  {run.status}  parent={run.parent_run_id or '-'}  fork={run.fork_step if run.fork_step is not None else '-'}")
    store.close()
    return 0


def cmd_test(args: argparse.Namespace) -> int:
    path = args.db
    cleanup = None
    if path is None or path == ":memory:":
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        handle.close()
        cleanup = handle.name
        path = handle.name
    store = CassetteStore(path)
    failures: list[str] = []
    for scenario in SCENARIOS:
        try:
            recorded = record_scenario(store, scenario)
            replayed = replay_run(store, recorded.run.id)
            if not replayed.matches:
                failures.append(f"{scenario.id}: replay transcript differs")
            if not replayed.untouched:
                failures.append(f"{scenario.id}: replay touched database or outbox")
        except Exception as exc:  # noqa: BLE001 - report every scenario failure
            failures.append(f"{scenario.id}: {type(exc).__name__}: {exc}")
    # Prove the gate is sensitive to a broken tool schema.
    schema_guard = "ok"
    broken = copy.deepcopy(TOOLS)
    broken[0]["function"]["parameters"]["required"] = ["order"]
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "shop.db"
        seed_database(db)
        shop = Shop(db, Path(tmp) / "outbox.jsonl")
        try:
            validate_tool_schema(broken, Toolbox(shop))
        except SchemaError:
            pass
        else:
            schema_guard = "FAIL: broken schema was accepted"
        shop.close()
    store.close()
    if cleanup:
        Path(cleanup).unlink(missing_ok=True)
    if failures:
        for failure in failures:
            print(f"FAIL {failure}")
    print(f"scenarios: {len(SCENARIOS) - len(failures)}/{len(SCENARIOS)} passed")
    print(f"schema_guard: {schema_guard}")
    return 1 if failures or schema_guard != "ok" else 0


def cmd_report(args: argparse.Namespace) -> int:
    from evals.run_report import run_report

    report = run_report()
    print(json.dumps(report, indent=2))
    return 0 if report["gate"]["passed"] else 1


def cmd_serve(args: argparse.Namespace) -> int:
    from .web import serve

    store = _store(args.db)
    serve(store, args.left, args.right, port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-replay", description="Record, replay and fork LLM agent runs")
    parser.add_argument("--db", default=None, help="cassette database path (default agent_replay.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    record = sub.add_parser("record", help="record a scenario")
    record.add_argument("scenario", help="scenario id or 'all'")
    record.set_defaults(func=cmd_record)

    replay = sub.add_parser("replay", help="replay a run offline")
    replay.add_argument("run", help="run id or 'all'")
    replay.set_defaults(func=cmd_replay)

    fork = sub.add_parser("fork", help="fork a run at a step")
    fork.add_argument("run")
    fork.add_argument("--at", type=int, required=True)
    fork.add_argument("--system-prompt", default=None)
    fork.set_defaults(func=cmd_fork)

    diff = sub.add_parser("diff", help="show the first divergence between two runs")
    diff.add_argument("left")
    diff.add_argument("right")
    diff.set_defaults(func=cmd_diff)

    test = sub.add_parser("test", help="CI gate: record + replay every scenario")
    test.set_defaults(func=cmd_test)

    listing = sub.add_parser("list", help="list runs")
    listing.set_defaults(func=cmd_list)

    report = sub.add_parser("report", help="run the evaluation report")
    report.set_defaults(func=cmd_report)

    serve = sub.add_parser("serve", help="serve the two-run web view")
    serve.add_argument("left")
    serve.add_argument("right")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
