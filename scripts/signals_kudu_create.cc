// Create the signals tier0 + reference tables via the C++ Kudu client.
// Guru: #SL.00000027.SCHEMA2
//
// HS2 `CREATE ... STORED AS KUDU` SIGSEGV'd the tablet server 415 times on
// 2026-08-24 (17:38 -> 18:57). Table creation goes through this binary and
// never through Impala DDL. See docs/scratch/2026-08-25/214236_schema-final-e2e.md
//
// Usage:  signals_kudu_create [--all | <table>] [epoch_hour]
//
// Idempotent: an existing table only gets its missing range partitions added,
// so this is safe to run from a process supervisor ahead of the write head.
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <iostream>
#include <string>
#include <vector>

#include "kudu/client/client.h"
#include "kudu/client/schema.h"
#include "kudu/common/partial_row.h"
#include "kudu/util/status.h"

using kudu::KuduPartialRow;
using kudu::Status;
using kudu::client::KuduClient;
using kudu::client::KuduClientBuilder;
using kudu::client::KuduColumnSchema;
using kudu::client::KuduColumnSpec;
using kudu::client::KuduColumnStorageAttributes;
using kudu::client::KuduSchema;
using kudu::client::KuduSchemaBuilder;
using kudu::client::KuduTable;
using kudu::client::KuduTableAlterer;
using kudu::client::KuduTableCreator;
using kudu::client::sp::shared_ptr;

