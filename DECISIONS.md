# Decisions

Milestone-by-milestone record of what was chosen, what was rejected, and why.

## Cross-cutting

- **Stdlib-first.** The core, CLI, proxy, web view and tests use only the Python standard library. `requirements.txt` lists optional extras (`pytest`, `httpx`).
  - Rejected: requiring FastAPI/Typer/httpx to run the demo. The spec names them in the stack, but SQLite is the only component the spec makes mandatory, and an offline demo should not need an install step.
  - Compromise: the OpenAI-compatible proxy is a real HTTP server (`http.server`), the web view is a real HTML page, and the CLI exposes every required command. Swapping in FastAPI/Typer later does not change the cassette contract.
- **SQLite only.** Mandated for the cassette store, and reused for the shop database. No PostgreSQL and no Docker daemon are needed. `docker-compose.yml` is an optional wrapper around the offline gate.
- **Offline model is a labelled mock.** `MockLLM` is a deterministic rule-based policy, not a language model. `openai_client.client_from_env()` uses a real OpenAI-compatible endpoint only when `LLM_BASE_URL` and `LLM_API_KEY` are set.
- **No invented numbers.** README values come from `evals/run_report.py` (`make report`).

## Milestone 1: sample agent and 10 scenarios

- Chose a refund agent over a seeded SQLite shop with `get_order`, `get_policy`, `issue_refund`, `send_email` (JSONL outbox).
- Scenarios assert final order status, refunded amount, refund row count and outbox count, not just the final answer.
- Rejected a free-form chat transcript as the only artifact: final database and outbox state are the ground truth.
- The spec asks for 10 scenarios here and 40 later; the same 40-scenario set is used throughout and grows only in the final report, so earlier milestones run the full set.

## Milestone 2: proxy and tool recording

- Cassette schema follows the spec: `runs` and `events`, with `stream_chunks_json`, `tokens_in/out`, `error`.
- The proxy speaks the OpenAI wire format (`/v1/chat/completions`) including SSE streaming and tool calls. Streaming chunks are stored verbatim and replayed verbatim; a non-streaming response is also stored for inspection.
- `@recorded_tool` routes through a `ContextVar` session. Outside a session it is a plain function, which keeps tools usable in isolation.
- Rejected recording only the final completion: stream replay would then differ from the original client experience.

## Milestone 3: strict replay

- Matching is `(kind, request_hash, occurrence)`, with canonicalisation sorting keys, dropping volatile keys and rewriting tool-call ids in encounter order.
- A miss raises `ReplayMiss`, prints the nearest recording and a field-level diff, and never calls the real API.
- Side-effect tools never execute during replay. In fact all tools replay from the cassette, which is stricter than the spec's minimum and makes determinism unconditional.
- Verified by replaying all 40 runs into a fresh sandbox and asserting the shop database and outbox are byte-for-byte at seed state.

## Milestone 4: fork and diff

- Fork copies events before `k` into the child run, rebuilds a sandbox by re-applying recorded side-effect calls, then goes live from `k`.
- Before `k`, events are served by sequence, because a changed system prompt would otherwise fail hash matching on steps that are supposed to come from the cassette. From `k` on, matching is live and the new prompt takes effect.
- All fork writes go to the sandbox copy, never the seed database or the original outbox. This is what stops a fork from repeating a real refund.
- `diff` reports the first divergent tool name, then the first divergent argument, then the first divergent answer. Request-only differences (such as a changed prompt) are not reported as the divergence because the meaningful result is the tool call they cause.
- Rejected re-executing every step in the sandbox: that would drift from the cassette and defeat deterministic replay.

## Milestone 5: `agent-replay test` in CI

- `agent-replay test` records and replays all 40 scenarios, fails on transcript mismatch or sandbox mutation, and validates tool schemas against the Python signatures.
- The gate self-check deliberately breaks a schema (`required: ["order"]`) and asserts it is rejected, proving the check is sensitive rather than always green.
- GitHub Actions runs the unittest suite, the gate and the report with no API key or secrets.

## Milestone 6: web view, 40 scenarios, report

- The web view renders both runs in a table and marks the first divergence row.
- `evals/run_report.py` measures: determinism over 5 repeats, proxy added latency (paired direct vs loopback HTTP), CI time, token counts, 15 seeded bugs vs 5 harmless changes, and two prompts.
- Regression bugs are real behavioural mutations (age off-by-one, ignored status, doubled refund, dropped email, replay re-executing writes, and so on). Harmless changes are volatile-field noise, key reordering and regenerated tool ids that canonicalisation must ignore.
- The suite catches 14 of 15 seeded bugs and raises 0 false alarms. The missed bug ("prior refunds forgotten") is reported as-is instead of adding a test that only exists to make the number look better.
- Cost is reported as $0.00 because the mock calls no paid API; token counts are still recorded so a real adapter's cost can be computed. Rejected: inventing a per-token price.
- Replay time is close to live time because the mock model is nearly free. With a real model the replay side skips network and model inference entirely, so the gap would be much larger.

## Spec ambiguities and how they were handled

- **"Parallel tool calls finishing in any order."** Matching by hash does this for calls with different arguments. For identical concurrent calls, `occurrence` is assigned at dispatch, not completion, so the pair stays distinguishable. The agent loop itself is sequential; the proxy/store tests cover the matching property.
- **"Proxy overhead p50/p95."** Interpreted as added wall time of a loopback HTTP round trip versus a direct in-process model call, paired per sample. It includes HTTP and JSON overhead, not model time.
- **"CI cost and time."** With the offline mock there is no API cost, so cost is $0 and time is the measured comparison. A real adapter would populate tokens (already recorded) and could price them.
