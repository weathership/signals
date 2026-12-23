#!/usr/bin/env bash
# Read-only evidence for the weekly DR review.
# Writes build/dr-review/evidence.json. Does not start backup, prune, or restore.
# Secret file hashes stay in that local file. Do not copy them into notes.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/signals_data_root.sh
source "$ROOT/scripts/signals_data_root.sh"
signals_resolve_data_root

OUT_DIR="${DR_REVIEW_DIR:-$ROOT/build/dr-review}"
mkdir -p "$OUT_DIR"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

date -u +%Y-%m-%dT%H:%M:%SZ > "$WORK/collected_utc"
hostname -f > "$WORK/hostname" 2>/dev/null || hostname > "$WORK/hostname" 2>/dev/null || echo unknown > "$WORK/hostname"
git -C "$ROOT" rev-parse HEAD > "$WORK/git_sha" 2>/dev/null || echo unknown > "$WORK/git_sha"

df -B1 --output=target,size,used,avail / /raid > "$WORK/disks.txt" 2>"$WORK/disks.err" || true

{
  for unit in \
    restic-tinybox.timer restic-tinybox.service \
    restic-tinybox-prune.timer restic-tinybox-prune.service \
    restic-tinybox-pause.timer restic-tinybox-resume.timer \
    signals-devenv-postgres-rustfs.timer signals-devenv-postgres-rustfs.service \
    signals-dr-posture.timer signals-dr-posture.service
  do
    printf '%s active=%s next=%s last=%s\n' \
      "$unit" \
      "$(systemctl show -P ActiveState "$unit" 2>/dev/null || echo missing)" \
      "$(systemctl show -P NextElapseUSecRealtime "$unit" 2>/dev/null || true)" \
      "$(systemctl show -P LastTriggerUSec "$unit" 2>/dev/null || true)"
  done
} > "$WORK/units.txt"

{
  for path in \
    /etc/restic/priority.txt \
    /etc/restic/exclude-boot.txt \
    /etc/restic/exclude-raid.txt \
    /etc/restic/README \
    /etc/restic/password \
    /etc/restic/aws.env \
    /usr/local/sbin/tinybox-restic \
    /raid/signals/rustfs
  do
    if [ -e "$path" ]; then
      printf 'present %s\n' "$path"
    elif sudo -n test -e "$path" 2>/dev/null; then
      printf 'present-root %s\n' "$path"
    else
      printf 'missing %s\n' "$path"
    fi
  done
  # priority.txt is root-readable only. Record paths, not the rest of /etc/restic.
  if sudo -n test -r /etc/restic/priority.txt 2>/dev/null; then
    echo 'priority-paths:'
    sudo -n grep -vE '^[[:space:]]*(#|$)' /etc/restic/priority.txt || true
  fi
} > "$WORK/paths.txt"

# Non-secret pace knobs and the restic binary version. A newer restic is
# how a later review learns that compression exists.
{
  if sudo -n test -r /etc/restic/tinybox.env 2>/dev/null; then
    sudo -n grep -E '^RESTIC_LIMIT_(UPLOAD|DOWNLOAD)=' /etc/restic/tinybox.env || true
  else
    echo 'limits-unreadable'
  fi
} > "$WORK/limits.txt" 2>/dev/null || true
if [ -x /usr/bin/restic ]; then
  /usr/bin/restic version > "$WORK/restic-version.txt" 2>/dev/null || true
fi

# Hashes detect drift. The password and AWS env hashes are local evidence only.
{
  for path in \
    /etc/restic/priority.txt \
    /etc/restic/exclude-boot.txt \
    /etc/restic/exclude-raid.txt \
    /usr/local/sbin/tinybox-restic \
    /etc/restic/password \
    /etc/restic/aws.env
  do
    if [ -r "$path" ]; then
      sha256sum "$path"
    elif sudo -n test -r "$path" 2>/dev/null; then
      sudo -n sha256sum "$path"
    else
      printf 'unreadable  %s\n' "$path"
    fi
  done
} > "$WORK/hashes.txt" 2>"$WORK/hashes.err" || true

