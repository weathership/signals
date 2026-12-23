#!/usr/bin/env bash
# Print whether the weekly DR review is due.
#   due never-reviewed
#   due unreadable-state
#   due age <seconds>
#   ok <reviewed_utc>
# Age only: due when the latch is at least MAX_AGE seconds old.
# A zero limit is due immediately, including a latch written this second.
# The seated model also compares last-review.json "model".
# Exit 0 either way.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STATE="${1:-${DR_REVIEW_STATE:-$ROOT/build/dr-review/last-review.json}}"
MAX_AGE="${DR_REVIEW_MAX_AGE_SEC:-604800}"

if [ ! -f "$STATE" ]; then
  printf 'due never-reviewed\n'
  exit 0
fi

python3 - "$STATE" "$MAX_AGE" <<'PY'
import json
import sys
from datetime import datetime, timezone

path, max_age = sys.argv[1], int(sys.argv[2])
try:
    doc = json.loads(open(path, encoding="utf-8").read())
    raw = str(doc["reviewed_utc"])
    reviewed = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
    print("due unreadable-state")
    raise SystemExit(0)
age = int((datetime.now(timezone.utc) - reviewed).total_seconds())
# >= so a zero limit marks a same-second latch due. The default 604800
# still leaves a fresh latch ok; it becomes due on the 7-day boundary.
if age >= max_age:
    print(f"due age {age}")
else:
    print(f"ok {raw}")
PY
