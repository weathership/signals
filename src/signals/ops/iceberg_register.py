"""Data-product tier1 tables — created through Polaris, never Impala DDL.

Impala ``CREATE TABLE … STORED AS ICEBERG`` on this HMS-free fork writes
metadata the MultiMetaProvider cannot load back (2026-08-30 phantom-table
incident: ``tx_tier1``/``details_tier1`` appeared in SHOW TABLES, failed
DESCRIBE, and vanished on INVALIDATE METADATA). The tier1 tables that work
(``signal_tier1``, ``gpu_dcgm_tier1``, ``hx.cot_reasoning``) were registered
through the Polaris REST catalog, which Impala discovers with zero
registration — so these four are created the same way, via PyIceberg.

Table locations derive from the Polaris catalog ``default-base-location``
(``s3://signals-dataproducts/iceberg``) — no explicit ``write.location``,
matching the working-table convention
``s3://signals-dataproducts/iceberg/signals_dataproducts/<table>``.

Guru: #SL.00000027.SCHEMA2 (HS2 Iceberg DDL is PENDING on this stack —
upstream IMPALA-13586 is read-only "yet"; the in-fork Transparent
Hierarchical Storage write path is the roadmap, and this Polaris
registration is the bridge).
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pyiceberg.catalog import Catalog
    from pyiceberg.partitioning import PartitionSpec
    from pyiceberg.schema import Schema
    from pyiceberg.table import Table

logger = logging.getLogger("signals.ops.iceberg_register")

NAMESPACE = "signals_dataproducts"
TIER1_TABLES = ("tx_tier1", "details_tier1", "hx_exchange_tier1", "hx_reasoning_tier1")
# Observability product. Not a Kudu twin: closed log segments settle straight
# to this table. Guru: #SL.00000031.LOGSHIP
SERVICE_LOG_TABLE = "service_log_tier1"
# Exploded activation hyperedge. One row per fired feature, label stamped
# at settle. Kudu keeps the sparse arrays and the hot codebook.
ACTIVATION_LABEL_TABLE = "clt_activation_label_tier1"
# OpenInference spans for one inference call. Not a Kudu twin: the engine
# appends a finished call here. Hot token deltas are not rows.
INFERENCE_SPAN_TABLE = "inference_span_tier1"
# Prime-agent trajectories. The row points at a Parquet object whose
# columns are the OTLP ExportTraceServiceRequest protobuf fields.
PRIME_TRACE_TABLE = "prime_trace_tier1"

_TABLE_PROPERTIES = {
    "signals.tier": "1",
    "write.parquet.compression-codec": "zstd",
    "write.parquet.compression-level": "3",
    "write.metadata.delete-after-commit.enabled": "true",
    "write.metadata.previous-versions-max": "10",
}


def polaris_catalog_properties() -> dict[str, str]:
    """REST-catalog properties for the Signals Polaris (:8181) over RustFS."""
    uri = os.environ.get("SIGNALS_POLARIS_URI", "http://127.0.0.1:8181/api/catalog")
    warehouse = os.environ.get("POLARIS_CATALOG_NAME", "signals")
    credential = os.environ.get("SIGNALS_POLARIS_CREDENTIAL", "admin:admin")
    return {
        "type": "rest",
        "uri": uri.rstrip("/"),
        "warehouse": warehouse,
        "credential": credential,
        "scope": "PRINCIPAL_ROLE:ALL",
        # Polarisfork has no STS — client FileIO uses RustFS keys directly.
        "header.X-Iceberg-Access-Delegation": "",
        "s3.endpoint": os.environ.get("SIGNALS_RUSTFS_ENDPOINT", "http://127.0.0.1:9010"),
        "s3.access-key-id": os.environ.get("RUSTFS_ACCESS_KEY", "rustfsadmin"),
        "s3.secret-access-key": os.environ.get("RUSTFS_SECRET_KEY", "rustfsadmin"),
        "s3.path-style-access": "true",
        "s3.region": "us-east-1",
    }


def load_polaris_catalog() -> "Catalog":
    from pyiceberg.catalog import load_catalog

    props = polaris_catalog_properties()
    catalog = load_catalog(props["warehouse"], **props)
    if (NAMESPACE,) not in set(catalog.list_namespaces()):
        catalog.create_namespace((NAMESPACE,))
    return catalog


def _schema(fields: list[tuple[str, str, bool, str]]) -> "Schema":
    """Build a Schema from (name, type, required, doc); ids assigned in order."""
    from pyiceberg.schema import Schema
    from pyiceberg.types import (
        BooleanType,
        FloatType,
        IntegerType,
        LongType,
        StringType,
    )

    types: dict[str, Any] = {
        "int": IntegerType(),
        "long": LongType(),
        "string": StringType(),
        "boolean": BooleanType(),
        "float": FloatType(),
    }
    return Schema(
        *(
            _nested_field(i + 1, name, types[t], required, doc)
            for i, (name, t, required, doc) in enumerate(fields)
        )
    )


def _nested_field(fid: int, name: str, ftype: Any, required: bool, doc: str):
    from pyiceberg.types import NestedField

    return NestedField(fid, name, ftype, required=required, doc=doc)


def _identity_spec(schema: "Schema", column: str) -> "PartitionSpec":
    return _identity_spec_columns(schema, (column,))


def _identity_spec_columns(schema: "Schema", columns: tuple[str, ...]) -> "PartitionSpec":
    from pyiceberg.partitioning import PartitionField, PartitionSpec
    from pyiceberg.transforms import IdentityTransform

    fields = []
    for i, column in enumerate(columns):
        source = schema.find_field(column)
        fields.append(
            PartitionField(
                source_id=source.field_id,
                field_id=1000 + i,
                transform=IdentityTransform(),
                name=column,
            )
        )
    return PartitionSpec(*fields)


def tier1_schema(table: str) -> "Schema":
    """Columns byte-match the *_tier0 twins (minus Kudu PRIMARY KEY)."""
    if table == "tx_tier1":
        return _schema(
            [
                ("epoch_hour", "int", True, "UTC hours since epoch; settle grain"),
                ("product_id", "string", True, "{peer}.{domain}.{name}"),
                ("tx_id", "string", True, "UUIDv7 — identity + datalog order"),
                ("ts_ns", "long", True, "event time, ns"),
                ("kind", "string", False, "created|updated|…"),
                ("summary", "string", False, ""),
                ("source", "string", False, ""),
                ("ce_type", "string", False, "CloudEvents type"),
            ]
        )
    if table == "details_tier1":
        return _schema(
            [
                ("epoch_hour", "int", True, "UTC hours since epoch; settle grain"),
                ("e", "string", True, "entity = product_id"),
                ("a", "string", True, "attribute"),
                ("t", "string", True, "tx_id (UUIDv7)"),
                ("v", "string", False, "value"),
                ("op", "boolean", False, "assert=true / retract=false"),
                ("ts_ns", "long", True, "event time, ns"),
            ]
        )
    if table == "hx_exchange_tier1":
        return _schema(
            [
                ("epoch_hour", "int", True, "UTC hours since epoch; settle grain"),
                ("product_id", "string", True, "{peer}.{domain}.{name}"),
                ("tx_id", "string", True, "UUIDv7"),
                ("ts_ns", "long", True, "event time, ns"),
                ("agent", "string", False, "reviewing agent"),
                ("actor", "string", False, "exchange voice, e.g. observer"),
                ("message", "string", False, ""),
            ]
        )
    if table == "hx_reasoning_tier1":
        return _schema(
            [
                ("epoch_hour", "int", True, "UTC hours since epoch; settle grain"),
                ("product_id", "string", True, "{peer}.{domain}.{name}"),
                ("tx_id", "string", True, "UUIDv7"),
                ("agent", "string", True, "reasoning agent"),
                ("ts_ns", "long", True, "event time, ns"),
                ("quality", "string", False, ""),
                ("lineage", "string", False, ""),
                ("delta", "string", False, ""),
                ("trace", "string", False, "reasoning trace / brief"),
            ]
        )
    raise ValueError(f"unknown tier1 table {table!r}")


def tier1_partition_column(table: str) -> str:
    """Iceberg partitions by identity — never epoch_hour (hour hotspots)."""
    return "e" if table == "details_tier1" else "product_id"


def service_log_schema() -> "Schema":
    """One row per log line. epoch_hour is the settle grain; service is the writer."""
    return _schema(
        [
            ("epoch_hour", "int", True, "UTC hour of the line"),
            ("service", "string", True, "writer: impalad, atlas, polaris, …"),
            ("severity", "string", True, "INFO|WARNING|ERROR|FATAL"),
            ("ts_ns", "long", True, "event time, ns, UTC"),
            ("site", "string", False, "file:line or logger"),
            ("query_id", "string", False, "Impala query id when the line carries one"),
            ("message", "string", True, "line text; stack continuations stay on the line"),
            ("segment_id", "string", True, "service/filename#epoch_hour — idempotency key"),
        ]
    )


def activation_label_schema() -> "Schema":
    """Settled hyperedge: one fired feature and the label that was current."""
    return _schema(
        [
            ("epoch_hour", "int", True, "UTC hour of the activation"),
            ("ts_ns", "long", True, "activation time, ns"),
            ("text_id", "long", True, "hash of the processed text"),
            ("pos", "int", True, "token position"),
            ("layer", "int", True, "model layer"),
            ("feature_idx", "int", True, "feature index"),
            ("feat_val", "float", True, "activation value"),
            ("ref", "string", False, "tx_id or corpus URI"),
            ("label", "string", False, "clt_label valid at ts_ns; empty if none"),
            ("label_agent", "string", False, "agent that assigned the label"),
            ("thought_type", "string", False, "thought category when ref is a thought"),
        ]
    )


def register_activation_label_table(catalog: "Catalog | None" = None) -> str:
    """Idempotent Polaris create of the settled activation hyperedge."""
    from pyiceberg.exceptions import NoSuchTableError, TableAlreadyExistsError

    cat = catalog or load_polaris_catalog()
    table_id = f"{NAMESPACE}.{ACTIVATION_LABEL_TABLE}"
    try:
        cat.load_table(table_id)
        return table_id
    except NoSuchTableError:
        pass
    schema = activation_label_schema()
    props = dict(_TABLE_PROPERTIES)
    props["signals.product"] = "gaius.clt.activation"
    try:
        cat.create_table(
            identifier=table_id,
            schema=schema,
            partition_spec=_identity_spec(schema, "epoch_hour"),
            properties=props,
        )
    except TableAlreadyExistsError:
        pass
    return table_id


def service_log_partition_columns() -> tuple[str, ...]:
    """One data file is one hour of one service, so both identities prune.

    The hx/tx tables partition on the entity only, because many writers share
    the current hour. A log segment is already split to a single hour before
    it is registered, and readers filter on that hour the way ``signal`` does.
    """
    return ("epoch_hour", "service")


def create_tier1_table(catalog: "Catalog", table: str) -> "Table":
    """Idempotent create of one tier1 table in the Polaris catalog."""
    from pyiceberg.exceptions import NoSuchTableError, TableAlreadyExistsError

    table_id = f"{NAMESPACE}.{table}"
    try:
        return catalog.load_table(table_id)
    except NoSuchTableError:
        pass
    schema = tier1_schema(table)
    logger.info("Creating Polaris Iceberg table %s", table_id)
    try:
        return catalog.create_table(
            identifier=table_id,
            schema=schema,
            partition_spec=_identity_spec(schema, tier1_partition_column(table)),
            properties=dict(_TABLE_PROPERTIES),
        )
    except TableAlreadyExistsError:
        return catalog.load_table(table_id)


def register_tier1_tables(catalog: "Catalog | None" = None) -> list[str]:
    """Create all data-product tier1 tables; returns the identifiers touched."""
    cat = catalog or load_polaris_catalog()
    out: list[str] = []
    for table in TIER1_TABLES:
        create_tier1_table(cat, table)
        out.append(f"{NAMESPACE}.{table}")
    return out


def register_service_log_table(catalog: "Catalog | None" = None) -> str:
    """Idempotent Polaris create of service_log_tier1. Returns the identifier.

    Parquet + zstd, same properties as the other tier1 tables. Impala Iceberg
    DDL is not used (#SL.00000027.SCHEMA2).
    """
    from pyiceberg.exceptions import NoSuchTableError, TableAlreadyExistsError

    cat = catalog or load_polaris_catalog()
    table_id = f"{NAMESPACE}.{SERVICE_LOG_TABLE}"
    try:
        cat.load_table(table_id)
        return table_id
    except NoSuchTableError:
        pass
    schema = service_log_schema()
    props = dict(_TABLE_PROPERTIES)
    props["signals.product"] = "signals.observability.service_log"
    logger.info("Creating Polaris Iceberg table %s", table_id)
    try:
        cat.create_table(
            identifier=table_id,
            schema=schema,
            partition_spec=_identity_spec_columns(schema, service_log_partition_columns()),
            properties=props,
        )
    except TableAlreadyExistsError:
        pass
    return table_id


def register_inference_span_table(catalog: "Catalog | None" = None) -> str:
    """Idempotent Polaris create of inference_span_tier1.

    Rows are OpenInference spans for one inference call. Impala Iceberg DDL
    is not used (#SL.00000027.SCHEMA2).
    """
    from pyiceberg.exceptions import NoSuchTableError, TableAlreadyExistsError

    from signals.ops.inference_trace import COLUMNS

    cat = catalog or load_polaris_catalog()
    table_id = f"{NAMESPACE}.{INFERENCE_SPAN_TABLE}"
    try:
        cat.load_table(table_id)
        return table_id
    except NoSuchTableError:
        pass
    schema = _schema(COLUMNS)
    props = dict(_TABLE_PROPERTIES)
    props["signals.product"] = "gaius.inference.trace"
    logger.info("Creating Polaris Iceberg table %s", table_id)
    try:
        cat.create_table(
            identifier=table_id,
            schema=schema,
            partition_spec=_identity_spec(schema, "epoch_hour"),
            properties=props,
        )
    except TableAlreadyExistsError:
        pass
    return table_id


def register_prime_trace_table(catalog: "Catalog | None" = None) -> str:
    """Idempotent Polaris create of prime_trace_tier1.

    Each row names one prime-agent trajectory. The trajectory itself is
    Parquet at s3_uri, with the OTLP protobuf fields as columns. Impala
    Iceberg DDL is not used (#SL.00000027.SCHEMA2).
    """
    from pyiceberg.exceptions import NoSuchTableError, TableAlreadyExistsError

    from signals.ops.prime_trace import COLUMNS

    cat = catalog or load_polaris_catalog()
    table_id = f"{NAMESPACE}.{PRIME_TRACE_TABLE}"
    try:
        cat.load_table(table_id)
        return table_id
    except NoSuchTableError:
        pass
    schema = _schema(COLUMNS)
    props = dict(_TABLE_PROPERTIES)
    props["signals.product"] = "gaius.prime.trace"
    logger.info("Creating Polaris Iceberg table %s", table_id)
    try:
        cat.create_table(
            identifier=table_id,
            schema=schema,
            partition_spec=_identity_spec(schema, "epoch_hour"),
            properties=props,
        )
    except TableAlreadyExistsError:
        pass
    return table_id

