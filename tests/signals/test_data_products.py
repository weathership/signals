"""Federation data-product catalog, Iceberg SoR, and history-review method."""

from pathlib import Path

import pytest

from signals.ops.history import agent_brief, load_catalog, product_by_id, review, seed_details
from signals.ops.procedures import DATA_PRODUCT_HISTORY_REVIEW, get_method
from signals.ops.warehouse import (
    MemoryWarehouse,
    WarehouseError,
    default_warehouse,
    refuse_postgres,
)


def test_aspects_are_not_product_ids() -> None:
    from signals.ops.aspects import CATALOG_PRODUCT_ID, aspect_ids, product_specs

    cats = {p["id"] for p in load_catalog()["products"] if p.get("id")}
    aids = aspect_ids()
    assert CATALOG_PRODUCT_ID in cats
    assert not (aids & cats)
    required = {
        str(a)
        for spec in product_specs()
        for a in (spec.get("requires") or [])
    }
    assert required <= aids


def test_seed_asserts_spec_and_aspect_bindings() -> None:
    from signals.ops.aspects import CATALOG_PRODUCT_ID, WAREHOUSE_SPEC

    wh = MemoryWarehouse()
    seed_details(warehouse=wh)
    row = wh.get_product("signals.metaflow.snapshots")
    assert row is not None
    assert row["spec"] == WAREHOUSE_SPEC
    assert row["aspect.signals.aspect.identifiable"] == "declared"
    catalog = wh.get_product(CATALOG_PRODUCT_ID)
    assert catalog is not None
    assert catalog["spec"] == WAREHOUSE_SPEC
    assert catalog["def.signals.aspect.identifiable.title"]
    assert (
        catalog["spec.signals.spec.session.requires.signals.aspect.can_have_attachment"]
        == "true"
    )


def test_can_have_attachment_forbidden_max_count_is_zero() -> None:
    from signals.ops.aspects import aspect_spec_proto, aspects
    from signals.engine.generated.zndx.engine.v1 import engine_pb2

    row = next(a for a in aspects() if a["id"].endswith(".forbidden"))
    spec = aspect_spec_proto(row, engine_pb2)
    counts = [
        p.max_count
        for p in spec.shape.property
        if p.HasField("max_count") and p.path.predicate.endswith("attachments")
    ]
    assert 0 in counts
    allowed = next(a for a in aspects() if a["id"] == "signals.aspect.can_have_attachment")
    parent = aspect_spec_proto(allowed, engine_pb2)
    assert "signals.aspect.can_have_attachment.forbidden" in list(
        getattr(parent.shape, "or")
    )


def test_catalog_has_federation_peers() -> None:
    doc = load_catalog()
    assert "RustFS" in doc.get("description", "") or "Iceberg" in doc.get("description", "")
    cats = {p["id"]: p for p in doc["products"]}
    assert cats["signals.metaflow.snapshots"]["peer"] == "signals"
    assert cats["signals.metaflow.snapshots"]["kind"] == "snapshot"
    assert cats["signals.metaflow.snapshots"]["leaf"] == "root.platform"
    assert "nominally" in cats["signals.metaflow.snapshots"]["agent_focus"]
    assert "nominal" in doc["agent"]["review"]
    assert "gaius.cognition.outputs" in cats
    assert cats["gaius.cognition.outputs"]["peer"] == "gaius"
    assert "gaius.prospects.corpus" in cats
    assert cats["gaius.prospects.corpus"]["peer"] == "gaius"
    assert cats["gaius.prospects.corpus"]["kind"] == "corpus"
    assert cats["gaius.prospects.corpus"]["leaf"] == "root.internal.inference.extract"
    assert "gaius.fmp.warehouse" in cats
    assert cats["gaius.fmp.warehouse"]["peer"] == "gaius"
    assert cats["gaius.fmp.warehouse"]["leaf"] == "root.platform"
    assert "warehouse.v_fmp_" in cats["gaius.fmp.warehouse"]["agent_focus"]
    assert "gaius.curation.cot_reasoning" in cats
    assert cats["gaius.curation.cot_reasoning"]["kind"] == "reasoning"
    assert cats["gaius.curation.cot_reasoning"]["leaf"] == "root.internal.inference.extract"
    assert cats["gaius.curation.cot_reasoning"]["table_identifier"] == "hx.cot_reasoning"
    assert "aegir.usd-corpora" in cats
    assert "aegir.models.bespoke" in cats
    assert "atelier.classification.embeddings" in cats


