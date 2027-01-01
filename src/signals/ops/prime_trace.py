"""Prime-agent trajectories as Phoenix OTLP, stored in Parquet.

Phoenix ingests ``ExportTraceServiceRequest`` protobuf. The warehouse
object is that same message written as Parquet: each protobuf field is a
Parquet column, and repeated fields are lists. Foundry reads Parquet.
``prime_trace_tier1`` holds the URI of that object.

One finished prime-agent prompt is one object:

``s3://signals-dataproducts/gaius/traces/gaius.prime.trace/{trace_id}/trace.parquet``
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("signals.ops.prime_trace")

GURU_NOWRITE = "#OT.00000001.NOWRITE"
GURU_NODEPS = "#OT.00000002.NODEPS"

PROJECT = "gaius"
PRODUCT = "gaius.prime.trace"
BUCKET = "signals-dataproducts"

COLUMNS: list[tuple[str, str, bool, str]] = [
    ("epoch_hour", "int", True, "UTC hour of start_time"),
    ("trace_id", "string", True, "W3C trace id, 32 hex"),
    ("session_id", "string", True, "ACP session id"),
    ("agent", "string", True, "prime-agent"),
    ("surface", "string", True, "forge, kb, or acp"),
    ("span_count", "long", True, "spans in the parquet trajectory"),
    ("start_time", "string", True, "UTC RFC3339"),
    ("end_time", "string", True, "UTC RFC3339"),
    ("status_code", "string", True, "OK or ERROR"),
    ("s3_uri", "string", True, "Parquet of the OTLP ExportTraceServiceRequest"),
    ("project", "string", True, "warehouse project; gaius"),
    ("product", "string", True, "gaius.prime.trace"),
]

_test_sink: list[dict[str, Any]] | None = None


def object_key(trace_id: str) -> str:
    return f"gaius/traces/{PRODUCT}/{trace_id}/trace.parquet"


def object_uri(trace_id: str) -> str:
    return f"s3://{BUCKET}/{object_key(trace_id)}"


def encode_request(spans: list[dict[str, Any]]) -> bytes:
    """Serialize spans as the protobuf Phoenix POST /v1/traces accepts."""
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
    from opentelemetry.proto.resource.v1.resource_pb2 import Resource
    from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span, Status

    if not spans:
        raise RuntimeError(f"{GURU_NOWRITE} prime trace has no spans")

    def kv(key: str, value: Any) -> KeyValue:
        if isinstance(value, bool):
            return KeyValue(key=key, value=AnyValue(bool_value=value))
        if isinstance(value, int) and not isinstance(value, bool):
            return KeyValue(key=key, value=AnyValue(int_value=value))
        return KeyValue(key=key, value=AnyValue(string_value="" if value is None else str(value)))

    encoded = []
    for span in spans:
        trace_id = str(span["trace_id"])
        span_id = str(span["span_id"])
        parent = str(span.get("parent_id") or "")
        if len(trace_id) != 32 or len(span_id) != 16:
            raise RuntimeError(f"{GURU_NOWRITE} span ids are not W3C hex")
        status = str(span.get("status_code") or "OK")
        attrs = dict(span.get("attributes") or {})
        attrs.setdefault("openinference.span.kind", span["span_kind"])
        encoded.append(
            Span(
                trace_id=bytes.fromhex(trace_id),
                span_id=bytes.fromhex(span_id),
                parent_span_id=bytes.fromhex(parent) if parent else b"",
                name=str(span["name"]),
                kind=Span.SPAN_KIND_INTERNAL,
                start_time_unix_nano=int(span["start_ns"]),
                end_time_unix_nano=int(span["end_ns"]),
                attributes=[kv(key, attrs[key]) for key in sorted(attrs)],
                status=Status(
                    code=Status.STATUS_CODE_ERROR if status == "ERROR" else Status.STATUS_CODE_OK,
                    message=str(span.get("status_message") or ""),
                ),
            )
        )
    request = ExportTraceServiceRequest(
        resource_spans=[
            ResourceSpans(
                resource=Resource(
                    attributes=[
                        kv("service.name", "gaius-prime-agent"),
                        kv("openinference.project.name", PROJECT),
                    ]
                ),
                scope_spans=[
                    ScopeSpans(
                        scope={"name": "gaius.prime.trace", "version": "1"},
                        spans=encoded,
                    )
                ],
            )
        ]
    )
    return request.SerializeToString()


def _any_value():
    import pyarrow as pa

    return pa.struct(
        [
            ("string_value", pa.string()),
            ("bool_value", pa.bool_()),
            ("int_value", pa.int64()),
            ("double_value", pa.float64()),
            ("bytes_value", pa.binary()),
        ]
    )


def _key_value():
    import pyarrow as pa

    return pa.struct([("key", pa.string()), ("value", _any_value())])


def parquet_schema():
    """Parquet schema whose columns are the ExportTraceServiceRequest fields."""
    import pyarrow as pa

    span = pa.struct(
        [
            ("trace_id", pa.binary()),
            ("span_id", pa.binary()),
            ("parent_span_id", pa.binary()),
            ("name", pa.string()),
            ("kind", pa.int32()),
            ("start_time_unix_nano", pa.int64()),
            ("end_time_unix_nano", pa.int64()),
            ("attributes", pa.list_(_key_value())),
            (
                "status",
                pa.struct([("message", pa.string()), ("code", pa.int32())]),
            ),
        ]
    )
    scope_spans = pa.struct(
        [
            (
                "scope",
                pa.struct([("name", pa.string()), ("version", pa.string())]),
            ),
            ("spans", pa.list_(span)),
        ]
    )
    resource_spans = pa.struct(
        [
            ("resource", pa.struct([("attributes", pa.list_(_key_value()))])),
            ("scope_spans", pa.list_(scope_spans)),
        ]
    )
    return pa.schema([("resource_spans", pa.list_(resource_spans))])


def _attribute_row(item) -> dict:
    value = item.value
    kind = value.WhichOneof("value")
    stored = {
        "string_value": None,
        "bool_value": None,
        "int_value": None,
        "double_value": None,
        "bytes_value": None,
    }
    if kind in stored:
        stored[kind] = getattr(value, kind)
    elif kind:
        stored["string_value"] = str(getattr(value, kind))
    return {"key": item.key, "value": stored}


def encode_parquet(spans: list[dict]) -> bytes:
    """Write the OTLP request as Parquet. Field names are the protobuf names."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    request = decode_request(encode_request(spans))
    resource_spans = []
    for resource in request.resource_spans:
        scopes = []
        for scope in resource.scope_spans:
            scopes.append(
                {
                    "scope": {
                        "name": scope.scope.name,
                        "version": scope.scope.version,
                    },
                    "spans": [
                        {
                            "trace_id": span.trace_id,
                            "span_id": span.span_id,
                            "parent_span_id": span.parent_span_id,
                            "name": span.name,
                            "kind": int(span.kind),
                            "start_time_unix_nano": int(span.start_time_unix_nano),
                            "end_time_unix_nano": int(span.end_time_unix_nano),
                            "attributes": [_attribute_row(item) for item in span.attributes],
                            "status": {
                                "message": span.status.message,
                                "code": int(span.status.code),
                            },
                        }
                        for span in scope.spans
                    ],
                }
            )
        resource_spans.append(
            {
                "resource": {
                    "attributes": [_attribute_row(item) for item in resource.resource.attributes]
                },
                "scope_spans": scopes,
            }
        )
    table = pa.Table.from_pylist([{"resource_spans": resource_spans}], schema=parquet_schema())
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink, compression="zstd")
    return sink.getvalue().to_pybytes()


