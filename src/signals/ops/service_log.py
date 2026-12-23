"""Settle closed service-log segments into service_log_tier1.

A segment is a log file the writer has finished: a glog file that is not the
current symlink target, or a logback file whose name carries a past date.
The open file stays on the host so ``tail`` still works. Each closed file is
split by UTC hour, written as one zstd Parquet object per hour, uploaded to
RustFS, and registered on the Polaris table. The local file is removed only
after Impala counts every hour of that file.

Devenv stdout (``/run/user/*/devenv-*/processes/logs/*.stdout.log``) is the
live fd of a running process. It is not a segment. Atlas and Ranger already
write their real logs to files; their stdout is the startup banner. Polaris
has no log file — its access log is that stdout, and it keeps growing until
the process is restarted.

Guru: #SL.00000031.LOGSHIP
"""

from __future__ import annotations

import gzip
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

GURU = "#SL.00000031.LOGSHIP"
MAX_MESSAGE = 65_536
BATCH_ROWS = 8192

_SEVERITY = {"I": "INFO", "W": "WARNING", "E": "ERROR", "F": "FATAL"}
_LOGBACK_SEVERITY = {
    "TRACE": "TRACE",
    "DEBUG": "DEBUG",
    "INFO": "INFO",
    "WARN": "WARNING",
    "WARNING": "WARNING",
    "ERROR": "ERROR",
    "FATAL": "FATAL",
}

# I20261223 14:05:01.194113 3131322 SnapshotScan.java:147] message
_GLOG_FULL = re.compile(
    r"^([IWEF])(\d{8})\s+(\d{2}:\d{2}:\d{2})\.(\d+)\s+\d+\s+(\S+)\]\s?(.*)$"
)
# I1222 02:08:40.748891 symbols 1797905320748891 {...}
_GLOG_SHORT = re.compile(
    r"^([IWEF])(\d{4})\s+(\d{2}:\d{2}:\d{2})\.(\d+)\s+(\S+)\s+\d+\s?(.*)$"
)
# 2026-12-20 00:00:00,325 [pool-11-thread-1] INFO [File.java:416] message
_LOGBACK = re.compile(
    r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}),(\d+)\s+\[[^\]]*\]\s+([A-Z]+)\s+\[([^\]]*)\]\s?(.*)$"
)
# 2026-12-23 14:30:02,056 INFO  [io.qua.htt.access-log] message
_QUARKUS = re.compile(
    r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}),(\d+)\s+([A-Z]+)\s+\[([^\]]*)\]\s?(.*)$"
)
_QUERY_ID = re.compile(r"^([0-9a-f]{16}:[0-9a-f]{16})\]\s?(.*)$", re.IGNORECASE)
_ATLAS_ROLLED = re.compile(
    r"^(?:application-\d{4}-\d{2}-\d{2}"
    r"|(?:audit|metrics|tasks|failed|large_messages)-\d{4}-\d{2}-\d{2}\.log)$"
)
_RANGER_ROLLED = re.compile(r"\.log\.\d{4}-\d{2}-\d{2}")
_GLOG_ROLLED = (".log.INFO.", ".log.WARNING.", ".log.ERROR.", ".log.FATAL.")

_LIVE_NAMES = frozenset(
    {
        "application",
        "audit.log",
        "metrics.log",
        "tasks.log",
        "failed.log",
        "large_messages.log",
    }
)


@dataclass(frozen=True)
class LogRecord:
    epoch_hour: int
    severity: str
    ts_ns: int
    site: str | None
    query_id: str | None
    message: str


@dataclass(frozen=True)
class LogSlice:
    segment_id: str
    epoch_hour: int
    path: Path
    rows: int
    parquet_bytes: int


def default_sources(repo: Path, data_root: Path) -> list[tuple[str, Path]]:
    """File logs the devenv processes actually rotate. Not live stdout."""
    return [
        ("impalad", repo / ".devenv/impala/impalad/logs"),
        ("catalogd", repo / ".devenv/impala/catalogd/logs"),
        ("statestore", repo / ".devenv/impala/statestore/logs"),
        ("kudu-master", data_root / "kudu/master/logs"),
        ("kudu-tserver", data_root / "kudu/tserver/logs"),
        ("atlas", repo / ".devenv/atlas/logs"),
        ("ranger-admin", repo / ".devenv/ranger/logs"),
    ]


