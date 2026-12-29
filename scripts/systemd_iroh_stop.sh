#!/usr/bin/env bash
# Stop the listener this unit spawned. A devenv-owned process is left for
# `devenv processes stop signals-iroh`.
set -euo pipefail
LOG_DIR="${SIGNALS_IROH_LOG_DIR:-/tmp/signals-iroh}"
PID_FILE="$LOG_DIR/unit_server.pid"
if [[ -f "$PID_FILE" ]]; then
  pid="$(cat "$PID_FILE" || true)"
  if [[ -n "${pid:-}" ]] && kill -0 "$pid" 2>/dev/null; then
    echo "signals-iroh.service: TERM pid=$pid"
    kill -TERM "$pid" 2>/dev/null || true
    for _ in 1 2 3 4 5; do
      kill -0 "$pid" 2>/dev/null || break
      sleep 1
    done
    kill -KILL "$pid" 2>/dev/null || true
  fi
  rm -f "$PID_FILE"
fi
echo "signals-iroh.service: stop done"
