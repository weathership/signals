# Service logs and the RustFS settle path

Survey of processes that write logs on this host, measured 2026-12-23 14:38,
and how that output should become an observability product next to DCGM
(`signal` / `gpu_metrics`) and agent exchange (`hx_exchange`, `hx_reasoning`).

`/` is 100% full (8.7G free of 916G). `/raid` has 716G free. The bytes that
matter for the root disk are Impala glog under the git checkout.

## Who writes, and where

Live log directories. Sizes are directory totals of regular files.

| Process | Log directory | Filesystem | Size | Retention today | Compression |
|---|---|---|---|---|---|
| impalad | `.devenv/impala/impalad/logs` | `/` | 9.0G | glog, 10 files per severity, 1800MB each | none |
| catalogd | `.devenv/impala/catalogd/logs` | `/` | 748M | same | none |
| statestore | `.devenv/impala/statestore/logs` | `/` | 18M | same | none |
| impalad profiles | `…/impalad/logs/profiles` | `/` | 190M | 10 files, 5000 queries each | none |
| atlas | `.devenv/atlas/logs` | `/` | 989M | logback daily, `maxHistory` 20 | none (pattern has no `.gz`) |
| ranger-admin | `.devenv/ranger/logs` | `/` | 3.3M | dated logback | none |
| kudu-master | `$SIGNALS_DATA_ROOT/kudu/master/logs` | `/raid` | 3.6G | glog, 10 × 1800MB | diagnostics only |
| kudu-tserver | `$SIGNALS_DATA_ROOT/kudu/tserver/logs` | `/raid` | 532M | glog; two binary names so 14 INFO files | diagnostics only |
| polaris | stdout, plus `/tmp/signals-polaris-bootstrap.log` | ephemeral | ~0 | none | none |
| signals-engine, signals-c2, signals-ui, marquez-web, kdc | stdout of the devenv process | not retained | ~0 | none | none |

`$SIGNALS_DATA_ROOT` is `/raid/signals`. Kudu already left the checkout.
Impala, Atlas, and Ranger did not: `devenv.nix` passes
`--log_dir="$PWD/.devenv/impala/<daemon>/logs"` and
`-Datlas.log.dir="$ATLAS_HOME/logs"`.

Also on `/`, and not the live logger:

- `.devenv/kudu` is 984M left from before the RAID move. It still holds
  tablet data files plus August diagnostics. The running master and tserver
  use `/raid/signals/kudu`.
- `.devenv/state/postgres` is 3.3G of database, not a log directory.
- `.devenv/m2` is 3.6G of Maven cache. `.devenv/ranger` is ~986M of the
  admin install; its `logs/` subdirectory is the 3.3M row above.

Postgres (`services.postgres`) has no `log_directory` override. Polaris,
the engine, C2, the UI, Marquez, and the KDC do not open a log file.

## Why Impala is the pressure

glog `max_log_size` defaults to 1800MB. Impala keeps
`max_log_files = 10` per severity (`components/impala/be/src/common/global-flags.cc`)
and deletes only when a live process rotates. Nothing compresses those files.
One daemon can therefore hold about 18GB of INFO plus 18GB of WARNING.

Measured impalad, at the cap:

| Severity | Files | Bytes |
|---|---|---|
| INFO | 10 | 5.7G |
| WARNING | 10 | 3.4G |
| profile | 10 | 190M |
| ERROR | 10 | 0.4M |

The open files (symlinks `impalad.INFO` / `impalad.WARNING`, started
2026-12-13) are still growing: 586M INFO and 405M WARNING. The INFO file
has about 3.2 million lines. A 2MB tail of WARNING is one site:
`MultiMetaProvider.java:124`,
`Duplicate table 'signals_dataproducts.hx_exchange' across meta providers`,
once per query. INFO is the matching per-query Iceberg planning chatter
(`SnapshotScan`, `LoggingMetricsReporter`, codegen cache).

Catalogd is the same shape at a smaller rate (INFO 395M, WARNING 177M,
ERROR 172M, 10 files each). Statestore is 15M of INFO.

Kudu master on RAID is the same glog policy: 10 INFO files, 3.3G, one of
them already 1800M. Diagnostics are the exception. `RollingLog` defaults
`compress_after_close_` and gzips the closed segment
(`components/kudu/src/kudu/util/rolling_log.cc`). Master diagnostics are
9 files, 100M, all `.gz`. That is the incremental compression already in
the tree: each closed segment, once, then the plain file is removed.
glog INFO and WARNING never enter that path. Atlas logback rolls daily
and keeps 20 days with no `.gz` suffix, so those files stay plain text
(~48M per day, 989M on disk).

## The settle contract to copy