def live_targets(directory: Path) -> set[Path]:
    """Paths a running writer still has open, or will append to on restart."""
    live: set[Path] = set()
    if not directory.is_dir():
        return live
    for path in directory.iterdir():
        if path.is_symlink():
            try:
                live.add(path.resolve())
            except OSError:
                continue
        elif path.name in _LIVE_NAMES and path.is_file():
            live.add(path.resolve())
    return live


def is_closed_log(path: Path, live: set[Path]) -> bool:
    """True for a finished segment. Symlinks, diagnostics, and the open file are not."""
    if not path.is_file() or path.is_symlink():
        return False
    try:
        if path.resolve() in live:
            return False
    except OSError:
        return False
    name = path.name
    if "diagnostics" in name or name.endswith(".gz") or name == "profiles":
        return False
    if any(part in name for part in _GLOG_ROLLED):
        return True
    if _ATLAS_ROLLED.fullmatch(name):
        return True
    if _RANGER_ROLLED.search(name):
        return True
    return False


def closed_logs(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    live = live_targets(directory)
    found = [p for p in directory.iterdir() if is_closed_log(p, live)]
    found.sort(key=lambda p: p.name)
    return found


def year_hint_from_name(name: str) -> int | None:
    match = re.search(r"(20\d{2})\d{4}-\d{6}", name)
    if match:
        return int(match.group(1))
    match = re.search(r"(20\d{2})-\d{2}-\d{2}", name)
    if match:
        return int(match.group(1))
    return None


def _ts_ns(year: int, month: int, day: int, hms: str, frac: str) -> tuple[int, int]:
    hour_s, minute_s, second_s = hms.split(":")
    nanos = int((frac + "000000000")[:9])
    dt = datetime(
        year, month, day, int(hour_s), int(minute_s), int(second_s), tzinfo=timezone.utc
    )
    ts_ns = int(dt.timestamp()) * 1_000_000_000 + nanos
    epoch_hour = int(dt.timestamp()) // 3600
    return epoch_hour, ts_ns


def _with_query(message: str) -> tuple[str | None, str]:
    match = _QUERY_ID.match(message)
    if not match:
        return None, message
    return match.group(1).lower(), match.group(2)


def parse_line(line: str, *, year_hint: int | None = None) -> LogRecord | None:
    """Parse one physical line. Continuation and banner lines return None."""
    match = _GLOG_FULL.match(line)
    if match:
        level, ymd, hms, frac, site, message = match.groups()
        year, month, day = int(ymd[0:4]), int(ymd[4:6]), int(ymd[6:8])
        epoch_hour, ts_ns = _ts_ns(year, month, day, hms, frac)
        query_id, message = _with_query(message)
        return LogRecord(epoch_hour, _SEVERITY[level], ts_ns, site, query_id, message)

    match = _GLOG_SHORT.match(line)
    if match and year_hint is not None:
        level, md, hms, frac, site, message = match.groups()
        month, day = int(md[0:2]), int(md[2:4])
        epoch_hour, ts_ns = _ts_ns(year_hint, month, day, hms, frac)
        query_id, message = _with_query(message)
        return LogRecord(epoch_hour, _SEVERITY[level], ts_ns, site, query_id, message)

    match = _LOGBACK.match(line) or _QUARKUS.match(line)
    if match:
        ymd, hms, frac, level, site, message = match.groups()
        severity = _LOGBACK_SEVERITY.get(level)
        if severity is None:
            return None
        year, month, day = (int(part) for part in ymd.split("-"))
        epoch_hour, ts_ns = _ts_ns(year, month, day, hms, frac)
        query_id, message = _with_query(message)
        site = site or None
        return LogRecord(epoch_hour, severity, ts_ns, site, query_id, message)
    return None


def iter_records(lines, *, year_hint: int | None = None, max_message: int = MAX_MESSAGE):
    """Yield records. A non-matching line extends the previous message."""
    current: LogRecord | None = None
    for line in lines:
        parsed = parse_line(line, year_hint=year_hint)
        if parsed is None:
            if current is None or not line:
                continue
            extra = "\n" + line
            if len(current.message) + len(extra) <= max_message:
                current = LogRecord(
                    current.epoch_hour,
                    current.severity,
                    current.ts_ns,
                    current.site,
                    current.query_id,
                    current.message + extra,
                )
                continue
            yield current
            current = LogRecord(
                current.epoch_hour,
                current.severity,
                current.ts_ns,
                current.site,
                current.query_id,
                line[:max_message],
            )
            continue
        if current is not None:
            yield current
        current = parsed
    if current is not None:
        yield current


def iter_file_lines(path: Path):
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            yield line.rstrip("\n")


def _arrow_schema():
    import pyarrow as pa

    return pa.schema(
        [
            pa.field("epoch_hour", pa.int32(), nullable=False),
            pa.field("service", pa.string(), nullable=False),
            pa.field("severity", pa.string(), nullable=False),
            pa.field("ts_ns", pa.int64(), nullable=False),
            pa.field("site", pa.string(), nullable=True),
            pa.field("query_id", pa.string(), nullable=True),
            pa.field("message", pa.string(), nullable=False),
            pa.field("segment_id", pa.string(), nullable=False),
        ]
    )


def write_hour_parquets(
    path: Path,
    *,
    service: str,
    scratch_dir: Path,
) -> list[LogSlice]:
    """Stream one closed file into one zstd Parquet per UTC hour. Scratch is on RAID."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    schema = _arrow_schema()
    year_hint = year_hint_from_name(path.name)
    writers: dict[int, tuple[object, list[dict], int]] = {}
    scratch_dir.mkdir(parents=True, exist_ok=True)
    finished = False

    def flush(hour: int) -> None:
        writer, batch, _rows = writers[hour]
        if not batch:
            return
        writer.write_table(pa.Table.from_pylist(batch, schema=schema))
        batch.clear()

    try:
        for rec in iter_records(iter_file_lines(path), year_hint=year_hint):
            hour = rec.epoch_hour
            if hour not in writers:
                out = scratch_dir / f"{service}-{path.name}-{hour}.parquet"
                writers[hour] = (
                    pq.ParquetWriter(out, schema, compression="zstd", compression_level=3),
                    [],
                    0,
                )
            writer, batch, rows = writers[hour]
            batch.append(
                {
                    "epoch_hour": hour,
                    "service": service,
                    "severity": rec.severity,
                    "ts_ns": rec.ts_ns,
                    "site": rec.site,
                    "query_id": rec.query_id,
                    "message": rec.message,
                    "segment_id": f"{service}/{path.name}#{hour}",
                }
            )
            rows += 1
            writers[hour] = (writer, batch, rows)
            if len(batch) >= BATCH_ROWS:
                flush(hour)
        finished = True
    finally:
        for hour, (writer, _batch, _rows) in list(writers.items()):
            flush(hour)
            writer.close()
        if not finished:
            for hour in writers:
                (scratch_dir / f"{service}-{path.name}-{hour}.parquet").unlink(missing_ok=True)

    slices: list[LogSlice] = []
    for hour, (_writer, _batch, rows) in sorted(writers.items()):
        if rows <= 0:
            continue
        out = scratch_dir / f"{service}-{path.name}-{hour}.parquet"
        slices.append(
            LogSlice(
                segment_id=f"{service}/{path.name}#{hour}",
                epoch_hour=hour,
                path=out,
                rows=rows,
                parquet_bytes=out.stat().st_size,
            )
        )
    return slices


def sql_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def psql(sql: str, *, tuples: bool = True) -> str:
    env = os.environ.copy()
    env.setdefault("PGPASSWORD", "signals")
    cmd = [
        "psql",
        "-h",
        os.environ.get("SIGNALS_PGHOST", "127.0.0.1"),
        "-p",
        os.environ.get("SIGNALS_PGPORT", "5455"),
        "-U",
        os.environ.get("SIGNALS_PGUSER", "signals"),
        "-d",
        os.environ.get("SIGNALS_PGDATABASE", "signals"),
        "-X",
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        sql,
    ]
    if tuples:
        cmd[1:1] = ["-At", "-F", "\t"]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180)
    if proc.returncode != 0:
        raise SystemExit(f"{GURU} psql: {proc.stderr.strip()}\n  sql: {sql[:240]}")
    return proc.stdout


def ensure_state() -> None:
    psql(
        """
        CREATE TABLE IF NOT EXISTS service_log_settle_state (
          segment_id    text PRIMARY KEY,
          service       text NOT NULL,
          source_name   text NOT NULL,
          epoch_hour    integer NOT NULL,
          rows          bigint NOT NULL,
          parquet_bytes bigint NOT NULL,
          source_bytes  bigint NOT NULL,
          s3_uri        text NOT NULL,
          registered    timestamptz,
          verified      timestamptz,
          source_removed timestamptz
        )
        """,
        tuples=False,
    )


def source_already_settled(service: str, source_name: str, source_bytes: int) -> bool:
    out = psql(
        "SELECT count(*), count(verified) "
        "FROM service_log_settle_state "
        f"WHERE service = {sql_quote(service)} "
        f"AND source_name = {sql_quote(source_name)} "
        f"AND source_bytes = {int(source_bytes)}"
    ).strip()
    if not out:
        return False
    total_s, verified_s = out.split("\t")
    total, verified = int(total_s), int(verified_s)
    return total > 0 and total == verified


def slice_verified(segment_id: str) -> bool:
    out = psql(
        "SELECT verified FROM service_log_settle_state "
        f"WHERE segment_id = {sql_quote(segment_id)}"
    ).strip()
    return bool(out)


def remember_slice(
    sl: LogSlice,
    *,
    service: str,
    source_name: str,
    source_bytes: int,
    s3_uri: str,
) -> None:
    psql(
        "INSERT INTO service_log_settle_state "
        "(segment_id, service, source_name, epoch_hour, rows, parquet_bytes, "
        "source_bytes, s3_uri) VALUES ("
        f"{sql_quote(sl.segment_id)}, {sql_quote(service)}, {sql_quote(source_name)}, "
        f"{int(sl.epoch_hour)}, {int(sl.rows)}, {int(sl.parquet_bytes)}, "
        f"{int(source_bytes)}, {sql_quote(s3_uri)}) "
        "ON CONFLICT (segment_id) DO UPDATE SET "
        "rows = EXCLUDED.rows, parquet_bytes = EXCLUDED.parquet_bytes, "
        "source_bytes = EXCLUDED.source_bytes, s3_uri = EXCLUDED.s3_uri",
        tuples=False,
    )


def mark(segment_id: str, column: str) -> None:
    if column not in {"registered", "verified", "source_removed"}:
        raise ValueError(column)
    psql(
        f"UPDATE service_log_settle_state SET {column} = now() "
        f"WHERE segment_id = {sql_quote(segment_id)}",
        tuples=False,
    )


def upload_parquet(path: Path, key: str) -> str:
    import boto3

    bucket = os.environ.get("S3_BUCKET", "signals-dataproducts")
    client = boto3.client(
        "s3",
        endpoint_url=os.environ.get("AWS_ENDPOINT_URL_S3", "http://127.0.0.1:9010"),
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "rustfsadmin"),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", "rustfsadmin"),
        region_name="us-east-1",
    )
    client.upload_file(str(path), bucket, key)
    return f"s3://{bucket}/{key}"


def register_parquet(s3_uri: str) -> None:
    """Append one object. A second call with the same path is a no-op."""
    from signals.ops.iceberg_register import (
        SERVICE_LOG_TABLE,
        NAMESPACE,
        load_polaris_catalog,
        register_service_log_table,
    )

    register_service_log_table()
    table = load_polaris_catalog().load_table(f"{NAMESPACE}.{SERVICE_LOG_TABLE}")
    try:
        table.add_files([s3_uri])
    except ValueError as exc:
        if "already referenced" not in str(exc):
            raise


def _signals_python() -> list[str]:
    root = Path(__file__).resolve().parents[3]
    py = root / ".devenv" / "state" / "venv" / "bin" / "python"
    if py.is_file():
        return [str(py)]
    return ["uv", "run", "--no-sync", "--frozen", "--quiet", "python"]


def impala_count(segment_id: str) -> int:
    from signals.ops.iceberg_register import NAMESPACE, SERVICE_LOG_TABLE

    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "JAVA_HOME",
            "DEVENV_RUNTIME",
            "VIRTUAL_ENV",
            "UV_PROJECT_ENVIRONMENT",
        )
    }
    sql = (
        f"SELECT count(*) FROM {NAMESPACE}.{SERVICE_LOG_TABLE} "
        f"WHERE segment_id = {sql_quote(segment_id)}"
    )
    root = Path(__file__).resolve().parents[3]
    proc = subprocess.run(
        [*_signals_python(), str(root / "scripts/impala_query.py"), "-q", sql],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=600,
        env=env,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip()[-400:]
        if "No module named 'impala'" in proc.stderr or "No module named 'impala'" in proc.stdout:
            detail += (
                " — impyla lives in the signals dev group, not the --no-dev engine venv. "
                "Install it into .devenv/state/venv (impyla, thrift-sasl, kerberos) "
                "without a full dev sync."
            )
        raise SystemExit(f"{GURU} impala verify: {detail}")
    last = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if not last:
        raise SystemExit(f"{GURU} impala verify: empty result for {segment_id}")
    return int(last[-1].strip().split()[-1])


def settle_file(
    path: Path,
    *,
    service: str,
    scratch_dir: Path,
    keep_local: bool,
) -> int:
    """Settle one closed file. Returns the number of hour-slices verified."""
    ensure_state()
    source_bytes = path.stat().st_size
    if source_already_settled(service, path.name, source_bytes):
        print(f"{service} {path.name}: already verified ({source_bytes} bytes)")
        _remove_source(path, service=service, keep_local=keep_local)
        return 0
    slices = write_hour_parquets(path, service=service, scratch_dir=scratch_dir)
    if not slices:
        print(f"{service} {path.name}: no log lines")
        return 0
    from signals.ops.iceberg_register import register_service_log_table

    register_service_log_table()
    table_prefix = _table_prefix()
    verified = 0
    try:
        for sl in slices:
            if slice_verified(sl.segment_id):
                print(f"  {sl.segment_id}: already verified")
                sl.path.unlink(missing_ok=True)
                verified += 1
                continue
            key = (
                f"{table_prefix}/data/epoch_hour={sl.epoch_hour}"
                f"/service={service}/{_safe_name(path.name)}.parquet"
            )
            s3_uri = upload_parquet(sl.path, key)
            remember_slice(
                sl,
                service=service,
                source_name=path.name,
                source_bytes=source_bytes,
                s3_uri=s3_uri,
            )
            register_parquet(s3_uri)
            mark(sl.segment_id, "registered")
            sl.path.unlink(missing_ok=True)
            counted = impala_count(sl.segment_id)
            if counted != sl.rows:
                raise SystemExit(
                    f"{GURU} verify: {sl.segment_id} impala={counted} wrote={sl.rows}. "
                    "Local segment kept."
                )
            mark(sl.segment_id, "verified")
            print(
                f"  verified {sl.segment_id}: {sl.rows} rows, "
                f"{sl.parquet_bytes} bytes parquet"
            )
            verified += 1
    finally:
        for sl in slices:
            sl.path.unlink(missing_ok=True)
    if verified == len(slices):
        _remove_source(path, service=service, keep_local=keep_local)
    return verified


def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._=-]+", "_", name)


def _table_prefix() -> str:
    from signals.ops.iceberg_register import (
        NAMESPACE,
        SERVICE_LOG_TABLE,
        load_polaris_catalog,
    )

    table = load_polaris_catalog().load_table(f"{NAMESPACE}.{SERVICE_LOG_TABLE}")
    location = str(table.location()).rstrip("/")
    for scheme in ("s3a://", "s3://"):
        if location.startswith(scheme):
            rest = location[len(scheme):]
            _bucket, _, key = rest.partition("/")
            return key
    raise SystemExit(f"{GURU} table location is not s3: {location}")


def _remove_source(path: Path, *, service: str, keep_local: bool) -> None:
    if keep_local:
        print(f"{service} {path.name}: kept local")
        return
    if path.is_symlink() or not path.is_file():
        return
    if path.resolve() in live_targets(path.parent):
        print(f"{service} {path.name}: still the live file — not removed")
        return
    path.unlink()
    psql(
        "UPDATE service_log_settle_state SET source_removed = now() "
        f"WHERE service = {sql_quote(service)} "
        f"AND source_name = {sql_quote(path.name)} "
        "AND verified IS NOT NULL AND source_removed IS NULL",
        tuples=False,
    )
    print(f"{service} {path.name}: removed local segment")
