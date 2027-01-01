"""Write protobuf messages as Parquet, the way parquet-protobuf does.

``ProtoSchemaConverter`` derives the Parquet schema from the message
descriptor. ``ProtoWriteSupport`` writes the message. This module does
that conversion with PyArrow.

Collections use the Parquet LIST and MAP wrappers
(``parquet.proto.writeSpecsCompliant``). A message nested deeper than
``max_recursion`` (default 5), and a message type with no fields, is
stored as the serialized protobuf bytes.
"""

from __future__ import annotations

from typing import Any

MAX_RECURSION = 5
SPECS_COMPLIANT = True
# OpenTelemetry AttributeValueDepthLimit. Phoenix decodes nested AnyValue
# arrays and maps; the default SDK limit is 64.
ANYVALUE_DEPTH_LIMIT = 64
ANYVALUE = "opentelemetry.proto.common.v1.AnyValue"

# google.protobuf.descriptor.FieldDescriptor type numbers.
_TYPE_DOUBLE = 1
_TYPE_FLOAT = 2
_TYPE_INT64 = 3
_TYPE_UINT64 = 4
_TYPE_INT32 = 5
_TYPE_FIXED64 = 6
_TYPE_FIXED32 = 7
_TYPE_BOOL = 8
_TYPE_STRING = 9
_TYPE_MESSAGE = 11
_TYPE_BYTES = 12
_TYPE_UINT32 = 13
_TYPE_ENUM = 14
_TYPE_SFIXED32 = 15
_TYPE_SFIXED64 = 16
_TYPE_SINT32 = 17
_TYPE_SINT64 = 18

_INT32 = {_TYPE_INT32, _TYPE_UINT32, _TYPE_SINT32, _TYPE_FIXED32, _TYPE_SFIXED32}
_INT64 = {_TYPE_INT64, _TYPE_UINT64, _TYPE_SINT64, _TYPE_FIXED64, _TYPE_SFIXED64}


def _field_id(number: int) -> dict[bytes, bytes]:
    return {b"PARQUET:field_id": str(number).encode()}


def _primitive(field) -> Any:
    import pyarrow as pa

    if field.type in _INT32:
        return pa.int32()
    if field.type in _INT64:
        return pa.int64()
    if field.type == _TYPE_FLOAT:
        return pa.float32()
    if field.type == _TYPE_DOUBLE:
        return pa.float64()
    if field.type == _TYPE_BOOL:
        return pa.bool_()
    if field.type in {_TYPE_STRING, _TYPE_ENUM, _TYPE_BYTES}:
        return pa.binary() if field.type == _TYPE_BYTES else pa.string()
    raise RuntimeError(f"protobuf field {field.full_name} has no Parquet type")


def _is_map(field) -> bool:
    return bool(
        field.type == _TYPE_MESSAGE
        and field.message_type is not None
        and field.message_type.GetOptions().map_entry
    )


def schema_for(descriptor, *, max_recursion: int = MAX_RECURSION):
    """Parquet schema for one protobuf message descriptor."""
    import pyarrow as pa

    seen = {descriptor.full_name: [0]}
    fields = [
        _convert_field(field, seen, 0, max_recursion)
        for field in descriptor.fields
    ]
    return pa.schema(fields)


def _convert_field(field, seen: dict[str, list[int]], depth: int, max_recursion: int):
    import pyarrow as pa

    nullable = True
    if field.type == _TYPE_MESSAGE:
        value_type = _message_type(field, seen, depth, max_recursion)
    else:
        value_type = _primitive(field)
    if field.is_repeated and not _is_map(field) and SPECS_COMPLIANT:
        element_nullable = field.type == _TYPE_MESSAGE and not pa.types.is_binary(value_type)
        value_type = pa.list_(pa.field("element", value_type, nullable=element_nullable))
    return pa.field(
        field.name,
        value_type,
        nullable=nullable,
        metadata=_field_id(field.number),
    )