Hot rows live in Kudu. Settled bytes live on RustFS
(`s3://signals-dataproducts/iceberg/…`, Polaris catalog `signals`).
Readers use one Impala view: tier0 `UNION ALL` tier1, and tier1 hours
that are still in Kudu are masked. Expiry is `DROP RANGE PARTITION`
after verify. There is no `DELETE`.

`scripts/signal_settle.py` (`just signal-settle`, guru `#SL.00000025.TIERUP`)
is the worked example, per closed UTC hour:

1. Read `signal_tier0` for that `epoch_hour` through the Postgres
   `kudu_scan` foreign table.
2. Write one HDF5 analog (`schema_version` 2, native widths).
3. Upload to
   `s3://signals-dataproducts/iceberg/signals_dataproducts/signal_tier1/data/epoch_hour=H/`.
4. Append the file to Iceberg `signal_tier1` through Polaris
   (`scripts/iceberg_hdf5_register.sh` → `IcebergHdf5Register`).
5. Verify `count(signal_tier1 WHERE epoch_hour = H)` equals rows written.
6. Record the hour in Postgres `signal_settle_state`.
7. `DROP RANGE PARTITION` for a closed day only when every hour of that
   day that was present in Kudu is verified.

`gpu_metrics` splits the same contract. The analog write is a Metaflow
step. `public.gpu_metrics_settle()` (`config/platform/gpu-metrics-settle.sql`,
`#SL.00000026.SETTLE`) only checks Iceberg, then `impala_fdw_exec` of
`DROP RANGE PARTITION`. A missing analog raises. The live hour is skipped.

`hx_exchange` and `hx_reasoning` use the same grain (`epoch_hour`, week
tablets, `signals.settle_weeks = 4`) in
`config/platform/data-products-kudu.sql`. Long trace bodies are objects:
`gaius.curation.cot_reasoning` is `hx.cot_reasoning` at
`s3://signals-dataproducts/iceberg/hx/cot_reasoning`. Optagent snapshots
are already compressed objects,
`s3://signals-dataproducts/optagent/snapshots/<id>.tar.gz`. Nautilus
journals write ahead to the `signals-nautilus` bucket (nisshi) and do
not keep a local log.

RustFS buckets created before the process (`devenv.nix` `rustfsBuckets`):
`signals-artifacts`, `signals-lineage`, `weathership-memory`,
`signals-backup`, `signals-dataproducts`, `metaflow`, `signals-nautilus`.
Warehouse tables use `signals-dataproducts`.

## What standard logs should become

A service log is an observability product in that family. The body
should not sit in Kudu. `hx_*` already caps strings at 64KiB, Kudu WAL
is local disk, and one impalad INFO stream is multi-gigabyte per-query
text. The hot tier for a log is the single open file a human tails.
The product is the closed segments.

Match the settle steps, with the closed segment in the role of the hour:

1. Keep the live glog or logback file on RAID,
   `$SIGNALS_DATA_ROOT/logs/<service>/`, small `max_log_size`.
2. When a segment closes, compress that file only (zstd). Do not
   recompress history. This is `RollingLog::CompressFile`, with zstd
   in place of gzip.
3. Upload the segment to
   `s3://signals-dataproducts/iceberg/signals_dataproducts/service_log_tier1/…`
   partitioned by `epoch_hour` and `service`.
4. Register an Iceberg append. Numeric series use HDF5
   (`write.format.default = hdf5` on `signal_tier1` and
   `gpu_metrics_tier1`). Log lines are text, so the settled file is
   Parquet with zstd, one row per line:
   `epoch_hour`, `service`, `severity`, `ts_ns`, `site`, `query_id`,
   `message`. Query profiles stay a sibling object (they are already
   a rotated thrift log under `logs/profiles`), referenced from the
   same hour, the way `hx_reasoning.trace` references a protobuf URI.
5. Verify the Impala count for that hour and service.
6. Delete the local closed segment. Leave the open file.
7. Keep a Postgres state row in the shape of `signal_settle_state`
   (hour, service, rows, bytes, s3 uri, verified).

There is no Kudu range to drop. The union view is the Iceberg table.
`tail` of the open file remains the live surface, the way
`:9410/v1/metrics` is the live DCGM yield and `signal` is the retained
one.

Services to include, in the order they cost disk: impalad, catalogd,
kudu-master, kudu-tserver, atlas, statestore, ranger-admin. Polaris and
the Python and Rust processes need a log file first; today their
stdout is not on disk.

The per-query `hx_exchange` duplicate-provider warning is a separate
defect. It is most of the WARNING bytes. Shipping it to RustFS preserves
it. Quieting that line cuts the rate.

## Out of scope for the shipper

Do not delete `.devenv/kudu` as part of log shipping. It is an abandoned
tablet tree, and something else may still open it. Do not put log
bodies in `signal_tier0`. DCGM samples and log lines are different
products that share a clock (`epoch_hour`) and a store (RustFS via
Polaris).
