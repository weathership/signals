#!/usr/bin/env bash
# Publish one federated project's devenv Postgres into the shared lab RustFS.
#
# Contract: config/platform/peer-contract.json → devenv_postgres_backup
#
#   s3://signals-backup/projects/<project-id>/postgres/<UTC-stamp>/
#     <db>.dump          pg_dump -Fc --no-owner --no-acl
#     roles.sql          pg_dumpall --roles-only --no-role-passwords
#     MANIFEST.json
#     SHA256SUMS
#   s3://signals-backup/projects/<project-id>/postgres/LATEST
#     the stamp id of the last complete publish
#
# Signals runs this for project id "signals" (Postgres :5455). Each peer with
# its own pg_port or engine_pg_port runs the same script with --project.
# Peers are clients of RustFS :9010. They do not bind it.
#
# The upload target is the contract endpoint only. AWS_* and SIGNALS_RUSTFS_URL
# cannot retarget it. roles.sql omits password hashes so the object store that
# the host backup ships does not carry role secrets.
#
# Usage:
#   scripts/devenv_postgres_rustfs.sh
#   scripts/devenv_postgres_rustfs.sh --from <stamp>/postgres
#   scripts/devenv_postgres_rustfs.sh --project aegir
#   scripts/devenv_postgres_rustfs.sh --print-destination --project aegir --stamp 20261223T030000Z
#   scripts/devenv_postgres_rustfs.sh --pull [STAMP]
#   scripts/devenv_postgres_rustfs.sh --apply [STAMP]
#
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/signals_data_root.sh
source "$ROOT/scripts/signals_data_root.sh"
signals_resolve_data_root

CONTRACT="$ROOT/config/platform/peer-contract.json"
PROJECT="${SIGNALS_PROJECT_ID:-signals}"
STAMP=""
FROM=""
MODE="publish"
PORT_OVERRIDE=""
# Devenv exports PGHOST as a unix-socket directory. The contract instance is
# TCP on loopback. A socket path would skip that port, so ignore it unless
# --host names a loopback address.
PGHOST_ARG=""
PGUSER="${PGUSER:-${USER:-${LOGNAME:-$(id -un)}}}"

usage() {
  sed -n '2,28p' "$0" | sed 's/^# \?//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --project) PROJECT="${2:-}"; shift 2 ;;
    --stamp) STAMP="${2:-}"; shift 2 ;;
    --port) PORT_OVERRIDE="${2:-}"; shift 2 ;;
    --from) FROM="${2:-}"; shift 2 ;;
    --host) PGHOST_ARG="${2:-}"; shift 2 ;;
    --user) PGUSER="${2:-}"; shift 2 ;;
    --pull) MODE="pull"; shift ;;
    --apply) MODE="apply"; shift ;;
    --print-destination) MODE="print"; shift ;;
    -h|--help) usage; exit 0 ;;
    *)
      if [ -z "$STAMP" ] && [[ "$1" != -* ]]; then
        STAMP="$1"
        shift
      else
        echo "Unknown arg: $1" >&2
        usage >&2
        exit 2
      fi
      ;;
  esac
done

if [ "$MODE" = "publish" ] && [ -z "$STAMP" ]; then
  STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
fi

if [ -n "$PGHOST_ARG" ]; then
  PGHOST="$PGHOST_ARG"
else
  case "${PGHOST:-}" in
    127.0.0.1|localhost) ;;
    *) PGHOST="127.0.0.1" ;;
  esac
fi

PLAN="$(mktemp)"
MC_CFG="$(mktemp -d)"
chmod 700 "$MC_CFG"
cleanup() {
  rm -rf "$MC_CFG"
  rm -f "$PLAN"
}
trap cleanup EXIT

python3 - "$CONTRACT" "$PLAN" "$PROJECT" "$STAMP" "$MODE" "$PORT_OVERRIDE" "$PGHOST" <<'PY'
import json
import os
import shlex
import sys
from urllib.parse import urlparse