def read_parquet(payload: bytes):
    """The one ExportTraceServiceRequest row stored in the Parquet object."""
    import pyarrow.parquet as pq

    table = pq.read_table(pa_buffer(payload))
    rows = table.to_pylist()
    if len(rows) != 1:
        raise RuntimeError(f"{GURU_NOWRITE} parquet trajectory is not one request")
    return rows[0]


def pa_buffer(payload: bytes):
    import pyarrow as pa

    return pa.BufferReader(payload)


def decode_request(payload: bytes):
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    request = ExportTraceServiceRequest()
    request.ParseFromString(payload)
    return request


def index_row(
    *,
    trace_id: str,
    session_id: str,
    surface: str,
    span_count: int,
    start: datetime,
    end: datetime,
    status_code: str,
    s3_uri: str,
) -> dict[str, Any]:
    start_utc = start.astimezone(timezone.utc)
    end_utc = end.astimezone(timezone.utc)
    return {
        "epoch_hour": int(start_utc.timestamp() // 3600),
        "trace_id": trace_id,
        "session_id": session_id,
        "agent": "prime-agent",
        "surface": surface,
        "span_count": int(span_count),
        "start_time": start_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "end_time": end_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "status_code": status_code,
        "s3_uri": s3_uri,
        "project": PROJECT,
        "product": PRODUCT,
    }


def _arrow_table(rows: list[dict[str, Any]]):
    import pyarrow as pa

    def field(name: str, typ, required: bool):
        return pa.field(name, typ, nullable=not required)

    schema = pa.schema(
        [
            field("epoch_hour", pa.int32(), True),
            field("trace_id", pa.string(), True),
            field("session_id", pa.string(), True),
            field("agent", pa.string(), True),
            field("surface", pa.string(), True),
            field("span_count", pa.int64(), True),
            field("start_time", pa.string(), True),
            field("end_time", pa.string(), True),
            field("status_code", pa.string(), True),
            field("s3_uri", pa.string(), True),
            field("project", pa.string(), True),
            field("product", pa.string(), True),
        ]
    )
    return pa.Table.from_pylist(rows, schema=schema)


def _put_object(key: str, payload: bytes) -> str:
    import boto3

    bucket = os.environ.get("S3_BUCKET", BUCKET)
    client = boto3.client(
        "s3",
        endpoint_url=os.environ.get("AWS_ENDPOINT_URL_S3", "http://127.0.0.1:9010"),
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "rustfsadmin"),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", "rustfsadmin"),
        region_name="us-east-1",
    )
    client.put_object(
        Bucket=bucket,
        Key=key,
        Body=payload,
        ContentType="application/vnd.apache.parquet",
    )
    return f"s3://{bucket}/{key}"


