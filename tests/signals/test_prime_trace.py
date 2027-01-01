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
    assert spans[0]["kind"] == "SPAN_KIND_INTERNAL"
    assert "events" in spans[0]
    assert "links" in spans[0]
    assert "trace_state" in spans[0]


def test_parquet_schema_comes_from_the_descriptor() -> None:
    import pyarrow.parquet as pq
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    from signals.ops.prime_trace import pa_buffer
    from signals.ops.proto_parquet import schema_for

    payload = encode_parquet([_span()])
    written = pq.read_schema(pa_buffer(payload))
    derived = schema_for(ExportTraceServiceRequest.DESCRIPTOR)
    assert written.field("resource_spans").metadata[b"PARQUET:field_id"] == b"1"
    span = (
        derived.field("resource_spans").type.value_type
        .field("scope_spans").type.value_type
        .field("spans").type.value_type
    )
    names = [span.field(i).name for i in range(span.num_fields)]
    assert names == [field.name for field in ExportTraceServiceRequest.DESCRIPTOR.fields_by_name["resource_spans"].message_type.fields_by_name["scope_spans"].message_type.fields_by_name["spans"].message_type.fields]
    metadata = pq.read_metadata(pa_buffer(payload)).metadata
    assert metadata[b"parquet.proto.class"] == b"opentelemetry.proto.collector.trace.v1.ExportTraceServiceRequest"
    assert metadata[b"parquet.proto.writeSpecsCompliant"] == b"true"


def test_nested_anyvalue_stays_a_group() -> None:
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    from signals.ops.prime_trace import decode_request, encode_request, pa_buffer, read_parquet
    from signals.ops.proto_parquet import write_messages

    request = decode_request(encode_request([_span()]))
    span = request.resource_spans[0].scope_spans[0].spans[0]
    nested = span.attributes.add()
    nested.key = "tool.parameters"
    nested.value.kvlist_value.values.add(key="buffer", value=AnyValueString("prospects"))
    payload = write_messages([request])
    row = read_parquet(payload)
    value = row["resource_spans"][0]["scope_spans"][0]["spans"][0]["attributes"][-1]["value"]
    assert isinstance(value["kvlist_value"], dict)
    inner = value["kvlist_value"]["values"][0]
    assert inner["key"] == "buffer"
    assert inner["value"]["string_value"] == "prospects"
    metadata = __import__("pyarrow.parquet").parquet.read_metadata(pa_buffer(payload)).metadata
    assert metadata[b"otel.attribute_value_depth"] == b"2"
    assert metadata[b"otel.attribute_value_depth_limit"] == b"64"


def AnyValueString(text: str):
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue

    return AnyValue(string_value=text)


def test_anyvalue_past_the_otel_limit_is_refused() -> None:
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
        ExportTraceServiceRequest,
    )

    from signals.ops.prime_trace import decode_request, encode_request
    from signals.ops.proto_parquet import write_messages

    request = decode_request(encode_request([_span()]))
    span = request.resource_spans[0].scope_spans[0].spans[0]
    value = span.attributes.add(key="deep").value
    cursor = value
    for _ in range(65):
        cursor = cursor.array_value.values.add()
    cursor.string_value = "too deep"
    try:
        write_messages([request])
    except RuntimeError as exc:
        assert "64" in str(exc)
    else:
        raise AssertionError("depth past the OTLP limit was written")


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
