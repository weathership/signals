-- Gaius FMP warehouse — Impala-visible shape of Kudu tier0.
-- Apply path is scripts/signals_kudu_create.cc (libkudu_client) plus
-- catalog_tables rows in signal-registry.sql. Writers INSERT through
-- Postgres impala_fdw kudu_scan. Do not schema-apply this file over
-- Python impyla; that client is not the THS runtime.
--
-- Grain: one ingest batch row per symbol (profile) or filing/earnings
-- line. Time grain = UTC hour (epoch_hour); range unit = DAY so a closed
-- day can DROP RANGE PARTITION after Iceberg settle (never row DELETE).
-- Catch-all VALUES < 0; the writer ADD RANGE PARTITIONs [today, today+2d).
--
-- tier1 (Iceberg) is PENDING with the in-fork Impala Iceberg row-table
-- write path; until it lands the logical names are tier0-only views.

CREATE DATABASE IF NOT EXISTS signals_dataproducts;

CREATE TABLE IF NOT EXISTS signals_dataproducts.fmp_profile_tier0 (
  epoch_hour INT,
  ts_ns BIGINT,
  symbol STRING,
  name STRING,
  exchange STRING,
  sector STRING,
  industry STRING,
  market_cap DOUBLE,
  website STRING,
  description STRING,
  PRIMARY KEY (epoch_hour, ts_ns, symbol)
)
PARTITION BY HASH (symbol) PARTITIONS 2,
RANGE (epoch_hour) (
  PARTITION VALUES < 0
)
STORED AS KUDU
TBLPROPERTIES (
  'kudu.num_tablet_replicas' = '1',
  'signals.tier' = '0',
  'signals.range_unit' = 'day',
  'signals.product' = 'gaius.fmp.warehouse',
  'signals.writer' = 'gaius FmpWarehouseFlow (impala_fdw kudu_scan)'
);

CREATE TABLE IF NOT EXISTS signals_dataproducts.fmp_filings_tier0 (
  epoch_hour INT,
  ts_ns BIGINT,
  symbol STRING,
  form STRING,
  filed STRING,
  url STRING,
  PRIMARY KEY (epoch_hour, ts_ns, symbol)
)
PARTITION BY HASH (symbol) PARTITIONS 2,
RANGE (epoch_hour) (
  PARTITION VALUES < 0
)
STORED AS KUDU
TBLPROPERTIES (
  'kudu.num_tablet_replicas' = '1',
  'signals.tier' = '0',
  'signals.range_unit' = 'day',
  'signals.product' = 'gaius.fmp.warehouse',
  'signals.writer' = 'gaius FmpWarehouseFlow (impala_fdw kudu_scan)'
);

CREATE TABLE IF NOT EXISTS signals_dataproducts.fmp_earnings_tier0 (
  epoch_hour INT,
  ts_ns BIGINT,
  symbol STRING,
  announced STRING,
  eps DOUBLE,
  eps_estimated DOUBLE,
  PRIMARY KEY (epoch_hour, ts_ns, symbol)
)
PARTITION BY HASH (symbol) PARTITIONS 2,
RANGE (epoch_hour) (
  PARTITION VALUES < 0
)
STORED AS KUDU
TBLPROPERTIES (
  'kudu.num_tablet_replicas' = '1',
  'signals.tier' = '0',
  'signals.range_unit' = 'day',
  'signals.product' = 'gaius.fmp.warehouse',
  'signals.writer' = 'gaius FmpWarehouseFlow (impala_fdw kudu_scan)'
);

CREATE TABLE IF NOT EXISTS signals_dataproducts.fmp_quote_tier0 (
  epoch_hour INT,
  ts_ns BIGINT,
  symbol STRING,
  name STRING,
  exchange STRING,
  price DOUBLE,
  change DOUBLE,
  change_percent DOUBLE,
  volume BIGINT,
  day_low DOUBLE,
  day_high DOUBLE,
  PRIMARY KEY (epoch_hour, ts_ns, symbol)
)
PARTITION BY HASH (symbol) PARTITIONS 2,
RANGE (epoch_hour) (
  PARTITION VALUES < 0
)
STORED AS KUDU
TBLPROPERTIES (
  'kudu.num_tablet_replicas' = '1',
  'signals.tier' = '0',
  'signals.range_unit' = 'day',
  'signals.product' = 'gaius.fmp.warehouse',
  'signals.writer' = 'gaius FmpWarehouseFlow / collect_fmp (impala_fdw kudu_scan)'
);