def _message_type(field, seen: dict[str, list[int]], depth: int, max_recursion: int):
    import pyarrow as pa

    depth += 1
    if _is_map(field) and SPECS_COMPLIANT:
        key_field, value_field = field.message_type.fields
        key_type = _primitive(key_field)
        value_type = (
            _message_type(value_field, seen, depth, max_recursion)
            if value_field.type == _TYPE_MESSAGE
            else _primitive(value_field)
        )
        return pa.map_(key_type, value_type)

    inner = field.message_type.full_name
    empty = len(field.message_type.fields) == 0
    if empty or len(seen.get(inner, [])) > max_recursion:
        return pa.binary()
    nested = {name: list(depths) for name, depths in seen.items()}
    nested.setdefault(inner, []).append(depth)
    return pa.struct(
        [
            _convert_field(child, nested, depth, max_recursion)
            for child in field.message_type.fields
        ]
    )


def row_for(message, schema, *, max_recursion: int = MAX_RECURSION) -> dict[str, Any]:
    """One Parquet row for one protobuf message, shaped like ``schema``."""
    return {
        field.name: _value(message, field, schema.field(field.name).type)
        for field in message.DESCRIPTOR.fields
        if schema.get_field_index(field.name) >= 0
    }


def _value(message, field, arrow_type):
    import pyarrow as pa

    if field.is_repeated and not _is_map(field):
        values = list(getattr(message, field.name))
        element = arrow_type.value_type if pa.types.is_list(arrow_type) else arrow_type
        return [_scalar(item, field, element) for item in values]
    if _is_map(field):
        mapping = getattr(message, field.name)
        value_field = field.message_type.fields_by_name["value"]
        value_type = arrow_type.item_type if pa.types.is_map(arrow_type) else arrow_type
        return [
            (key, _scalar(mapping[key], value_field, value_type))
            for key in mapping
        ]
    if field.has_presence and not message.HasField(field.name):
        return None
    if field.containing_oneof is not None and not message.HasField(field.name):
        return None
    return _scalar(getattr(message, field.name), field, arrow_type)


def _scalar(value, field, arrow_type):
    import pyarrow as pa

    if field.type == _TYPE_MESSAGE:
        if pa.types.is_binary(arrow_type) or pa.types.is_large_binary(arrow_type):
            return value.SerializeToString()
        return row_for(value, pa.schema(list(arrow_type)))
    if field.type == _TYPE_ENUM:
        return field.enum_type.values_by_number[int(value)].name
    if field.type == _TYPE_BYTES:
        return bytes(value)
    return value


def anyvalue_depth(message) -> int:
    """Deepest OTLP AnyValue in this message. A scalar value is depth 1."""
    deepest = 0
    descriptor = message.DESCRIPTOR
    if descriptor.full_name == ANYVALUE:
        which = message.WhichOneof("value")
        if which == "array_value":
            inner = [anyvalue_depth(item) for item in message.array_value.values]
            return 1 + (max(inner) if inner else 0)
        if which == "kvlist_value":
            inner = [anyvalue_depth(item.value) for item in message.kvlist_value.values]
            return 1 + (max(inner) if inner else 0)
        return 1
    for field in descriptor.fields:
        if field.type != _TYPE_MESSAGE:
            continue
        if field.is_repeated and not _is_map(field):
            for item in getattr(message, field.name):
                deepest = max(deepest, anyvalue_depth(item))
        elif _is_map(field):
            mapping = getattr(message, field.name)
            value_field = field.message_type.fields_by_name["value"]
            if value_field.type == _TYPE_MESSAGE:
                for key in mapping:
                    deepest = max(deepest, anyvalue_depth(mapping[key]))
        elif message.HasField(field.name):
            deepest = max(deepest, anyvalue_depth(getattr(message, field.name)))
    return deepest