namespace {

const char kGuru[] = "#SL.00000027.SCHEMA2";
const char kPrefix[] = "impala::signals_dataproducts.";

using Enc = KuduColumnStorageAttributes::EncodingType;
using Cmp = KuduColumnStorageAttributes::CompressionType;

/* Hot window in days. Kudu drops a whole day once its 24 HDF5 objects have
 * settled; tier1 object width stays hourly and is deliberately decoupled. */
const int kHotDays = 3;
const int kHoursPerDay = 24;

KuduColumnSpec* Col(KuduSchemaBuilder* b, const char* name,
                    KuduColumnSchema::DataType t, bool not_null, Enc e) {
  KuduColumnSpec* c = b->AddColumn(name)->Type(t)->Encoding(e)->Compression(Cmp::LZ4);
  if (not_null) {
    c->NotNull();
  } else {
    c->Nullable();
  }
  return c;
}

/* 1D array. No Encoding(): array cells are BINARY-physical and the element
 * encodings do not apply. LZ4 still helps on float payloads. */
void ArrCol(KuduSchemaBuilder* b, const char* name,
            KuduColumnSchema::DataType elem, bool not_null) {
  const KuduColumnSchema::KuduArrayTypeDescriptor d(elem);
  KuduColumnSpec* c = b->AddColumn(name)
                          ->Type(KuduColumnSchema::NESTED)
                          ->NestedType(KuduColumnSchema::KuduNestedTypeDescriptor(d))
                          ->Compression(Cmp::LZ4);
  if (not_null) {
    c->NotNull();
  } else {
    c->Nullable();
  }
}

struct TableSpec {
  const char* name;
  void (*build)(KuduSchemaBuilder*);
  std::vector<std::string> pk;
  std::vector<std::string> hash_cols;
  int hash_buckets;
  bool ranged; /* day-wide RANGE(epoch_hour) */
};

/* ---- signal_series: series registry. Declares each series' storage type and
 * canonical unit; the ingest parser routes val_i vs val_d on vtype. ---- */
void BuildSignalSeries(KuduSchemaBuilder* b) {
  Col(b, "series_id", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "name", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "vtype", KuduColumnSchema::INT8, true, Enc::RLE);
  Col(b, "unit", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "src", KuduColumnSchema::INT8, true, Enc::RLE);
  Col(b, "dcgm_field", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "description", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
}

/* ---- signal_tier0: every scalar sample. val_i carries integer-native
 * sources (16 of 17 DCGM families, plus power as mW); val_d carries genuine
 * floats (vLLM ratios, latency histograms). Exactly one is non-NULL. ---- */
void BuildSignalTier0(KuduSchemaBuilder* b) {
  // Kudu requires PK columns declared first, in key order. The dimensions
  // gpu/inst are in the PK (NOT NULL) so that the 6 GPUs of one DCGM series at
  // one ts_ns do not share a key and get UPSERT-collapsed to one. A metric
  // with no such dimension carries -1: DCGM series set gpu=0..N, inst=-1; a
  // per-endpoint vLLM series sets gpu=-1, inst=<ordinal>; a scalar cognition
  // series sets both -1.
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "series_id", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "gpu", KuduColumnSchema::INT8, true, Enc::RLE);
  Col(b, "inst", KuduColumnSchema::INT16, true, Enc::RLE);
  Col(b, "src", KuduColumnSchema::INT8, true, Enc::RLE);
  Col(b, "val_i", KuduColumnSchema::INT64, false, Enc::BIT_SHUFFLE);
  Col(b, "val_d", KuduColumnSchema::DECIMAL, false, Enc::BIT_SHUFFLE)
      ->Precision(18)
      ->Scale(6);
}

/* ---- latent_tier0: LatentMAS thoughts (2048-d) and transferred KV
 * (1024-d per GQA side per layer). seq is the row ordinal within the instant,
 * so a KV step emits seq=0..27 carrying layer=0..27 without widening the PK.
 * Requires --array_cell_max_elem_num >= 4096 (default 1024). ---- */
void BuildLatentTier0(KuduSchemaBuilder* b) {
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "stream_id", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "seq", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "kind", KuduColumnSchema::INT8, true, Enc::RLE);
  Col(b, "step", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "layer", KuduColumnSchema::INT16, false, Enc::RLE);
  Col(b, "norm", KuduColumnSchema::FLOAT, false, Enc::BIT_SHUFFLE);
  Col(b, "agent", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "model", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "ref", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  ArrCol(b, "vec", KuduColumnSchema::FLOAT, false);
  ArrCol(b, "k_vec", KuduColumnSchema::FLOAT, false);
  ArrCol(b, "v_vec", KuduColumnSchema::FLOAT, false);
}

/* ---- clt_feature: stable identity + top_logits signature. Written once per
 * CLT model; 28 x 20480 rows. Never tiers. ---- */
void BuildCltFeature(KuduSchemaBuilder* b) {
  Col(b, "model_id", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "layer", KuduColumnSchema::INT16, true, Enc::RLE);
  Col(b, "feature_idx", KuduColumnSchema::INT32, true, Enc::BIT_SHUFFLE);
  ArrCol(b, "top_token_id", KuduColumnSchema::INT32, true);
  ArrCol(b, "top_logit", KuduColumnSchema::FLOAT, true);
  Col(b, "decoder_norm", KuduColumnSchema::FLOAT, false, Enc::BIT_SHUFFLE);
}

/* ---- clt_label: append-only bitemporal. valid_from_ns is IN THE PK so a
 * re-label is a new row and can never overwrite the history this table exists
 * to hold. INSERT only -- there is no UPDATE path. ---- */
void BuildCltLabel(KuduSchemaBuilder* b) {
  Col(b, "model_id", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "layer", KuduColumnSchema::INT16, true, Enc::RLE);
  Col(b, "feature_idx", KuduColumnSchema::INT32, true, Enc::BIT_SHUFFLE);
  Col(b, "valid_from_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "label", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "agent", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "confidence", KuduColumnSchema::FLOAT, false, Enc::BIT_SHUFFLE);
  Col(b, "evidence_ref", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "supersedes_ns", KuduColumnSchema::INT64, false, Enc::BIT_SHUFFLE);
}

/* ---- clt_activation_tier0: the text->feature firing event. Sparse top-k
 * pairs (~115) are 230 elements / ~920 B, inside both caps at their defaults;
 * the dense alternative is 20480 floats = 80 KB, over the 64 KB cell cap. ---- */
/* ---- fmp_*_tier0: Gaius FMP Starter Annual warehouse. Plain scalars;
 * writers INSERT through Postgres impala_fdw kudu_scan (no Python impyla).
 * HS2 CREATE … STORED AS KUDU is not the apply path. ---- */
void BuildFmpProfileTier0(KuduSchemaBuilder* b) {
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "symbol", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "name", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "exchange", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "sector", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "industry", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "market_cap", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "website", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "description", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
}

void BuildFmpFilingsTier0(KuduSchemaBuilder* b) {
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "symbol", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "form", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "filed", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "url", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
}

void BuildFmpEarningsTier0(KuduSchemaBuilder* b) {
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "symbol", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "announced", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "eps", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "eps_estimated", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
}

void BuildFmpQuoteTier0(KuduSchemaBuilder* b) {
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "symbol", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "name", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "exchange", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "price", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "change", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "change_percent", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "volume", KuduColumnSchema::INT64, false, Enc::BIT_SHUFFLE);
  Col(b, "day_low", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "day_high", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
}

/* ---- semantica_*_tier0: Semantica graph, provenance, and chunks.
 * Current-state rows, hash-partitioned on graph_id. Not a time series, so
 * there is no epoch_hour range to expire. The FDW cannot DELETE; writers
 * upsert removed=1 and warehouse.v_* keeps removed=0. The flag is INT8, not
 * BOOL: kudu_scan cannot push a boolean NOT. Iceberg is the
 * settle tier and is not created here. ---- */
void BuildSemanticaNodeTier0(KuduSchemaBuilder* b) {
  Col(b, "graph_id", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "node_id", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "node_type", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "label", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "properties", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "updated_ns", KuduColumnSchema::INT64, false, Enc::BIT_SHUFFLE);
  Col(b, "removed", KuduColumnSchema::INT8, false, Enc::RLE);
}

void BuildSemanticaEdgeTier0(KuduSchemaBuilder* b) {
  Col(b, "graph_id", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "edge_id", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "source_id", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "target_id", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "edge_type", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "weight", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "properties", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "updated_ns", KuduColumnSchema::INT64, false, Enc::BIT_SHUFFLE);
  Col(b, "removed", KuduColumnSchema::INT8, false, Enc::RLE);
}

void BuildSemanticaProvenanceTier0(KuduSchemaBuilder* b) {
  Col(b, "graph_id", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "entity_id", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "entity_type", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "activity_id", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "agent_id", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "source_document", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "payload", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "recorded_ns", KuduColumnSchema::INT64, false, Enc::BIT_SHUFFLE);
}

void BuildSemanticaChunkTier0(KuduSchemaBuilder* b) {
  Col(b, "graph_id", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "chunk_id", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "document_id", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "body", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "updated_ns", KuduColumnSchema::INT64, false, Enc::BIT_SHUFFLE);
  Col(b, "removed", KuduColumnSchema::INT8, false, Enc::RLE);
}

void BuildHardwareInventoryTier0(KuduSchemaBuilder* b) {
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "vendor", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "sku", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "vendor_name", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "name", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "kind", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "source", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "physical", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "supply_w", KuduColumnSchema::INT32, false, Enc::BIT_SHUFFLE);
  Col(b, "rack_u", KuduColumnSchema::INT32, false, Enc::RLE);
  Col(b, "bays", KuduColumnSchema::INT32, false, Enc::RLE);
  Col(b, "cores", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "cpus", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "complete", KuduColumnSchema::INT32, false, Enc::RLE);
  Col(b, "hidden", KuduColumnSchema::INT32, false, Enc::RLE);
}

void BuildZcfgEnergyTier0(KuduSchemaBuilder* b) {
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "site", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "kind", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "utility", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "market", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "amount", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "unit", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "source_url", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "detail", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
}

void BuildFmpPortfolioTier0(KuduSchemaBuilder* b) {
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "symbol", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "book", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "bp", KuduColumnSchema::INT32, false, Enc::BIT_SHUFFLE);
  Col(b, "decision", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "as_of", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
}

// Verified attention-schema individuals. Gaius writers INSERT through
// Postgres impala_fdw kudu_scan. Foundry reads the Iceberg copy.
void BuildApertureSchemaTier0(KuduSchemaBuilder* b) {
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "individual_iri", KuduColumnSchema::STRING, true, Enc::PLAIN_ENCODING);
  Col(b, "class_iri", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "relation_iri", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "object_iri", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "valid_from", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "valid_to", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "source_slice_id", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "buffer", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "proof_count", KuduColumnSchema::INT32, false, Enc::RLE);
  Col(b, "hermit", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "manchester", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "narrative", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "salience", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "prev_path", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
  Col(b, "next_path", KuduColumnSchema::STRING, false, Enc::PLAIN_ENCODING);
}

void BuildFmpEodTier0(KuduSchemaBuilder* b) {
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "symbol", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "bar_date", KuduColumnSchema::STRING, true, Enc::DICT_ENCODING);
  Col(b, "open", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "high", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "low", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "close", KuduColumnSchema::DOUBLE, false, Enc::BIT_SHUFFLE);
  Col(b, "volume", KuduColumnSchema::INT64, false, Enc::BIT_SHUFFLE);
}