# Snapshot list only. Do not print repository credentials.
if [ -x /usr/local/sbin/tinybox-restic ]; then
  if timeout 45 sudo -n /usr/local/sbin/tinybox-restic snapshots --json \
      >"$WORK/restic-snapshots.json" 2>"$WORK/restic-snapshots.err"; then
    printf 'ok\n' > "$WORK/restic.status"
  else
    printf 'fail\n' > "$WORK/restic.status"
  fi
else
  printf 'missing\n' > "$WORK/restic.status"
  echo '[]' > "$WORK/restic-snapshots.json"
fi

# Postgres LATEST and peer prefixes, pinned at the contract endpoint.
MC_CFG="$(mktemp -d)"
chmod 700 "$MC_CFG"
MC=""
for candidate in "${SIGNALS_MC_BIN:-}" "$ROOT/.devenv/profile/bin/mc" "$(command -v mc 2>/dev/null || true)"; do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then
    MC="$candidate"
    break
  fi
done
if [ -n "$MC" ]; then
  ENDPOINT="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["devenv_postgres_backup"]["endpoint"])' \
    "$ROOT/config/platform/peer-contract.json" 2>/dev/null || true)"
  case "$ENDPOINT" in
    http://127.0.0.1:9010|http://localhost:9010)
      if env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN \
          -u AWS_ENDPOINT_URL -u AWS_ENDPOINT_URL_S3 -u AWS_PROFILE \
          -u AWS_DEFAULT_PROFILE -u AWS_CONFIG_FILE -u AWS_SHARED_CREDENTIALS_FILE \
          RUSTFS_CLIENT_CONFIG_DIR="$MC_CFG" \
          DEVENV_ROOT="$ROOT" \
          DEVENV_STATE="${DEVENV_STATE:-$ROOT/.devenv/state}" \
          "$MC" --config-dir "$MC_CFG" alias set rustfs "$ENDPOINT" \
            "${RUSTFS_ACCESS_KEY:-rustfsadmin}" "${RUSTFS_SECRET_KEY:-rustfsadmin}" \
            --api S3v4 --path on >/dev/null 2>&1
      then
        env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN \
          -u AWS_ENDPOINT_URL -u AWS_ENDPOINT_URL_S3 -u AWS_PROFILE \
          -u AWS_DEFAULT_PROFILE \
          RUSTFS_CLIENT_CONFIG_DIR="$MC_CFG" \
          "$MC" --config-dir "$MC_CFG" ls --json rustfs/signals-backup/projects/ \
          >"$WORK/projects.json" 2>"$WORK/projects.err" || printf 'fail\n' > "$WORK/projects.status"
        [ -f "$WORK/projects.status" ] || printf 'ok\n' > "$WORK/projects.status"
        env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY -u AWS_SESSION_TOKEN \
          -u AWS_ENDPOINT_URL -u AWS_ENDPOINT_URL_S3 -u AWS_PROFILE \
          -u AWS_DEFAULT_PROFILE \
          RUSTFS_CLIENT_CONFIG_DIR="$MC_CFG" \
          "$MC" --config-dir "$MC_CFG" cat rustfs/signals-backup/projects/signals/postgres/LATEST \
          >"$WORK/signals-latest.txt" 2>"$WORK/signals-latest.err" || true
      else
        printf 'alias-fail\n' > "$WORK/projects.status"
      fi
      ;;
    *)
      printf 'endpoint-refused\n' > "$WORK/projects.status"
      ;;
  esac
else
  printf 'no-mc\n' > "$WORK/projects.status"
fi
rm -rf "$MC_CFG"

PREV=""
if [ -f "$OUT_DIR/evidence.json" ]; then
  PREV="$OUT_DIR/evidence.json"
fi

