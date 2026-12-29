#!/usr/bin/env bash
# Hub Iroh endpoint. Devenv process signals-iroh and signals-iroh.service
# both exec this. One flock, so the second start leaves the socket to the
# first. The Warp address is read from the CloudflareWARP interface. The
# UDP port is chosen by the kernel when SIGNALS_IROH_UDP_PORT is unset.
# SIGNALS_IROH_PEER_ID is required: a handshake from any other endpoint is
# closed before a stream is read.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${SIGNALS_IROH_ENV_FILE:-${HOME}/.config/signals/iroh.env}"
if [[ -r "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
fi

SECRET="${SIGNALS_IROH_SECRET_FILE:-${HOME}/.config/signals/iroh.secret}"
BIN="${SIGNALS_IROH_BIN:-${HOME}/local/src/zhnfs/virtual-operations-AI-lab/bridge/target/release/opslab-iroh-bridge}"
STATE="${SIGNALS_IROH_STATE_FILE:-${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/signals-iroh.state}"
LOCK="${SIGNALS_IROH_LOCK_FILE:-${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/signals-iroh.lock}"

if [[ -z "${SIGNALS_IROH_PEER_ID:-}" ]]; then
  echo "signals-iroh: SIGNALS_IROH_PEER_ID is required" >&2
  exit 1
fi
if [[ ! -r "$SECRET" ]]; then
  echo "signals-iroh: secret is not readable: $SECRET" >&2
  exit 1
fi
if [[ ! -x "$BIN" ]]; then
  echo "signals-iroh: listener binary is missing: $BIN" >&2
  exit 1
fi

warp_ip="$(ip -4 -o addr show dev CloudflareWARP 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -1)"
if [[ -z "$warp_ip" ]]; then
  echo "signals-iroh: CloudflareWARP has no IPv4 address" >&2
  exit 1
fi
# 55592 is the port the opslab laptop dials. Override with SIGNALS_IROH_UDP_PORT.
port="${SIGNALS_IROH_UDP_PORT:-55592}"
bind="${warp_ip}:${port}"

mkdir -p "$(dirname "$LOCK")" "$(dirname "$STATE")"
exec 9>>"$LOCK"
if ! flock -n 9; then
  echo "signals-iroh: already running"
  exit 0
fi

export SIGNALS_IROH_STATE_FILE="$STATE"
export SIGNALS_IROH_PEER_ID
exec "$BIN" listen "$SECRET" "$bind"