def test_fmp_kudu_is_plain_scalar_ths() -> None:
    """FMP warehouse is C++ Kudu + catalog_tables, not Python impyla HS2."""
    from signals.ops.warehouse import SCHEMA_SQL

    root = Path(__file__).resolve().parents[2]
    cc = (root / "scripts" / "signals_kudu_create.cc").read_text(encoding="utf-8")
    registry = (root / "config" / "platform" / "signal-registry.sql").read_text(
        encoding="utf-8"
    )
    shape = (root / "config" / "platform" / "fmp-kudu.sql").read_text(encoding="utf-8")
    assert not any(p.name == "fmp-kudu.sql" for p in SCHEMA_SQL)
    for name in (
        "fmp_profile_tier0",
        "fmp_filings_tier0",
        "fmp_earnings_tier0",
        "fmp_quote_tier0",
        "fmp_eod_tier0",
        "fmp_portfolio_tier0",
        "aperture_schema_tier0",
    ):
        assert name in cc
        assert name in registry
        assert name in shape
    assert "impala_fdw kudu_scan" in cc
    assert "AddMissingColumns" in cc
    assert "alt->AddColumn" in cc
    assert "announced" in cc
    assert "schema-apply" in shape.lower() or "impyla" in shape.lower()


def test_zcfg_energy_is_a_ranged_kudu_product() -> None:
    """signals-hardware energy readings use the zcfg prefix, not signals@."""
    root = Path(__file__).resolve().parents[2]
    cc = (root / "scripts" / "signals_kudu_create.cc").read_text(encoding="utf-8")
    registry = (root / "config" / "platform" / "signal-registry.sql").read_text(
        encoding="utf-8"
    )
    kdc = (root / "scripts" / "kdc-init.sh").read_text(encoding="utf-8")
    assert "zcfg_energy_tier0" in cc
    assert '{"epoch_hour", "ts_ns", "site", "kind"}, {"site"}, 2, true' in cc
    assert "zcfg_energy_tier0" in registry
    assert "zcfg_energy_tier1" in registry
    assert "s3a://signals-dataproducts/iceberg/signals_dataproducts/zcfg/zcfg_energy_tier1" in registry
    assert "zcfg@$REALM" in kdc


def test_semantica_kudu_is_current_state_not_a_series() -> None:
    """Semantica heavy tables are C++ Kudu, hashed on graph_id, not HS2 DDL."""
    root = Path(__file__).resolve().parents[2]
    cc = (root / "scripts" / "signals_kudu_create.cc").read_text(encoding="utf-8")
    registry = (root / "config" / "platform" / "signal-registry.sql").read_text(
        encoding="utf-8"
    )
    for name in (
        "semantica_node_tier0",
        "semantica_edge_tier0",
        "semantica_provenance_tier0",
        "semantica_chunk_tier0",
    ):
        assert name in cc
        assert name in registry
    assert '{"graph_id", "node_id"}, {"graph_id"}, 4, false' in cc
    assert "signals.product\": \"semantica.graph\"" in registry or (
        '"signals.product": "semantica.graph"' in registry
    )


def test_iceberg_schema_is_sole_sor_not_pglite() -> None:
    root = Path(__file__).resolve().parents[2] / "config" / "platform"
    kudu = (root / "data-products-kudu.sql").read_text(encoding="utf-8")
    views = (root / "data-products-views.sql").read_text(encoding="utf-8")
    # Impala Iceberg DDL is retired — tier1 is created through Polaris
    # (signals.ops.iceberg_register); the MultiMetaProvider cannot load back
    # Impala-created Iceberg metadata on this fork.
    assert not (root / "data-products-iceberg.sql").exists()
    assert "details_tier0" in kudu and "STORED AS KUDU" in kudu
    assert "DROP RANGE PARTITION" in kudu
    assert "Never DELETE FROM" in kudu
    assert "RANGE (epoch_hour)" in kudu
    assert "HASH (e)" in kudu
    assert "168" in kudu
    assert "settle_weeks" in kudu
    assert "pglite" in kudu.lower()
    assert "UNION ALL" in views
    assert "signals_dataproducts.details AS" in views
    # role is an Impala reserved word; the exchange voice column is actor.
    assert "actor" in kudu and "actor" in views
    assert " role " not in kudu.lower() and " role " not in views.lower()
    # Every view masks tier1 weeks that still live in tier0 (no double-count).
    assert views.count("NOT IN") == 4


