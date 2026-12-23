"""Closed-segment selection and log-line parsing for service_log_tier1."""

from datetime import datetime, timezone
from pathlib import Path

from signals.ops.iceberg_register import (
    SERVICE_LOG_TABLE,
    service_log_partition_columns,
    service_log_schema,
)
from signals.ops.service_log import (
    closed_logs,
    iter_records,
    parse_line,
)


def test_service_log_schema_is_hour_and_service() -> None:
    names = [field.name for field in service_log_schema().fields]
    assert names == [
        "epoch_hour",
        "service",
        "severity",
        "ts_ns",
        "site",
        "query_id",
        "message",
        "segment_id",
    ]
    assert service_log_partition_columns() == ("epoch_hour", "service")
    assert SERVICE_LOG_TABLE == "service_log_tier1"
    required = {field.name for field in service_log_schema().fields if field.required}
    assert {"epoch_hour", "service", "severity", "ts_ns", "message", "segment_id"} <= required
    assert "site" not in required and "query_id" not in required


def test_glog_line_carries_query_and_hour() -> None:
    line = (
        "I20261223 14:05:01.194113 3131322 SnapshotScan.java:147] "
        "6b43db734b76269c:28a6748600000000] Scanning table"
    )
    rec = parse_line(line)
    assert rec is not None
    assert rec.severity == "INFO"
    assert rec.site == "SnapshotScan.java:147"
    assert rec.query_id == "6b43db734b76269c:28a6748600000000"
    assert rec.message == "Scanning table"
    expected = datetime(2026, 12, 23, 14, 5, 1, tzinfo=timezone.utc)
    assert rec.epoch_hour == int(expected.timestamp()) // 3600
    assert rec.ts_ns == int(expected.timestamp()) * 1_000_000_000 + 194113000


def test_logback_warn_and_stack_stay_one_record() -> None:
    lines = [
        "2026-12-20 00:00:00,325 [pool-11-thread-1] WARN "
        "[ClientCnxn.java:1285] Closing socket",
        "java.net.ConnectException: Connection refused",
        "\tat java.base/sun.nio.ch.Net.pollConnect(Native Method)",
    ]
    records = list(iter_records(lines))
    assert len(records) == 1
    assert records[0].severity == "WARNING"
    assert records[0].site == "ClientCnxn.java:1285"
    assert "Connection refused" in records[0].message
    assert "pollConnect" in records[0].message


def test_kudu_diagnostics_short_glog_uses_filename_year() -> None:
    line = 'I1222 02:08:40.748891 symbols 1797905320748891 {"reason":"periodic"}'
    assert parse_line(line) is None
    rec = parse_line(line, year_hint=2026)
    assert rec is not None
    assert rec.severity == "INFO"
    assert rec.site == "symbols"
    assert rec.message.startswith('{"reason"')
    expected = datetime(2026, 12, 22, 2, 8, 40, tzinfo=timezone.utc)
    assert rec.epoch_hour == int(expected.timestamp()) // 3600


def test_quarkus_access_line() -> None:
    line = (
        "2026-12-23 14:30:02,056 INFO  [io.qua.htt.access-log] "
        '(executor-thread-1) 127.0.0.1 - - "POST /api/catalog HTTP/1.1" 204 -'
    )
    rec = parse_line(line)
    assert rec is not None
    assert rec.severity == "INFO"
    assert rec.site == "io.qua.htt.access-log"
    assert "POST /api/catalog" in rec.message


def test_closed_logs_skip_the_live_symlink_and_diagnostics(tmp_path: Path) -> None:
    live = tmp_path / "impalad.tinybox.log.INFO.20261213-051000.32795"
    live.write_text("live\n")
    (tmp_path / "impalad.INFO").symlink_to(live.name)
    rolled = tmp_path / "impalad.tinybox.log.INFO.20261025-153508.26195"
    rolled.write_text("old\n")
    (tmp_path / "kudu-master.diagnostics.20261211.gz").write_bytes(b"\x1f\x8b")
    (tmp_path / "application").write_text("open\n")
    (tmp_path / "application-2026-12-20").write_text("rolled\n")
    (tmp_path / "ranger-admin.log").write_text("open\n")
    dated = tmp_path / "ranger-admin.log.2026-12-01"
    dated.write_text("old\n")
    names = {path.name for path in closed_logs(tmp_path)}
    assert names == {
        rolled.name,
        "application-2026-12-20",
        dated.name,
    }
