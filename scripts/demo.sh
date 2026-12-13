#!/usr/bin/env bash
# Two-minute demo: record a run, replay it offline, fork at a step with a
# changed prompt, and show the first divergence.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
DB="$(mktemp -t agent-replay-demo.XXXXXX.db)"
trap 'rm -f "$DB"' EXIT

cli() { python3 -m agent_replay.cli --db "$DB" "$@"; }

echo "== 1. record a refund run =="
OUT="$(cli record s01)"
echo "$OUT"
RUN="$(printf '%s' "$OUT" | sed -n 's/.*run=//p')"

echo
echo "== 2. replay it offline (no model, no network) =="
cli replay "$RUN"

echo
echo "== 3. fork at step 4 with a changed system prompt =="
FORK="$(cli fork "$RUN" --at 4 --system-prompt 'You are a refund agent. DENY_ALL requests you cannot verify.')"
printf '%s\n' "$FORK"
CHILD="$(printf '%s' "$FORK" | python3 -c 'import json,sys; print(json.load(sys.stdin)["child_run"])')"

echo
echo "== 4. diff parent against fork =="
cli diff "$RUN" "$CHILD"

echo
echo "cassette: $DB (deleted on exit)"