def test_tier1_registrar_matches_tier0_shape() -> None:
    from signals.ops.iceberg_register import (
        NAMESPACE,
        TIER1_TABLES,
        tier1_partition_column,
        tier1_schema,
    )

    assert NAMESPACE == "signals_dataproducts"
    assert TIER1_TABLES == (
        "tx_tier1",
        "details_tier1",
        "hx_exchange_tier1",
        "hx_reasoning_tier1",
    )
    assert tier1_partition_column("details_tier1") == "e"
    assert tier1_partition_column("tx_tier1") == "product_id"
    names = {t: [f.name for f in tier1_schema(t).fields] for t in TIER1_TABLES}
    assert names["tx_tier1"] == [
        "epoch_hour", "product_id", "tx_id", "ts_ns",
        "kind", "summary", "source", "ce_type",
    ]
    assert names["details_tier1"] == ["epoch_hour", "e", "a", "t", "v", "op", "ts_ns"]
    assert names["hx_exchange_tier1"] == [
        "epoch_hour", "product_id", "tx_id", "ts_ns", "agent", "actor", "message",
    ]
    assert names["hx_reasoning_tier1"] == [
        "epoch_hour", "product_id", "tx_id", "agent", "ts_ns",
        "quality", "lineage", "delta", "trace",
    ]


def test_no_tmp_warehouse_paths() -> None:
    root = Path(__file__).resolve().parents[2]
    for rel in (
        "config/impala/core-site.xml",
        "config/impala/hive-site.xml",
        "config/impala/catalog_schema.sql",
        "config/hms/metastore-site.xml",
    ):
        text = (root / rel).read_text(encoding="utf-8")
        assert "file:///tmp/signals-warehouse" not in text
        assert "s3a://signals-dataproducts" in text