def _anyvalue_type(depth: int):
    """AnyValue expanded through ``depth`` array and map levels. Never bytes."""
    import pyarrow as pa

    fields = [
        pa.field("string_value", pa.string(), nullable=True, metadata=_field_id(1)),
        pa.field("bool_value", pa.bool_(), nullable=True, metadata=_field_id(2)),
        pa.field("int_value", pa.int64(), nullable=True, metadata=_field_id(3)),
        pa.field("double_value", pa.float64(), nullable=True, metadata=_field_id(4)),
        pa.field("bytes_value", pa.binary(), nullable=True, metadata=_field_id(7)),
    ]
    if depth >= 1:
        child = _anyvalue_type(depth - 1) if depth > 1 else pa.struct([
            pa.field("string_value", pa.string(), nullable=True, metadata=_field_id(1)),
            pa.field("bool_value", pa.bool_(), nullable=True, metadata=_field_id(2)),
            pa.field("int_value", pa.int64(), nullable=True, metadata=_field_id(3)),
            pa.field("double_value", pa.float64(), nullable=True, metadata=_field_id(4)),
            pa.field("bytes_value", pa.binary(), nullable=True, metadata=_field_id(7)),
        ])
        array = pa.struct([
            pa.field(
                "values",
                pa.list_(pa.field("element", child, nullable=True)),
                nullable=True,
                metadata=_field_id(1),
            )
        ])
        kv = pa.struct([
            pa.field("key", pa.string(), nullable=True, metadata=_field_id(1)),
            pa.field("value", child, nullable=True, metadata=_field_id(2)),
        ])
        kvlist = pa.struct([
            pa.field(
                "values",
                pa.list_(pa.field("element", kv, nullable=True)),
                nullable=True,
                metadata=_field_id(1),
            )
        ])
        fields.insert(4, pa.field("array_value", array, nullable=True, metadata=_field_id(5)))
        fields.insert(5, pa.field("kvlist_value", kvlist, nullable=True, metadata=_field_id(6)))
    return pa.struct(fields)


def schema_for_trace(message):
    """Parquet schema for one OTLP request, expanded to the AnyValue depth it uses."""
    import pyarrow as pa

    depth = max(1, anyvalue_depth(message))
    if depth > ANYVALUE_DEPTH_LIMIT:
        raise RuntimeError(
            f"OTLP AnyValue depth {depth} exceeds the OpenTelemetry limit {ANYVALUE_DEPTH_LIMIT}"
        )
    return pa.schema(
        [_trace_field(field, depth) for field in message.DESCRIPTOR.fields]
    ), depth


def _trace_field(field, depth: int):
    import pyarrow as pa

    if field.type == _TYPE_MESSAGE:
        if field.message_type.full_name == ANYVALUE:
            value_type = _anyvalue_type(depth)
        else:
            value_type = pa.struct(
                [_trace_field(child, depth) for child in field.message_type.fields]
            )
    else:
        value_type = _primitive(field)
    if field.is_repeated and not _is_map(field):
        value_type = pa.list_(pa.field("element", value_type, nullable=True))
    return pa.field(field.name, value_type, nullable=True, metadata=_field_id(field.number))


def write_messages(messages: list, *, max_recursion: int = MAX_RECURSION) -> bytes:
    """Parquet bytes for these OTLP messages. Nested AnyValue stays a group."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    if not messages:
        raise RuntimeError("protobuf parquet write needs at least one message")
    descriptor = messages[0].DESCRIPTOR
    depth = max(max(1, anyvalue_depth(message)) for message in messages)
    if depth > ANYVALUE_DEPTH_LIMIT:
        raise RuntimeError(
            f"OTLP AnyValue depth {depth} exceeds the OpenTelemetry limit {ANYVALUE_DEPTH_LIMIT}"
        )
    schema = pa.schema([_trace_field(field, depth) for field in descriptor.fields])
    rows = [row_for(message, schema) for message in messages]
    table = pa.Table.from_pylist(rows, schema=schema)
    metadata = {
        b"parquet.proto.class": descriptor.full_name.encode(),
        b"parquet.proto.writeSpecsCompliant": b"true",
        b"parquet.proto.unwrapProtoWrappers": b"false",
        b"parquet.proto.maxRecursion": str(max_recursion).encode(),
        b"otel.attribute_value_depth": str(depth).encode(),
        b"otel.attribute_value_depth_limit": str(ANYVALUE_DEPTH_LIMIT).encode(),
    }
    descriptor_proto = descriptor.file.serialized_pb
    if descriptor_proto:
        metadata[b"parquet.proto.descriptor"] = descriptor_proto
    table = table.replace_schema_metadata(metadata)
    sink = pa.BufferOutputStream()
    pq.write_table(table, sink, compression="zstd")
    return sink.getvalue().to_pybytes()