void BuildCltActivationTier0(KuduSchemaBuilder* b) {
  Col(b, "epoch_hour", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "ts_ns", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "text_id", KuduColumnSchema::INT64, true, Enc::BIT_SHUFFLE);
  Col(b, "pos", KuduColumnSchema::INT32, true, Enc::RLE);
  Col(b, "layer", KuduColumnSchema::INT16, true, Enc::RLE);
  ArrCol(b, "feat_idx", KuduColumnSchema::INT32, true);
  ArrCol(b, "feat_val", KuduColumnSchema::FLOAT, true);
  Col(b, "nnz", KuduColumnSchema::INT32, true, Enc::BIT_SHUFFLE);
  Col(b, "agent", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
  Col(b, "ref", KuduColumnSchema::STRING, false, Enc::DICT_ENCODING);
}

const std::vector<TableSpec>& Specs() {
  static const std::vector<TableSpec> kSpecs = {
      {"signal_series", BuildSignalSeries, {"series_id"}, {"series_id"}, 2, false},
      {"signal_tier0", BuildSignalTier0,
       {"epoch_hour", "ts_ns", "series_id", "gpu", "inst"}, {"series_id"}, 4, true},
      {"latent_tier0", BuildLatentTier0,
       {"epoch_hour", "ts_ns", "stream_id", "seq"}, {"stream_id"}, 2, true},
      {"clt_feature", BuildCltFeature,
       {"model_id", "layer", "feature_idx"}, {"feature_idx"}, 2, false},
      {"clt_label", BuildCltLabel,
       {"model_id", "layer", "feature_idx", "valid_from_ns"}, {"feature_idx"}, 2, false},
      {"clt_activation_tier0", BuildCltActivationTier0,
       {"epoch_hour", "ts_ns", "text_id", "pos", "layer"}, {"text_id"}, 4, true},
      {"fmp_profile_tier0", BuildFmpProfileTier0,
       {"epoch_hour", "ts_ns", "symbol"}, {"symbol"}, 2, true},
      {"fmp_filings_tier0", BuildFmpFilingsTier0,
       {"epoch_hour", "ts_ns", "symbol"}, {"symbol"}, 2, true},
      {"fmp_earnings_tier0", BuildFmpEarningsTier0,
       {"epoch_hour", "ts_ns", "symbol"}, {"symbol"}, 2, true},
      {"fmp_quote_tier0", BuildFmpQuoteTier0,
       {"epoch_hour", "ts_ns", "symbol"}, {"symbol"}, 2, true},
      {"fmp_eod_tier0", BuildFmpEodTier0,
       {"epoch_hour", "ts_ns", "symbol"}, {"symbol"}, 2, true},
      {"fmp_portfolio_tier0", BuildFmpPortfolioTier0,
       {"epoch_hour", "ts_ns", "symbol"}, {"symbol"}, 2, true},
      {"aperture_schema_tier0", BuildApertureSchemaTier0,
       {"epoch_hour", "ts_ns", "individual_iri"}, {"individual_iri"}, 2, true},
      {"zcfg_energy_tier0", BuildZcfgEnergyTier0,
       {"epoch_hour", "ts_ns", "site", "kind"}, {"site"}, 2, true},
      {"hardware_inventory_tier0", BuildHardwareInventoryTier0,
       {"epoch_hour", "ts_ns", "vendor", "sku"}, {"vendor"}, 2, true},
      {"semantica_node_tier0", BuildSemanticaNodeTier0,
       {"graph_id", "node_id"}, {"graph_id"}, 4, false},
      {"semantica_edge_tier0", BuildSemanticaEdgeTier0,
       {"graph_id", "edge_id"}, {"graph_id"}, 4, false},
      {"semantica_provenance_tier0", BuildSemanticaProvenanceTier0,
       {"graph_id", "entity_id"}, {"graph_id"}, 4, false},
      {"semantica_chunk_tier0", BuildSemanticaChunkTier0,
       {"graph_id", "chunk_id"}, {"graph_id"}, 4, false},
  };
  return kSpecs;
}

/* Day-aligned lower bound of the day containing 'hour'. */
int DayFloor(int hour) { return (hour / kHoursPerDay) * kHoursPerDay; }

bool BenignRangeError(const Status& s) {
  const std::string t = s.ToString();
  return t.find("already") != std::string::npos ||
         t.find("Already present") != std::string::npos ||
         t.find("overlap") != std::string::npos;
}

/* Provision [today-1day, today+2days) so the writer never stalls at a
 * boundary. Adding an existing range is benign. */
Status AddDayRanges(KuduClient* client, const std::string& table,
                    const KuduSchema& schema, int hour) {
  const int day0 = DayFloor(hour);
  for (int i = -1; i < kHotDays - 1; ++i) {
    KuduPartialRow* lo = schema.NewRow();
    KuduPartialRow* hi = schema.NewRow();
    Status rs = lo->SetInt32("epoch_hour", day0 + i * kHoursPerDay);
    if (rs.ok()) rs = hi->SetInt32("epoch_hour", day0 + (i + 1) * kHoursPerDay);
    if (!rs.ok()) return rs;
    KuduTableAlterer* alt = client->NewTableAlterer(table);
    Status s = alt->AddRangePartition(lo, hi)->Alter();
    delete alt;
    if (!s.ok() && !BenignRangeError(s)) return s;
  }
  return Status::OK();
}

/* Existing tablets keep their rows. Columns added to the spec after the
 * first create are applied here. impala_fdw_exec cannot add a column. */
Status AddMissingColumns(KuduClient* client, const std::string& full,
                         const TableSpec& spec, const KuduSchema& live) {
  KuduSchemaBuilder b;
  spec.build(&b);
  b.SetPrimaryKey(spec.pk);
  KuduSchema desired;
  Status built = b.Build(&desired);
  if (!built.ok()) return built;
  KuduTableAlterer* alt = nullptr;
  int added = 0;
  for (size_t i = 0; i < desired.num_columns(); ++i) {
    KuduColumnSchema col = desired.Column(i);
    if (live.HasColumn(col.name(), nullptr)) continue;
    if (alt == nullptr) alt = client->NewTableAlterer(full);
    KuduColumnSpec* c = alt->AddColumn(col.name())->Type(col.type());
    if (col.is_nullable()) {
      c->Nullable();
    } else {
      c->NotNull();
    }
    ++added;
  }
  if (alt == nullptr) return Status::OK();
  Status altered = alt->Alter();
  delete alt;
  if (!altered.ok()) return altered;
  std::cout << "added " << added << " column(s) on " << full << "\n";
  return Status::OK();
}

int CreateOne(KuduClient* client, const TableSpec& spec, int hour) {
  const std::string full = std::string(kPrefix) + spec.name;

  bool exists = false;
  Status s = client->TableExists(full, &exists);
  if (!s.ok()) {
    std::cerr << kGuru << " exists " << spec.name << ": " << s.ToString() << "\n";
    return 1;
  }
  if (exists) {
    shared_ptr<KuduTable> table;
    s = client->OpenTable(full, &table);
    if (!s.ok()) {
      std::cerr << kGuru << " open " << spec.name << ": " << s.ToString() << "\n";
      return 1;
    }
    s = AddMissingColumns(client, full, spec, table->schema());
    if (!s.ok()) {
      std::cerr << kGuru << " add-column " << spec.name << ": " << s.ToString() << "\n";
      return 1;
    }
    if (!spec.ranged) {
      std::cout << "exists " << spec.name << " (reference, no ranges)\n";
      return 0;
    }
    s = AddDayRanges(client, full, table->schema(), hour);
    if (!s.ok()) {
      std::cerr << kGuru << " add-range " << spec.name << ": " << s.ToString() << "\n";
      return 1;
    }
    std::cout << "exists " << spec.name << " ranges day=" << DayFloor(hour) << "\n";
    return 0;
  }

  KuduSchemaBuilder b;
  spec.build(&b);
  b.SetPrimaryKey(spec.pk);
  KuduSchema schema;
  s = b.Build(&schema);
  if (!s.ok()) {
    std::cerr << kGuru << " schema " << spec.name << ": " << s.ToString() << "\n";
    return 1;
  }

  KuduTableCreator* c = client->NewTableCreator();
  c->table_name(full).schema(&schema).num_replicas(1);
  c->add_hash_partitions(spec.hash_cols, spec.hash_buckets);
  int tablets = spec.hash_buckets;
  if (spec.ranged) {
    c->set_range_partition_columns(std::vector<std::string>{"epoch_hour"});
    const int day0 = DayFloor(hour);
    for (int i = -1; i < kHotDays - 1; ++i) {
      KuduPartialRow* lo = schema.NewRow();
      KuduPartialRow* hi = schema.NewRow();
      /* A silently-failed bound would create a partition over the wrong
       * range, so surface it rather than discarding the Status. */
      Status rs = lo->SetInt32("epoch_hour", day0 + i * kHoursPerDay);
      if (rs.ok()) rs = hi->SetInt32("epoch_hour", day0 + (i + 1) * kHoursPerDay);
      if (!rs.ok()) {
        std::cerr << kGuru << " range-bound " << spec.name << ": "
                  << rs.ToString() << "\n";
        delete c;
        return 1;
      }
      c->add_range_partition(lo, hi);
    }
    tablets *= kHotDays;
  }
  s = c->Create();
  delete c;
  if (!s.ok()) {
    std::cerr << kGuru << " create " << spec.name << ": " << s.ToString() << "\n";
    return 1;
  }
  std::cout << "created " << spec.name << " tablets=" << tablets
            << (spec.ranged ? " ranged" : " reference") << "\n";
  return 0;
}

}  // namespace