def _append_index(row: dict[str, Any]) -> None:
    from signals.ops.iceberg_register import (
        NAMESPACE,
        PRIME_TRACE_TABLE,
        load_polaris_catalog,
        register_prime_trace_table,
    )

    register_prime_trace_table()
    table = load_polaris_catalog().load_table(f"{NAMESPACE}.{PRIME_TRACE_TABLE}")
    table.append(_arrow_table([row]))


def _trace_python() -> str:
    explicit = (os.environ.get("SIGNALS_TRACE_PYTHON") or "").strip()
    if explicit:
        return explicit
    candidate = Path.home() / "local/src/zndx/gaius/.devenv/state/venv/bin/python"
    if candidate.is_file():
        return str(candidate)
    return ""


def land(spans: list[dict[str, Any]], row: dict[str, Any]) -> str:
    """Write the Parquet trajectory and the index row. Raises when either write fails."""
    payload = encode_parquet(spans)
    if os.environ.get("PYTEST_CURRENT_TEST"):
        if _test_sink is not None:
            _test_sink.append({"row": row, "payload": payload})
        return str(row["s3_uri"])
    try:
        import boto3  # noqa: F401
        import pyarrow  # noqa: F401
    except ModuleNotFoundError:
        return _land_via_subprocess(spans, row)
    uri = _put_object(object_key(str(row["trace_id"])), payload)
    if uri != row["s3_uri"]:
        row = dict(row)
        row["s3_uri"] = uri
    _append_index(row)
    log.info("prime trace landed %s spans=%s", uri, row["span_count"])
    return uri


def _land_via_subprocess(spans: list[dict[str, Any]], row: dict[str, Any]) -> str:
    python = _trace_python()
    if not python:
        raise RuntimeError(
            f"{GURU_NODEPS} boto3 is not installed and SIGNALS_TRACE_PYTHON is unset"
        )
    src = str(Path(__file__).resolve().parents[2])
    env = os.environ.copy()
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["SIGNALS_PRIME_TRACE_INPROCESS"] = "1"
    proc = subprocess.run(
        [python, "-m", "signals.ops.prime_trace"],
        input=json.dumps({"spans": spans, "row": row}),
        text=True,
        capture_output=True,
        timeout=60,
        check=False,
        env=env,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "")[-400:]
        raise RuntimeError(f"{GURU_NOWRITE} writer exit {proc.returncode}: {detail}")
    return (proc.stdout or "").strip() or str(row["s3_uri"])


def main() -> None:
    body = json.load(sys.stdin)
    spans = body["spans"]
    row = body["row"]
    payload = encode_parquet(spans)
    uri = _put_object(object_key(str(row["trace_id"])), payload)
    row = dict(row)
    row["s3_uri"] = uri
    _append_index(row)
    print(uri)


if __name__ == "__main__":
    main()