contract_path, plan_path, project, stamp, mode, port_override, pghost = sys.argv[1:8]

def die(msg: str, code: int = 2) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    raise SystemExit(code)

if not os.path.isfile(contract_path):
    die(f"peer contract missing: {contract_path}", 1)
with open(contract_path, encoding="utf-8") as fh:
    contract = json.load(fh)
spec = contract.get("devenv_postgres_backup")
if not isinstance(spec, dict):
    die("peer contract has no devenv_postgres_backup object", 1)

endpoint = str(spec.get("endpoint") or "")
bucket = str(spec.get("bucket") or "")
keep = int(spec.get("keep_daily") or 14)
override = os.environ.get("SIGNALS_RUSTFS_URL", "")
if override and override != endpoint:
    die(
        "SIGNALS_RUSTFS_URL does not match devenv_postgres_backup.endpoint; refusing to retarget the upload",
        1,
    )
parsed = urlparse(endpoint)
if parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost"):
    die(f"devenv postgres backup endpoint must be loopback RustFS, got {endpoint}", 1)
if bucket != "signals-backup":
    die(f"devenv postgres backup bucket must be signals-backup, got {bucket}", 1)
if keep < 1:
    die("keep_daily must be >= 1", 1)

import re
if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", project):
    die(f"project id is not a peer id: {project}")
peers = {p.get("id"): p for p in contract.get("peers") or [] if isinstance(p, dict)}
peer = peers.get(project)
if peer is None:
    die(f"project {project} is not in the peer contract")
if port_override:
    if not re.fullmatch(r"[0-9]+", port_override):
        die(f"port is not numeric: {port_override}")
    port = int(port_override)
else:
    raw = peer.get("pg_port", peer.get("engine_pg_port"))
    if raw is None:
        die(f"{project} has no pg_port or engine_pg_port; nothing to publish")
    port = int(raw)
if port < 1 or port > 65535:
    die(f"port out of range: {port}")
host = urlparse("http://" + pghost if "://" not in pghost else pghost).hostname or pghost
if host not in ("127.0.0.1", "localhost"):
    die(f"devenv postgres host must be loopback, got {pghost}")

if mode == "print" and not stamp:
    die("--print-destination requires --stamp")
if stamp and not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", stamp):
    die(f"stamp must be YYYYMMDDTHHMMSSZ, got {stamp}")
if mode in ("pull", "apply") and stamp == "":
    stamp = ""  # LATEST resolved later

required_map = spec.get("required_databases") or {}
required = required_map.get(project) or []
if not isinstance(required, list):
    die("required_databases must be a list per project")
prefix = f"projects/{project}/postgres/{stamp}" if stamp else ""
s3url = f"s3://{bucket}/{prefix}/" if prefix else ""

lines = [
    f"BUCKET={shlex.quote(bucket)}",
    f"ENDPOINT={shlex.quote(endpoint)}",
    f"KEEP_DAILY={keep}",
    f"PROJECT={shlex.quote(project)}",
    f"STAMP={shlex.quote(stamp)}",
    f"PREFIX={shlex.quote(prefix)}",
    f"S3URL={shlex.quote(s3url)}",
    f"PGPORT={port}",
    f"REQUIRED={shlex.quote(','.join(str(x) for x in required))}",
]
with open(plan_path, "w", encoding="utf-8") as fh:
    fh.write("\n".join(lines) + "\n")
PY

# shellcheck disable=SC1090
source "$PLAN"

if [ "$MODE" = "print" ]; then
  printf '%s\n' "$S3URL"
  exit 0
fi

