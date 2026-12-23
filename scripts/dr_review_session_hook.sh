#!/usr/bin/env bash
# SessionStart hook. Prints a systemMessage when the weekly DR review is
# late. Quiet when the latch is fresh. The model-change check is in
# CLAUDE.md because this hook does not know which model is seated.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
status="$("$ROOT/scripts/dr_review_due.sh" || true)"
case "$status" in
  due*)
    python3 -c 'import json,sys; print(json.dumps({"systemMessage": sys.argv[1]}))' \
      "DR posture review is due (${status}). Charter: docs/current/src/operations/dr-review.md. Run it before this session goes idle. Do not start the host backup."
    ;;
esac
exit 0
