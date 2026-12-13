# Agent Replay

Record an LLM agent run, replay it offline with identical results, then fork it at any step to test a new prompt or model. Built for deterministic replay and divergence testing in CI, not as another trace viewer.

Agent bugs are hard to reproduce because model and tool outputs change between runs. Agent Replay stores every model and tool exchange in a SQLite cassette. Replay matches requests by content, never by network call, so a replayed run is reproducible with no API key and no network. A fork serves the first `k` steps from the cassette, rebuilds the world in a throwaway sandbox, and goes live from step `k`.

## Architecture

```text
scenario (user message, seeded shop DB)
    |
    v
refund agent loop ───────────────┐
    |                            │
    |  model request             │  tool call
    v                            v
Session ──> match key      @recorded_tool ──> shop SQLite + outbox
    |       (kind, hash,          |
    |        occurrence)          |
    +── record: call live, append events
    +── replay: serve cassette only (never call live)
    +── fork:   replay seq < k, live seq >= k on a sandbox copy
    |
    v
SQLite cassette: runs(id, parent_run_id, fork_step, ...)
                 events(run_id, seq, kind, request_hash, occurrence,
                        request_json, response_json, stream_chunks_json, ...)
    ^
    |
OpenAI-compatible proxy  /v1/chat/completions  (JSON + SSE, record/replay)

CLI: record | replay | fork | diff | test | report | serve
Web: one page, two runs side by side, first divergence highlighted
```

Matching is on `(kind, request_hash, occurrence)`. Requests are canonicalised first: keys sorted, timestamps/request ids stripped, random tool-call ids rewritten in encounter order. That makes identical repeated calls distinguishable and lets parallel calls match regardless of completion order.

## Quickstart

Python 3.12+ and nothing else. No API key, no network, no Docker.

```bash
python3 -m unittest discover -s tests -v   # unit + integration tests
python3 -m agent_replay.cli test           # record + replay all 40 scenarios
make report                               # regenerate the numbers below
bash scripts/demo.sh                      # record, replay, fork, diff
```

Optional extras (real model, alternate test runner):

```bash
cp .env.example .env                      # set LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
pip install -r requirements.txt
```

With `LLM_BASE_URL` and `LLM_API_KEY` set, `openai_client.client_from_env()` returns a real OpenAI-compatible adapter. Without them it returns the deterministic local mock, clearly labelled `mock-deterministic`.

## Results

Every number is produced by `evals/run_report.py` (`make report`) using the offline mock model. Timings are from one machine and will vary.

| Metric | Result |
| --- | --- |
| Replay determinism | **40/40** runs identical, 5 repeats each |
| Proxy overhead | **p50 +1.76 ms**, **p95 +3.37 ms** added |
| CI time, 40 scenarios | **0.19 s** live vs **0.18 s** replay |
| CI API cost | **$0.00** (mock model, no key) |
| Regression detection | **14/15** seeded bugs caught, **0** false alarms on 5 harmless changes |
| Prompt A, baseline | **40/40** task success, 2 tool errors, 1700 in / 1373 out tokens |
| Prompt B, always-refund | **27/40** task success, 2 tool errors, 1830 in / 1413 out tokens |

The regression suite deliberately misses one seeded bug ("prior refunds forgotten"); the honest count is kept rather than tuned away.

## What is included

- **Model proxy** (`agent_replay/proxy.py`): OpenAI-compatible `/v1/chat/completions`, JSON and SSE streaming, record or replay.
- **Tool wrapper** (`agent_replay/tools.py`): `@recorded_tool(side_effect=True|False)`.
- **Cassette store** (`agent_replay/store.py`): SQLite runs and events.
- **CLI** (`agent_replay/cli.py`): `record`, `replay`, `fork`, `diff`, `test`, `report`, `list`, `serve`.
- **Web view** (`agent_replay/web.py`): two runs side by side with the first divergence highlighted.
- **Sample agent** (`agent_replay/agent.py`): refund support over a seeded SQLite shop with `get_order`, `get_policy`, `issue_refund` and `send_email` (local outbox).
- **40 scenarios** (`agent_replay/scenarios.py`): eligible, expired, partial, wrong order, duplicate, angry, injected note, over limit, cancelled, tool timeout, malformed arguments and more.

## Design decisions

Short version; `DECISIONS.md` has the milestone-by-milestone record.

- Content matching plus occurrence, not sequence numbers, so repeated and reordered calls are unambiguous.
- Strict replay: a miss raises `ReplayMiss` with a field-level diff and never falls back to the network.
- Side-effect tools never execute in replay; recorded responses are returned.
- Forks rebuild state by applying recorded writes to a sandbox copy of the seed DB and outbox.
- Stdlib-first: SQLite is required by the spec, so it is the only real dependency. Typer/FastAPI/httpx stay optional.
- The mock model is clearly labelled and swapped for a real OpenAI-compatible adapter through environment variables.

## Limitations

- The offline model is a deterministic rule-based mock. It exercises the harness, not real LLM quality.
- 40 scenarios are hand-authored, not independently labelled; success rates are agreement with those fixtures.
- Fork rebuild applies recorded write calls. In-memory state of a real tool is not reconstructed.
- The agent loop is non-streaming; streaming is covered by the proxy integration tests.
- Single-process SQLite store, no auth, no multi-tenant isolation.
- The CLI is argparse-based and the web view uses `http.server`; the spec's Typer/FastAPI are not required for the offline demo.
- Docker Compose is only a convenience wrapper around the offline gate; there is no PostgreSQL anywhere.

## Layout

```text
agent_replay/    library: canonical, store, session, tools, agent, proxy, web, cli
evals/           run_report.py: every number above, with a CI gate
tests/           unittest suite (also runnable with pytest)
scripts/         demo.sh
```