WORK="$WORK" OUT="$OUT_DIR/evidence.json" PREV="$PREV" CONTRACT="$ROOT/config/platform/peer-contract.json" \
python3 - <<'PY'
import json
import os
from pathlib import Path

work = Path(os.environ["WORK"])
out = Path(os.environ["OUT"])
prev_path = os.environ.get("PREV") or ""

def text(name: str) -> str:
    path = work / name
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""

def status(name: str) -> str:
    raw = text(name).strip()
    return raw or "missing"

hashes = []
for line in text("hashes.txt").splitlines():
    parts = line.split()
    if len(parts) >= 2 and len(parts[0]) == 64:
        hashes.append({"path": parts[-1], "sha256": parts[0]})
    elif line.startswith("unreadable"):
        hashes.append({"path": line.split()[-1], "sha256": None})

prev_hashes = {}
if prev_path and Path(prev_path).is_file():
    try:
        old = json.loads(Path(prev_path).read_text(encoding="utf-8"))
        for item in old.get("file_hashes") or []:
            prev_hashes[item.get("path")] = item.get("sha256")
    except (OSError, json.JSONDecodeError):
        prev_hashes = {}

changed = []
for item in hashes:
    old = prev_hashes.get(item["path"], None)
    if item["path"] not in prev_hashes:
        item["changed"] = None if not prev_hashes else True
    else:
        item["changed"] = old != item["sha256"]
    if item["changed"]:
        changed.append(item["path"])

projects = []
raw_projects = text("projects.json").strip()
if raw_projects:
    for line in raw_projects.splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        key = str(row.get("key") or "").strip("/")
        if key:
            projects.append(key)

expected = []
try:
    contract = json.loads(Path(os.environ["CONTRACT"]).read_text(encoding="utf-8"))
    for peer in contract.get("peers") or []:
        if peer.get("pg_port") or peer.get("engine_pg_port"):
            expected.append(peer.get("id"))
except (OSError, json.JSONDecodeError):
    expected = []

snapshots = []
snap_raw = text("restic-snapshots.json").strip()
if snap_raw.startswith("["):
    try:
        for snap in json.loads(snap_raw):
            snapshots.append({
                "id": (snap.get("short_id") or snap.get("id") or "")[:12],
                "time": snap.get("time"),
                "tags": snap.get("tags") or [],
                "paths": snap.get("paths") or [],
                "hostname": snap.get("hostname"),
            })
    except json.JSONDecodeError:
        snapshots = []

disks = []
for line in text("disks.txt").splitlines()[1:]:
    parts = line.split()
    if len(parts) >= 4 and parts[1].isdigit():
        disks.append({
            "target": parts[0],
            "size": int(parts[1]),
            "used": int(parts[2]),
            "avail": int(parts[3]),
        })

doc = {
    "collected_utc": text("collected_utc").strip(),
    "hostname": text("hostname").strip(),
    "git_sha": text("git_sha").strip(),
    "disks": disks,
    "units": text("units.txt").splitlines(),
    "paths": text("paths.txt").splitlines(),
    "file_hashes": hashes,
    "hash_changes": changed,
    "restic_version": text("restic-version.txt").strip(),
    "limits": [line for line in text("limits.txt").splitlines() if line.startswith("RESTIC_LIMIT_")],
    "restic_status": status("restic.status"),
    "restic_error": text("restic-snapshots.err").strip()[:400],
    "snapshots": snapshots,
    "projects_status": status("projects.status"),
    "projects_present": projects,
    "projects_expected": expected,
    "projects_missing": [name for name in expected if name not in projects],
    "signals_latest": text("signals-latest.txt").strip(),
    "signals_latest_error": text("signals-latest.err").strip()[:300],
}
out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
print(f"evidence {out}")
print(f"snapshots {len(snapshots)} restic {doc['restic_status']}")
print(f"projects {','.join(projects) or '(none)'} missing {','.join(doc['projects_missing']) or '(none)'}")
print(f"signals_latest {doc['signals_latest'] or '(none)'}")
PY
