#!/usr/bin/env bash
# Membership hook. devenv owns processes.signals-iroh. This unit waits until
# that process has written its state file. It spawns the listener only when
# no supervisor is doing so.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
export PATH="/usr/local/bin:/usr/bin:/bin:${HOME}/.nix-profile/bin:${PATH:-}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
STATE="${SIGNALS_IROH_STATE_FILE:-$XDG_RUNTIME_DIR/signals-iroh.state}"
LOG_DIR="${SIGNALS_IROH_LOG_DIR:-/tmp/signals-iroh}"
PID_FILE="$LOG_DIR/unit_server.pid"
LOG_FILE="$LOG_DIR/unit_server.log"
mkdir -p "$LOG_DIR"

info() { echo "signals-iroh.service: $*"; }

ready() {
  [[ -s "$STATE" ]] || return 1
  local bind
  bind="$(awk -F= '$1=="bind" {print $2}' "$STATE")"
  [[ -n "$bind" ]] || return 1
  ss -uln | awk -v b="$bind" '$4==b {found=1} END {exit !found}'
}

if ready; then
  info "already READY ($(awk -F= '$1=="bind"{print $2}' "$STATE"))"
  exit 0
fi

info "waiting for the hub Iroh socket"
for i in $(seq 1 12); do
  if ready; then
    info "ready (iter=$i)"
    exit 0
  fi
  if pgrep -f 'signals_iroh_listen.sh|opslab-iroh-bridge listen' >/dev/null 2>&1; then
    sleep 1
    continue
  fi
  if [[ ! -f "$PID_FILE" ]]; then
    info "no supervisor — spawning scripts/signals_iroh_listen.sh"
    setsid "$ROOT/scripts/signals_iroh_listen.sh" >>"$LOG_FILE" 2>&1 < /dev/null &
    echo $! > "$PID_FILE"
  fi
  sleep 1
done

if ready; then
  info "ready"
  exit 0
fi
info "timed out waiting for $STATE" >&2
exit 1