CREATE TABLE IF NOT EXISTS signals_dataproducts.fmp_eod_tier0 (
  epoch_hour INT,
  ts_ns BIGINT,
  symbol STRING,
  bar_date STRING,
  open DOUBLE,
  high DOUBLE,
  low DOUBLE,
  close DOUBLE,
  volume BIGINT,
  PRIMARY KEY (epoch_hour, ts_ns, symbol)
)
PARTITION BY HASH (symbol) PARTITIONS 2,
RANGE (epoch_hour) (
  PARTITION VALUES < 0
)
STORED AS KUDU
TBLPROPERTIES (
  'kudu.num_tablet_replicas' = '1',
  'signals.tier' = '0',
  'signals.range_unit' = 'day',
  'signals.product' = 'gaius.fmp.warehouse',
  'signals.writer' = 'gaius FmpWarehouseFlow / collect_fmp (impala_fdw kudu_scan)'
);

CREATE VIEW IF NOT EXISTS signals_dataproducts.fmp_profile AS
SELECT * FROM signals_dataproducts.fmp_profile_tier0;
CREATE VIEW IF NOT EXISTS signals_dataproducts.fmp_filings AS
SELECT * FROM signals_dataproducts.fmp_filings_tier0;
CREATE VIEW IF NOT EXISTS signals_dataproducts.fmp_earnings AS
SELECT * FROM signals_dataproducts.fmp_earnings_tier0;
CREATE VIEW IF NOT EXISTS signals_dataproducts.fmp_quote AS
SELECT * FROM signals_dataproducts.fmp_quote_tier0;
CREATE VIEW IF NOT EXISTS signals_dataproducts.fmp_eod AS
SELECT * FROM signals_dataproducts.fmp_eod_tier0;

-- Paper-book marks from the Gaius portfolio cycle. Same land path as the
-- EOD bars: impala_fdw kudu_scan INSERT, then the warehouse settle.
CREATE TABLE IF NOT EXISTS signals_dataproducts.fmp_portfolio_tier0 (
  epoch_hour INT,
  ts_ns BIGINT,
  symbol STRING,
  book STRING,
  bp INT,
  decision STRING,
  as_of STRING,
  PRIMARY KEY (epoch_hour, ts_ns, symbol)
)
PARTITION BY HASH (symbol) PARTITIONS 2,
RANGE (epoch_hour) (
  PARTITION VALUES < 0
)
STORED AS KUDU
TBLPROPERTIES (
  'kudu.num_tablet_replicas' = '1',
  'signals.tier' = '0',
  'signals.range_unit' = 'day',
  'signals.product' = 'gaius.fmp.warehouse',
  'signals.writer' = 'gaius portfolio_cycle (impala_fdw kudu_scan)'
);

CREATE VIEW IF NOT EXISTS signals_dataproducts.fmp_portfolio AS
SELECT * FROM signals_dataproducts.fmp_portfolio_tier0;

-- Attention-schema individuals. Gaius INSERT is impala_fdw kudu_scan.
-- Foundry reads the Iceberg copy gaius.aperture.schema, not this tablet.
CREATE TABLE IF NOT EXISTS signals_dataproducts.aperture_schema_tier0 (
  epoch_hour INT,
  ts_ns BIGINT,
  individual_iri STRING,
  class_iri STRING,
  relation_iri STRING,
  object_iri STRING,
  valid_from STRING,
  valid_to STRING,
  source_slice_id STRING,
  buffer STRING,
  proof_count INT,
  hermit STRING,
  manchester STRING,
  narrative STRING,
  salience DOUBLE,
  prev_path STRING,
  next_path STRING,
  PRIMARY KEY (epoch_hour, ts_ns, individual_iri)
)
PARTITION BY HASH (individual_iri) PARTITIONS 2,
RANGE (epoch_hour) (
  PARTITION VALUES < 0
)
STORED AS KUDU
TBLPROPERTIES (
  'kudu.num_tablet_replicas' = '1',
  'signals.tier' = '0',
  'signals.range_unit' = 'day',
  'signals.product' = 'gaius.aperture.schema',
  'signals.settle' = 'iceberg',
  'signals.consumer' = 'foundry',
  'signals.writer' = 'gaius ontology_buffer (impala_fdw kudu_scan)'
);
