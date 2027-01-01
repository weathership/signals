"""A prime-agent trajectory is the OTLP protobuf, stored as Parquet."""

from __future__ import annotations

from datetime import datetime, timezone

from signals.ops.prime_trace import (
    decode_request,
    encode_parquet,
    encode_request,
    index_row,
    object_uri,
    read_parquet,
)


def _span(**overrides):
    span = {
        "trace_id": "ab" * 16,
        "span_id": "cd" * 8,
        "parent_id": "",
        "name": "prime-agent",
        "span_kind": "AGENT",
        "start_ns": 1_000_000_000,
        "end_ns": 2_000_000_000,
        "status_code": "OK",
        "status_message": "",
        "attributes": {
            "openinference.span.kind": "AGENT",
            "session.id": "sess-1",
            "agent.name": "prime-agent",
            "input.value": "list the buffer",
            "input.mime_type": "text/plain",
            "output.value": "three rows",
            "output.mime_type": "text/plain",
        },
    }
    span.update(overrides)
    return span


def test_protobuf_is_what_phoenix_parses() -> None:
    tool = _span(
        span_id="ef" * 8,
        parent_id="cd" * 8,
        name="list_buffer",
        span_kind="TOOL",
        attributes={
            "openinference.span.kind": "TOOL",
            "session.id": "sess-1",
            "tool.name": "list_buffer",
            "tool.parameters": '{"buffer":"prospects"}',
            "input.value": '{"buffer":"prospects"}',
            "output.value": "farm",
        },
    )
    payload = encode_request([_span(), tool])
    request = decode_request(payload)
    resource = request.resource_spans[0]
    names = {item.key: item.value.string_value for item in resource.resource.attributes}
    assert names["openinference.project.name"] == "gaius"
    spans = resource.scope_spans[0].spans
    assert [span.name for span in spans] == ["prime-agent", "list_buffer"]
    assert spans[1].parent_span_id == bytes.fromhex("cd" * 8)
    attrs = {item.key: item.value.string_value for item in spans[1].attributes}
    assert attrs["openinference.span.kind"] == "TOOL"
    assert attrs["tool.name"] == "list_buffer"
    assert attrs["session.id"] == "sess-1"


def test_parquet_keeps_the_protobuf_fields() -> None:
    tool = _span(
        span_id="ef" * 8,
        parent_id="cd" * 8,
        name="list_buffer",
        span_kind="TOOL",
        attributes={
            "openinference.span.kind": "TOOL",
            "session.id": "sess-1",
            "tool.name": "list_buffer",
            "input.value": '{"buffer":"prospects"}',
            "output.value": "farm",
        },
    )
    row = read_parquet(encode_parquet([_span(), tool]))
    resource = row["resource_spans"][0]
    project = {
        item["key"]: item["value"]["string_value"]
        for item in resource["resource"]["attributes"]
    }
    assert project["openinference.project.name"] == "gaius"
    spans = resource["scope_spans"][0]["spans"]
    assert [span["name"] for span in spans] == ["prime-agent", "list_buffer"]
    assert spans[1]["parent_span_id"] == bytes.fromhex("cd" * 8)
    attrs = {item["key"]: item["value"]["string_value"] for item in spans[1]["attributes"]}
    assert attrs["openinference.span.kind"] == "TOOL"
    assert attrs["tool.name"] == "list_buffer"
    assert spans[0]["trace_id"] == bytes.fromhex("ab" * 16)


def test_index_row_points_at_the_parquet() -> None:
    start = datetime(2027, 1, 1, 20, 0, tzinfo=timezone.utc)
    row = index_row(
        trace_id="ab" * 16,
        session_id="sess-1",
        surface="forge",
        span_count=2,
        start=start,
        end=start,
        status_code="OK",
        s3_uri=object_uri("ab" * 16),
    )
    assert row["product"] == "gaius.prime.trace"
    assert row["s3_uri"].endswith("/trace.parquet")
    assert row["surface"] == "forge"