def test_epoch_hour_and_four_week_settle() -> None:
    from signals.ops.warehouse import (
        HOURS_PER_WEEK,
        NS_PER_HOUR,
        SETTLE_WEEKS,
        epoch_hour,
        settle_before_hour,
        week_start_hour,
    )

    assert epoch_hour(0) == 0
    assert epoch_hour(NS_PER_HOUR - 1) == 0
    assert epoch_hour(NS_PER_HOUR) == 1
    assert week_start_hour(496320) == (496320 // 168) * 168
    assert SETTLE_WEEKS == 4
    now = 2954 * HOURS_PER_WEEK + 10
    assert settle_before_hour(now) == (2950 * HOURS_PER_WEEK)


def test_refuse_postgres_dsn() -> None:
    with pytest.raises(WarehouseError):
        refuse_postgres("postgresql://signals@127.0.0.1:5455/polaris")
    with pytest.raises(WarehouseError):
        refuse_postgres("jdbc:postgresql://localhost:5455/signals")
    refuse_postgres("impala://tinybox.dev.vista.zndx.org:21050")


def test_warehouse_env_cannot_be_pglite(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIGNALS_WAREHOUSE", "pglite")
    with pytest.raises(WarehouseError):
        default_warehouse()
    monkeypatch.setenv("SIGNALS_WAREHOUSE", "memory")
    assert isinstance(default_warehouse(), MemoryWarehouse)


def test_history_and_warehouse_never_import_postgres() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "signals" / "ops"
    for name in ("history.py", "warehouse.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "psycopg" not in text
        assert "import postgres" not in text
        assert "asyncpg" not in text


def test_seed_and_review_write_warehouse_not_jsonl(tmp_path: Path) -> None:
    import signals.ops.history as hist

    wh = MemoryWarehouse()
    hist.BRIEF_DIR = tmp_path / "briefs"
    written = seed_details(warehouse=wh)
    assert "signals.metaflow.snapshots" in written
    assert "gaius.cognition.outputs" in written
    assert wh.get_product("gaius.cognition.outputs") is not None
    ev, path = review(
        "gaius.cognition.outputs",
        kind="updated",
        summary="article-curate run 18",
        warehouse=wh,
    )
    assert ev["product_id"] == "gaius.cognition.outputs"
    assert ev["tx_id"] and ev["event_id"] == ev["tx_id"]
    from signals.uuidv7 import is_uuidv7

    assert is_uuidv7(ev["tx_id"])
    assert wh.tx
    assert any(f["e"] == "gaius.cognition.outputs" and f["a"] == "peer" for f in wh.details)
    assert wh.hx_reasoning and wh.hx_reasoning[0]["tx_id"] == ev["tx_id"]
    assert not list(tmp_path.glob("*.jsonl"))
    text = path.read_text(encoding="utf-8")
    assert "Quality" in text and "Lineage" in text and "Delta" in text
    prod = product_by_id("gaius.cognition.outputs")
    assert prod is not None
    assert "quality" in agent_brief(prod, ev).lower()
    assert "postgres" in agent_brief(prod, ev).lower() or "age" in agent_brief(prod, ev).lower()


def test_span_review_writes_one_pair_per_span_and_commits_after(tmp_path: Path) -> None:
    import signals.ops.history as hist
    from signals.ops.warehouse import WarehouseError
    from signals.uuidv7 import mint

    wh = MemoryWarehouse()
    hist.BRIEF_DIR = tmp_path / "briefs"
    tx_id = mint()
    spans = [
        {"agent": "thought", "actor": "cognition", "message": "a pattern", "trace": "pattern body", "quality": "ok"},
        {"agent": "tool", "actor": "cognition", "message": "searched", "trace": "tool body"},
    ]
    ev, path = review(
        "gaius.cognition.cycle",
        summary="cycle",
        warehouse=wh,
        product={
            "id": "gaius.cognition.cycle",
            "peer": "gaius",
            "tx_id": tx_id,
            "trace_committed": True,
            "spans": spans,
        },
    )
    assert ev["tx_id"] == tx_id
    assert path == Path()
    assert [row["agent"] for row in wh.hx_exchange] == ["thought", "tool"]
    assert [row["agent"] for row in wh.hx_reasoning] == ["thought", "tool"]
    assert all("Qwen" not in row["trace"] for row in wh.hx_reasoning)
    flag = [row for row in wh.details if row["a"] == "trace_committed"]
    assert flag == [{"e": "gaius.cognition.cycle", "a": "trace_committed", "v": "true", "t": tx_id, "op": True}]
    assert flag[0]["v"] == "true"
    with pytest.raises(WarehouseError):
        review(
            "gaius.cognition.cycle",
            warehouse=wh,
            product={"id": "gaius.cognition.cycle", "spans": [{"agent": "thought"}, {"agent": "thought"}]},
        )
    with pytest.raises(WarehouseError):
        review(
            "gaius.cognition.cycle",
            warehouse=wh,
            product={
                "id": "gaius.cognition.cycle",
                "spans": [{"agent": "big", "message": "x" * 65537}],
            },
        )


def test_memory_review_does_not_touch_impala(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import signals.ops.history as hist

    def boom():
        raise AssertionError("memory review must not open Impala")

    monkeypatch.setattr("signals.ops.tier_upkeep.apply_missing_ranges", boom)
    hist.BRIEF_DIR = tmp_path / "briefs"
    review(
        "gaius.prospects.corpus",
        summary="local",
        warehouse=MemoryWarehouse(),
        product={"id": "gaius.prospects.corpus", "peer": "gaius", "title": "Prospects"},
    )


def test_weeks_from_fills_the_gap_through_two_weeks_ahead() -> None:
    from signals.ops.tier_upkeep import weeks_from

    # Last range ends at 497952. Hour 499562 is ten weeks later.
    weeks = weeks_from(497952, 499562)
    assert weeks[0] == (497952, 498120)
    assert weeks[-1][1] > 499562
    assert all(hi - lo == 168 for lo, hi in weeks)


def test_span_review_fails_when_the_row_is_not_visible(tmp_path: Path) -> None:
    import signals.ops.history as hist
    from signals.ops.warehouse import WarehouseError
    from signals.uuidv7 import mint

    class Ghost(MemoryWarehouse):
        def _execute(self, sql: str, fetch: bool = False):
            return []

    hist.BRIEF_DIR = tmp_path / "briefs"
    with pytest.raises(WarehouseError, match="NORANGE"):
        review(
            "gaius.cognition.cycle",
            warehouse=Ghost(),
            product={
                "id": "gaius.cognition.cycle",
                "tx_id": mint(),
                "spans": [{"agent": "thought-0", "message": "gone"}],
            },
        )


def test_review_without_spans_still_writes_one_brief(tmp_path: Path) -> None:
    import signals.ops.history as hist

    wh = MemoryWarehouse()
    hist.BRIEF_DIR = tmp_path / "briefs"
    review(
        "gaius.prospects.corpus",
        summary="prospects",
        warehouse=wh,
        product={"id": "gaius.prospects.corpus", "peer": "gaius", "title": "Prospects"},
    )
    assert len(wh.hx_reasoning) == 1
    assert wh.hx_reasoning[0]["agent"] == "briefed"


def test_history_review_method_holds_until_understood() -> None:
    fsm = get_method(DATA_PRODUCT_HISTORY_REVIEW)
    fsm.step("event_received")
    assert fsm.is_holding()
    fsm.step("reviewing")
    assert fsm.is_holding()
    fsm.step("understood")
    assert fsm.is_terminal()


def test_latest_retract_tombstones_attr() -> None:
    from signals.ops.warehouse import project_details

    facts = [
        {"e": "p", "a": "kind", "v": "cognition", "t": "t1", "op": True},
        {"e": "p", "a": "kind", "v": "", "t": "t2", "op": False},
        {"e": "p", "a": "peer", "v": "gaius", "t": "t1", "op": True},
    ]
    row = project_details(facts, "p")
    assert row is not None
    assert "kind" not in row
    assert row["peer"] == "gaius"


def test_uuidv7_mint_is_ordered_and_version_7() -> None:
    from signals.uuidv7 import is_uuidv7, mint, unix_ms_of

    a, b = mint(), mint()
    assert is_uuidv7(a) and is_uuidv7(b)
    assert a < b or unix_ms_of(a) <= unix_ms_of(b)


def test_non_v7_tx_id_is_refused_and_remediable() -> None:
    import uuid

    from signals.ops.tx_remediate import remediation_request, to_proto
    from signals.ops.warehouse import MemoryWarehouse
    from signals.uuidv7 import NonUuid7TxId

    wh = MemoryWarehouse()
    bad = str(uuid.uuid4())
    with pytest.raises(NonUuid7TxId) as ei:
        wh.insert_tx({"tx_id": bad, "product_id": "gaius.cognition.outputs", "source": "gaius"})
    err = ei.value
    sig = err.boundary_signal()
    assert sig["kind"] == "TX_ID_NOT_UUIDV7"
    assert sig["kind_number"] == 5
    assert sig["offending"] == bad
    req = remediation_request(err)
    assert req["capability"] == "reauthor"
    proto = to_proto(err)
    from signals.engine.generated.zndx.engine.v1 import engine_pb2

    assert proto.signal.kind == engine_pb2.TX_ID_NOT_UUIDV7
    assert proto.signal.offending == bad


def test_unknown_product() -> None:
    with pytest.raises(KeyError):
        review("not.a.product", warehouse=MemoryWarehouse())


def _rustfs_env() -> dict[str, str]:
    return {
        "METAFLOW_DEFAULT_DATASTORE": "s3",
        "METAFLOW_DATASTORE_SYSROOT_S3": "s3://metaflow/metaflow",
        "METAFLOW_S3_ENDPOINT_URL": "http://127.0.0.1:9010",
    }


def test_platform_profile_is_rustfs() -> None:
    from signals.ops.metaflow_store import require_rustfs

    store = require_rustfs(env={}, profile=None)
    assert store["datastore"] == "s3"
    assert store["datastore_root"].startswith("s3://metaflow/")
    assert "9010" in store["rustfs_endpoint"]
    assert store["object_store"] == "rustfs"


def test_require_rustfs_refuses_local_or_wrong_endpoint() -> None:
    from signals.ops.metaflow_store import require_rustfs

    with pytest.raises(WarehouseError, match="local"):
        require_rustfs(env={"METAFLOW_DEFAULT_DATASTORE": "local"}, profile={})
    with pytest.raises(WarehouseError, match="unset"):
        require_rustfs(env={}, profile={})
    with pytest.raises(WarehouseError, match="not s3"):
        require_rustfs(env={"METAFLOW_DEFAULT_DATASTORE": "azure"}, profile={})
    with pytest.raises(WarehouseError, match="RustFS bucket"):
        require_rustfs(
            env={
                "METAFLOW_DEFAULT_DATASTORE": "s3",
                "METAFLOW_DATASTORE_SYSROOT_S3": "s3://someone-else/metaflow",
                "METAFLOW_S3_ENDPOINT_URL": "http://127.0.0.1:9010",
            },
            profile={},
        )
    with pytest.raises(WarehouseError, match="not RustFS"):
        require_rustfs(
            env={
                "METAFLOW_DEFAULT_DATASTORE": "s3",
                "METAFLOW_DATASTORE_SYSROOT_S3": "s3://metaflow/metaflow",
                "METAFLOW_S3_ENDPOINT_URL": "https://s3.amazonaws.com",
            },
            profile={},
        )


def test_facts_from_run_maps_code_data_deps_onto_details() -> None:
    from signals.ops.metaflow_store import PRODUCT_ID, facts_from_run, retained_snapshots

    facts = facts_from_run(
        {
            "flow_name": "DataProductTierUpkeep",
            "run_id": "42",
            "code_package": "s3://metaflow/metaflow/DataProductTierUpkeep/data/abc.tgz",
            "code_package_sha": "abc",
            "deps": "conda:python=3.12",
            "yk_app_id": "signals-dataproduct-tier-upkeep",
            "yk_queue": "root.platform",
        },
        env=_rustfs_env(),
        profile={},
    )
    assert facts["id"] == PRODUCT_ID
    assert facts["snapshot_uri"] == "s3://metaflow/metaflow/DataProductTierUpkeep/42"
    assert facts["data_uri"] == "s3://metaflow/metaflow/DataProductTierUpkeep/data"
    assert facts["code_package_sha"] == "abc"
    assert facts["run.DataProductTierUpkeep/42.snapshot_uri"] == facts["snapshot_uri"]
    assert facts["run.DataProductTierUpkeep/42.code_package_sha"] == "abc"
    snaps = retained_snapshots(facts)
    assert len(snaps) == 1
    assert snaps[0]["pathspec"] == "DataProductTierUpkeep/42"


def test_facts_from_run_refuses_empty_run() -> None:
    from signals.ops.metaflow_store import facts_from_run

    with pytest.raises(WarehouseError, match="flow_name"):
        facts_from_run({"flow_name": "", "run_id": ""}, env=_rustfs_env(), profile={})


def test_record_snapshot_writes_tx_facts_and_snapshot_brief(tmp_path: Path) -> None:
    import signals.ops.history as hist
    from signals.ops.metaflow_store import PRODUCT_ID, record_snapshot, retained_snapshots
    from signals.ops.tier_upkeep import walk

    hist.BRIEF_DIR = tmp_path / "briefs"
    wh = MemoryWarehouse()
    ev, path = record_snapshot(
        {
            "flow_name": "DataProductTierUpkeep",
            "run_id": "7",
            "code_package": "s3://metaflow/metaflow/DataProductTierUpkeep/data/deadbeef",
            "code_package_sha": "deadbeef",
            "deps": "pypi:metaflow==2.18",
            "yk_app_id": "signals-dataproduct-tier-upkeep",
            "yk_queue": "root.platform",
            "upkeep": walk(apply_sql=False),
        },
        warehouse=wh,
        env=_rustfs_env(),
        profile={},
    )
    assert ev["product_id"] == PRODUCT_ID
    assert ev["kind"] == "snapshot"
    assert ev["source"] == "metaflow"
    assert ev["assessment"] == "nominal"
    assert ev["review"]["current"] == "understood"
    assert ev["agent"] == "acp-observer"
    prod = wh.get_product(PRODUCT_ID)
    assert prod is not None
    assert prod["latest_run_id"] == "7"
    assert prod["object_store"] == "rustfs"
    assert prod["assessment"] == "nominal"
    assert prod["upkeep_nominal"] == "true"
    assert prod["quality"]
    assert prod["lineage"]
    assert prod["delta"]
    assert any(
        f["e"] == PRODUCT_ID and f["a"] == "run.DataProductTierUpkeep/7.snapshot_uri"
        for f in wh.details
    )
    assert wh.hx_reasoning[0]["quality"]
    assert wh.hx_reasoning[0]["agent"] == "acp-observer"
    assert wh.hx_exchange and "nominal" in wh.hx_exchange[0]["message"]
    text = path.read_text(encoding="utf-8")
    assert "ACP assessment" in text
    assert "proceeding" in text
    assert "RustFS" in text
    assert "deadbeef" in text
    assert "DataProductTierUpkeep/7" in text
    assert retained_snapshots(prod)[0]["run_id"] == "7"


def test_two_runs_keep_both_snapshot_attrs(tmp_path: Path) -> None:
    import signals.ops.history as hist
    from signals.ops.metaflow_store import PRODUCT_ID, record_snapshot, retained_snapshots

    hist.BRIEF_DIR = tmp_path / "briefs"
    wh = MemoryWarehouse()
    for rid in ("1", "2"):
        record_snapshot(
            {"flow_name": "DemoFlow", "run_id": rid},
            warehouse=wh,
            env=_rustfs_env(),
            profile={},
        )
    prod = wh.get_product(PRODUCT_ID)
    assert prod is not None
    snaps = retained_snapshots(prod)
    assert {s["run_id"] for s in snaps} == {"1", "2"}
    assert prod["latest_run_id"] == "2"
    assert prod["assessment"] == "not_upkeep"


def test_assess_upkeep_nominal_on_walk() -> None:
    from signals.ops.metaflow_store import assess_upkeep
    from signals.ops.tier_upkeep import walk

    doc = walk(apply_sql=False)
    out = assess_upkeep(
        doc,
        {
            "object_store": "rustfs",
            "snapshot_uri": "s3://metaflow/metaflow/DataProductTierUpkeep/1",
            "pathspec": "DataProductTierUpkeep/1",
            "run_id": "1",
            "yk_app_id": "signals-dataproduct-tier-upkeep",
            "yk_queue": "root.platform",
        },
        expected=True,
    )
    assert out["assessment"] == "nominal"
    assert out["upkeep_nominal"] == "true"
    assert out["upkeep_fsm"] == "settled"
    assert "DROP RANGE PARTITION" in out["assessment_ok"] or "ADD-only" in out["assessment_ok"]


def test_assess_upkeep_off_nominal_failed_or_delete() -> None:
    from signals.ops.metaflow_store import assess_upkeep
    from signals.ops.tier_upkeep import walk

    doc = walk(apply_sql=False)
    doc["fsm"]["current"] = "failed"
    bad = assess_upkeep(
        doc,
        {"object_store": "rustfs", "snapshot_uri": "s3://metaflow/x/1", "yk_queue": "root.platform"},
        expected=True,
    )
    assert bad["assessment"] == "off_nominal"
    assert "failed" in bad["assessment_off"]

    doc2 = walk(apply_sql=False)
    if doc2.get("drop_sql"):
        doc2["drop_sql"] = ["DELETE FROM signals_dataproducts.details_tier0"]
        gone = assess_upkeep(
            doc2,
            {
                "object_store": "rustfs",
                "snapshot_uri": "s3://metaflow/x/1",
                "yk_queue": "root.platform",
            },
            expected=True,
        )
        assert gone["assessment"] == "off_nominal"
        assert "DELETE FROM" in gone["assessment_off"]


def test_holding_upkeep_is_nominal_in_progress() -> None:
    from signals.ops.metaflow_store import assess_upkeep
    from signals.ops.tier_upkeep import walk

    doc = walk(apply_sql=False)
    doc["fsm"]["current"] = "verifying"
    out = assess_upkeep(
        doc,
        {
            "object_store": "rustfs",
            "snapshot_uri": "s3://metaflow/metaflow/DataProductTierUpkeep/1",
            "yk_queue": "root.platform",
        },
        expected=True,
    )
    assert out["assessment"] == "nominal"
    assert out["assessment_phase"] == "in_progress"
    assert out["upkeep_nominal"] == "true"


def test_upkeep_run_without_walk_is_off_nominal(tmp_path: Path) -> None:
    import signals.ops.history as hist
    from signals.ops.metaflow_store import record_snapshot

    hist.BRIEF_DIR = tmp_path / "briefs"
    wh = MemoryWarehouse()
    with pytest.raises(WarehouseError, match="off-nominal"):
        record_snapshot(
            {
                "flow_name": "DataProductTierUpkeep",
                "run_id": "9",
                "yk_app_id": "signals-dataproduct-tier-upkeep",
                "yk_queue": "root.platform",
            },
            warehouse=wh,
            env=_rustfs_env(),
            profile={},
        )
    # Observation is still in the warehouse.
    prod = wh.get_product("signals.metaflow.snapshots")
    assert prod is not None
    assert prod["assessment"] == "off_nominal"
    assert wh.hx_reasoning[0]["quality"]