resolve_mc() {
  local candidate
  for candidate in \
    "${SIGNALS_MC_BIN:-}" \
    "$ROOT/.devenv/profile/bin/mc" \
    "$(command -v mc 2>/dev/null || true)"
  do
    if [ -n "$candidate" ] && [ -x "$candidate" ]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

MC="$(resolve_mc)" || {
  echo "ERROR: mc not on PATH (enter the devenv shell)" >&2
  exit 1
}

mc_do() {
  # Private config dir. Drop AWS endpoint/profile so a devenv or restic shell
  # cannot send these dumps at the host backup bucket.
  env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN \
      -u AWS_ENDPOINT_URL -u AWS_ENDPOINT_URL_S3 -u AWS_PROFILE \
      -u AWS_DEFAULT_PROFILE -u AWS_CONFIG_FILE -u AWS_SHARED_CREDENTIALS_FILE \
      RUSTFS_CLIENT_CONFIG_DIR="$MC_CFG" \
      DEVENV_ROOT="$ROOT" \
      DEVENV_STATE="${DEVENV_STATE:-$ROOT/.devenv/state}" \
      "$MC" --config-dir "$MC_CFG" "$@"
}

ACCESS="${RUSTFS_ACCESS_KEY:-rustfsadmin}"
SECRET="${RUSTFS_SECRET_KEY:-rustfsadmin}"
mc_do alias set rustfs "$ENDPOINT" "$ACCESS" "$SECRET" --api S3v4 --path on >/dev/null

alias_url() {
  printf 'rustfs/%s/%s' "$BUCKET" "$1"
}

gentle() {
  if ionice -c 3 true >/dev/null 2>&1; then
    nice -n 19 ionice -c 3 "$@"
  else
    nice -n 19 "$@"
  fi
}

valid_db() {
  [[ "$1" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]
}

pg_ready() {
  command -v pg_isready >/dev/null 2>&1 \
    && pg_isready -h "$PGHOST" -p "$PGPORT" -q
}

download_stamp() {
  local stamp="$1" dest="$2" stage
  mkdir -p "${SIGNALS_BACKUP_DIR}/devenv-postgres"
  stage="$(mktemp -d "${SIGNALS_BACKUP_DIR}/devenv-postgres/.stage.XXXXXX")"
  echo "  pull s3://${BUCKET}/projects/${PROJECT}/postgres/${stamp}/ → $dest"
  mc_do cp --recursive "$(alias_url "projects/${PROJECT}/postgres/${stamp}/")" "$stage/"
  if [ ! -s "$stage/SHA256SUMS" ] || [ ! -s "$stage/MANIFEST.json" ]; then
    echo "ERROR: stamp $stamp is missing MANIFEST.json or SHA256SUMS" >&2
    rm -rf "$stage"
    exit 1
  fi
  if ! (cd "$stage" && sha256sum -c SHA256SUMS --quiet); then
    echo "ERROR: SHA256SUMS mismatch for $stamp" >&2
    rm -rf "$stage"
    exit 1
  fi
  mkdir -p "$(dirname "$dest")"
  rm -rf "$dest"
  mv "$stage" "$dest"
}

resolve_latest_stamp() {
  local tmp
  tmp="$(mktemp)"
  mc_do cp "$(alias_url "projects/${PROJECT}/postgres/LATEST")" "$tmp" >/dev/null
  STAMP="$(tr -d '[:space:]' < "$tmp")"
  rm -f "$tmp"
  python3 - "$CONTRACT" "$PLAN" "$PROJECT" "$STAMP" "pull" "" "$PGHOST" <<'PY'
import json, os, shlex, sys, re
from urllib.parse import urlparse
# Re-validate the stamp we just read. Reuse the same rules as startup.
contract_path, plan_path, project, stamp, mode, port_override, pghost = sys.argv[1:8]
if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", stamp or ""):
    print(f"ERROR: LATEST is not a stamp id: {stamp!r}", file=sys.stderr)
    raise SystemExit(1)
PY
}

apply_stamp() {
  local dest="$1" db dump rc
  if ! command -v pg_restore >/dev/null 2>&1; then
    echo "ERROR: pg_restore not on PATH" >&2
    exit 1
  fi
  if ! pg_ready; then
    echo "ERROR: postgres not ready at ${PGHOST}:${PGPORT}" >&2
    exit 1
  fi
  echo "  apply roles.sql (password hashes omitted at publish)"
  psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d postgres -v ON_ERROR_STOP=0 \
    -f "$dest/roles.sql" >/dev/null
  while IFS= read -r db; do
    [ -n "$db" ] || continue
    valid_db "$db" || { echo "ERROR: refuse database name $db" >&2; exit 1; }
    dump="$dest/${db}.dump"
    [ -s "$dump" ] || { echo "ERROR: missing $dump" >&2; exit 1; }
    echo "  pg_restore → $db"
    psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d postgres -tAc \
      "SELECT 1 FROM pg_database WHERE datname='${db}'" | grep -q 1 \
      || psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d postgres -v ON_ERROR_STOP=1 \
           -c "CREATE DATABASE ${db};"
    if [ "$db" = "signals" ]; then
      psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$db" -v ON_ERROR_STOP=0 <<'SQL' >/dev/null 2>&1 || true
CREATE EXTENSION IF NOT EXISTS age;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS pg_cron;
SQL
    fi
    set +e
    gentle pg_restore -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" \
      -d "$db" --no-owner --no-acl --clean --if-exists --exit-on-error \
      "$dump" >"$dest/${db}.pg_restore.log" 2>&1
    rc=$?
    if [ "$rc" -ne 0 ]; then
      gentle pg_restore -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" \
        -d "$db" --no-owner --no-acl --clean --if-exists \
        "$dump" >>"$dest/${db}.pg_restore.log" 2>&1
      rc=$?
    fi
    set -e
    if [ "$rc" -gt 1 ]; then
      echo "ERROR: pg_restore $db failed (exit $rc) — see $dest/${db}.pg_restore.log" >&2
      exit 1
    fi
    psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$db" -c "SELECT 1" >/dev/null
    echo "  ok: $db"
  done < <(python3 - "$dest/MANIFEST.json" <<'PY'
import json, sys
doc = json.load(open(sys.argv[1], encoding="utf-8"))
for item in doc.get("databases") or []:
    name = item.get("name")
    if name:
        print(name)
PY
)
}

if [ "$MODE" = "pull" ] || [ "$MODE" = "apply" ]; then
  if [ -z "$STAMP" ]; then
    resolve_latest_stamp
  fi
  DEST="${SIGNALS_BACKUP_DIR}/devenv-postgres/${PROJECT}/${STAMP}"
  download_stamp "$STAMP" "$DEST"
  echo "postgres stamp ready: $DEST"
  if [ "$MODE" = "apply" ]; then
    apply_stamp "$DEST"
    echo "applied $PROJECT postgres stamp $STAMP"
  fi
  exit 0
fi

# ── publish ────────────────────────────────────────────────────────
if ! command -v pg_dump >/dev/null 2>&1 || ! command -v pg_dumpall >/dev/null 2>&1; then
  echo "ERROR: pg_dump/pg_dumpall not on PATH (enter the devenv shell)" >&2
  exit 1
fi
if ! pg_ready; then
  echo "ERROR: postgres not ready at ${PGHOST}:${PGPORT}" >&2
  exit 1
fi

WORK="${SIGNALS_BACKUP_DIR}/devenv-postgres/${PROJECT}/${STAMP}"
mkdir -p "$WORK"
chmod 700 "$WORK"
echo "devenv postgres → $S3URL"
echo "  local: $WORK"
echo "  ${PGHOST}:${PGPORT} as ${PGUSER}"

if [ -n "$FROM" ]; then
  if [ ! -d "$FROM" ]; then
    echo "ERROR: --from is not a directory: $FROM" >&2
    exit 1
  fi
  shopt -s nullglob
  for src in "$FROM"/*.dump; do
    base="$(basename "$src")"
    db="${base%.dump}"
    valid_db "$db" || continue
    if [ -s "$src" ]; then
      cp -a "$src" "$WORK/$base"
      echo "  reuse $base"
    fi
  done
  shopt -u nullglob
fi

mapfile -t DATABASES < <(psql -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d postgres -tAc \
  "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' ORDER BY 1")

if [ "${#DATABASES[@]}" -eq 0 ]; then
  echo "ERROR: no user databases on ${PGHOST}:${PGPORT}" >&2
  exit 1
fi

for db in "${DATABASES[@]}"; do
  [ -n "$db" ] || continue
  valid_db "$db" || { echo "ERROR: refuse database name $db" >&2; exit 1; }
  dest="$WORK/${db}.dump"
  if [ -s "$dest" ] && pg_restore -l "$dest" >/dev/null 2>&1; then
    continue
  fi
  echo "  pg_dump $db"
  rm -f "$dest"
  if ! gentle pg_dump -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" \
      -Fc --no-owner --no-acl -f "$dest" "$db"; then
    echo "ERROR: pg_dump failed for $db" >&2
    exit 1
  fi
done

for db in "${DATABASES[@]}"; do
  [ -n "$db" ] || continue
  dest="$WORK/${db}.dump"
  if [ ! -s "$dest" ] || ! pg_restore -l "$dest" >/dev/null 2>&1; then
    echo "ERROR: $dest is not a pg_dump custom archive" >&2
    exit 1
  fi
done

REQUIRED_DBS=()
if [ -n "$REQUIRED" ]; then
  IFS=',' read -r -a REQUIRED_DBS <<< "$REQUIRED"
fi
for db in "${REQUIRED_DBS[@]}"; do
  [ -n "$db" ] || continue
  if [ ! -s "$WORK/${db}.dump" ]; then
    echo "ERROR: required database $db was not dumped" >&2
    exit 1
  fi
done

echo "  pg_dumpall --roles-only --no-role-passwords"
if ! gentle pg_dumpall -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" \
    --roles-only --no-role-passwords > "$WORK/roles.sql"; then
  echo "ERROR: pg_dumpall --roles-only failed" >&2
  exit 1
fi
if [ ! -s "$WORK/roles.sql" ]; then
  echo "ERROR: roles.sql is empty" >&2
  exit 1
fi
if grep -E -q '[[:space:]]PASSWORD[[:space:]]' "$WORK/roles.sql"; then
  echo "ERROR: roles.sql still contains PASSWORD; refusing to publish" >&2
  rm -f "$WORK/roles.sql"
  exit 1
fi

GIT_SHA="$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || true)"
HOSTNAME_FQDN="$(hostname -f 2>/dev/null || hostname 2>/dev/null || echo unknown)"
CREATED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
DB_LIST="$(printf '%s\n' "${DATABASES[@]}")"

PROJECT="$PROJECT" STAMP="$STAMP" BUCKET="$BUCKET" PREFIX="$PREFIX" \
ENDPOINT="$ENDPOINT" PGHOST="$PGHOST" PGPORT="$PGPORT" PGUSER="$PGUSER" \
GIT_SHA="$GIT_SHA" HOSTNAME_FQDN="$HOSTNAME_FQDN" CREATED="$CREATED" \
DB_LIST="$DB_LIST" WORK="$WORK" \
python3 - <<'PY'
import json, os
from pathlib import Path
work = Path(os.environ["WORK"])
names = [n for n in os.environ["DB_LIST"].splitlines() if n]
databases = []
for name in names:
    path = work / f"{name}.dump"
    databases.append({"name": name, "bytes": path.stat().st_size})
doc = {
    "plane": "devenv-postgres",
    "project_id": os.environ["PROJECT"],
    "stamp": os.environ["STAMP"],
    "status": "ok",
    "bucket": os.environ["BUCKET"],
    "key_prefix": os.environ["PREFIX"],
    "endpoint": os.environ["ENDPOINT"],
    "pg": {
        "host": os.environ["PGHOST"],
        "port": int(os.environ["PGPORT"]),
        "user": os.environ["PGUSER"],
    },
    "hostname": os.environ["HOSTNAME_FQDN"],
    "git_sha": os.environ.get("GIT_SHA") or None,
    "format": "pg_dump -Fc --no-owner --no-acl",
    "roles": "pg_dumpall --roles-only --no-role-passwords",
    "created_utc": os.environ["CREATED"],
    "databases": databases,
}
(work / "MANIFEST.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
PY

(
  cd "$WORK"
  find . -type f ! -name 'SHA256SUMS' -print0 | sort -z | xargs -0 sha256sum
) > "$WORK/SHA256SUMS"

upload_one() {
  local src="$1" key="$2" remote_size
  mc_do cp "$src" "$(alias_url "$key")"
  remote_size="$(mc_do stat --json "$(alias_url "$key")" | python3 -c 'import json,sys; print(json.load(sys.stdin)["size"])')"
  local local_size
  local_size="$(stat -c '%s' "$src")"
  if [ "$remote_size" != "$local_size" ]; then
    echo "ERROR: size mismatch for $key (local $local_size, rustfs $remote_size)" >&2
    exit 1
  fi
}

shopt -s nullglob
for src in "$WORK"/*.dump "$WORK/roles.sql" "$WORK/MANIFEST.json" "$WORK/SHA256SUMS"; do
  upload_one "$src" "${PREFIX}/$(basename "$src")"
done
shopt -u nullglob

printf '%s\n' "$STAMP" > "$WORK/LATEST"
upload_one "$WORK/LATEST" "projects/${PROJECT}/postgres/LATEST"
echo "  LATEST $STAMP"

# Drop stamp prefixes older than keep_daily. Never delete the LATEST target.
# A list we cannot parse is left alone.
listing="$(mktemp)"
if mc_do ls --json "$(alias_url "projects/${PROJECT}/postgres/")" > "$listing"; then
  mapfile -t DROP < <(KEEP_DAILY="$KEEP_DAILY" python3 - "$listing" "$STAMP" <<'PY'
import json, os, re, sys
keep = int(os.environ["KEEP_DAILY"])
latest = sys.argv[2]
stamps = []
for line in open(sys.argv[1], encoding="utf-8"):
    line = line.strip()
    if not line:
        continue
    try:
        row = json.loads(line)
    except json.JSONDecodeError:
        raise SystemExit(0)
    key = str(row.get("key") or "")
    kind = str(row.get("type") or "")
    name = key.rstrip("/")
    if kind == "folder" or key.endswith("/"):
        if re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", name):
            stamps.append(name)
stamps = sorted(set(stamps))
protected = set(stamps[-keep:])
protected.add(latest)
for name in stamps:
    if name not in protected:
        print(name)
PY
)
  for old in "${DROP[@]}"; do
    [ -n "$old" ] || continue
    echo "  prune rustfs stamp $old"
    mc_do rm --recursive --force "$(alias_url "projects/${PROJECT}/postgres/${old}/")" >/dev/null
  done
else
  echo "  warn: could not list rustfs stamps; left older objects in place" >&2
fi
rm -f "$listing"

local_root="${SIGNALS_BACKUP_DIR}/devenv-postgres/${PROJECT}"
mapfile -t LOCAL_STAMPS < <(find "$local_root" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' \
  | grep -E '^[0-9]{8}T[0-9]{6}Z$' | sort || true)
local_count="${#LOCAL_STAMPS[@]}"
if [ "$local_count" -gt "$KEEP_DAILY" ]; then
  drop_n=$((local_count - KEEP_DAILY))
  for ((i = 0; i < drop_n; i++)); do
    old="${LOCAL_STAMPS[$i]}"
    if [ "$old" = "$STAMP" ]; then
      continue
    fi
    echo "  prune local stamp $old"
    rm -rf "${local_root}/${old}"
  done
fi

echo "published $S3URL"
exit 0