int main(int argc, char** argv) {
  const char* masters = std::getenv("KUDU_MASTERS");
  if (!masters) masters = "tinybox.dev.vista.zndx.org:7051";

  std::string which = argc > 1 ? argv[1] : "--all";
  int hour = argc > 2 ? std::atoi(argv[2])
                      : static_cast<int>(time(nullptr) / 3600);

  shared_ptr<KuduClient> client;
  Status s = KuduClientBuilder()
                 .master_server_addrs(std::vector<std::string>{masters})
                 .Build(&client);
  if (!s.ok()) {
    std::cerr << kGuru << " connect: " << s.ToString() << "\n";
    return 1;
  }

  // --drop <table>: delete the Kudu table so it can be recreated with a new
  // schema. Idempotent — a missing table is success.
  if (which == "--drop") {
    if (argc < 3) {
      std::cerr << kGuru << " --drop needs a table name\n";
      return 2;
    }
    const std::string full = std::string(kPrefix) + argv[2];
    bool exists = false;
    Status es = client->TableExists(full, &exists);
    if (!es.ok()) {
      std::cerr << kGuru << " exists " << argv[2] << ": " << es.ToString() << "\n";
      return 1;
    }
    if (!exists) {
      std::cout << "absent " << argv[2] << " (nothing to drop)\n";
      return 0;
    }
    Status ds = client->DeleteTable(full);
    if (!ds.ok()) {
      std::cerr << kGuru << " drop " << argv[2] << ": " << ds.ToString() << "\n";
      return 1;
    }
    std::cout << "dropped " << argv[2] << "\n";
    return 0;
  }

  int rc = 0;
  bool matched = false;
  for (const TableSpec& spec : Specs()) {
    if (which != "--all" && which != spec.name) continue;
    matched = true;
    int one = CreateOne(client.get(), spec, hour);
    if (one != 0) rc = one;
  }
  if (!matched) {
    std::cerr << kGuru << " unknown table: " << which << "\n  known:";
    for (const TableSpec& spec : Specs()) std::cerr << " " << spec.name;
    std::cerr << "\n";
    return 2;
  }
  return rc;
}
