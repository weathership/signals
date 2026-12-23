# Service-log shipper

Closed service logs now follow the settle contract as
`signals_dataproducts.service_log_tier1` (`#SL.00000031.LOGSHIP`).
Measured the same afternoon as the survey, after one statestore segment
had been verified. The 9G of impalad logs is still on `/`.

## What the shipper does

`just service-log-settle` runs `scripts/service_log_settle.py` on the
same interpreter as `just signal-settle` (pyiceberg, pyarrow, boto3).
It does not `uv sync`.

Default sources, in place, not moved:

| Service | Directory |
|---|---|
| impalad, catalogd, statestore | `.devenv/impala/<daemon>/logs` |
| kudu-master, kudu-tserver | `$SIGNALS_DATA_ROOT/kudu/{master,tserver}/logs` |
| atlas | `.devenv/atlas/logs` |
| ranger-admin | `.devenv/ranger/logs` |

A segment is a file the writer has finished: a glog file that is not the
current symlink target, an Atlas roll named `application-YYYY-MM-DD` (or
`audit|metrics|tasks|failed|large_messages-YYYY-MM-DD.log`), or a Ranger
file whose name contains `.log.YYYY-MM-DD`. Diagnostics, `.gz`, the
`profiles/` directory, symlink targets, and the live Atlas/Ranger names
(`application`, `audit.log`, undated `*.log`) stay. Devenv stdout is not
a source. `--source NAME=DIR` can add a directory of closed files.

Each closed file is split by UTC hour. One zstd level-3 Parquet per
`(epoch_hour, service)` is uploaded to RustFS and registered with
`Table.add_files` on the Polaris table. A path already referenced is
treated as success and verified again. The local file is deleted only
when every hour-slice of that file has an Impala count that matches the
rows written, and only when the path is still not a live target.
`--keep-local` skips that delete. Scratch Parquet is under
`$SIGNALS_DATA_ROOT/log-analog` and is removed after register.

The table is created by `register_service_log_table()` (Polaris, not
Impala DDL). `schema-apply` calls it after the Kudu-twin tier1 tables.
It is not in the `TIER1_TABLES` tuple those twins share. Partition is
identity on `epoch_hour` and `service`, because each object is one
partition value. Columns: `epoch_hour`, `service`, `severity`, `ts_ns`,
`site`, `query_id`, `message`, `segment_id`. Product id
`signals.observability.service_log` is in `config/platform/data-products.json`.

Postgres `service_log_settle_state` (database `signals`, port 5455) records
`segment_id`, service, source name, hour, rows, parquet bytes, source
bytes, s3 uri, and the registered / verified / source_removed times.
A source whose byte size still matches a fully verified set of slices is
not parsed again.

Log bodies do not go into Kudu. Query profiles are not walked. The
`hx_exchange` duplicate-provider warning is still the WARNING-byte
driver; this slice ships that line and does not quiet it.

## What was verified

```
just service-log-settle --service statestore --limit 1 --keep-local
```

First closed file by name:
`statestored.tinybox.rch.log.ERROR.20260919-140512.2459515` (263 bytes).
The live `statestored.INFO` symlink was not selected.

Impala `count(*)` for that `segment_id` returned 1. The Parquet object
is 2828 bytes at
`s3://signals-dataproducts/iceberg/signals_dataproducts/service_log_tier1/data/epoch_hour=497174/service=statestore/`.
A second run printed `already verified (263 bytes)` and the Impala table
count stayed 1. `--keep-local` left the ERROR file on disk. One row of
Parquet is larger than its source because of the file footer. Atlas text
gzips to about 1.4% of the plain file; a multi-megabyte segment is the
case that should shrink, and that case has not been shipped.

`tests/signals/test_service_log.py` plus the two catalog product tests
that do not pin the product count: 8 passed (`--noconftest`).

Impala verify uses `.devenv/state/venv` and `scripts/impala_query.py`.
That venv is `--no-dev` and did not have `impyla`. It was installed into
the venv only (`impyla`, `thrift-sasl`, `kerberos`), not into the
lockfile. A later `uv sync --no-dev` drops it. The shipper's failure
text says so. Do not use the Impala toolchain Python for this: Nix
`LD_LIBRARY_PATH` breaks its `kerberos` module with `GLIBC_2.38`.

## Stdout: Atlas, Ranger, Polaris

Re-measured 2026-12-23 14:58. Process capture is
`/run/user/1001/devenv-85cf547/processes/logs/` on the 13G user tmpfs.
The whole directory is 247M. These three are the ones asked about.
File-log sizes are the shipper's actual sources.

| Stream | Bytes | Since | Still growing | gzip-6 |
|---|---:|---|---|---|
| atlas.stdout.log | 20,657 | 2026-12-13 05:10 | no | 11.7% of the whole file |
| atlas.stderr.log | 0 | | | |
| ranger-admin.stdout.log | 27,271 | 2026-12-13 05:10 | no | startup text |
| ranger-admin.stderr.log | 22,445 | 2026-12-13 05:10 | no | startup text |
| polaris.stdout.log | 92,895,690 | 2026-12-13 05:09:53 | yes, through 14:55 | 4.5% of the last 2MB, 4.6% of the first 2MB |
| polaris.stderr.log | 257 | | | |
| atlas file logs | 1,037,357,978 (68 files) | daily rolls, ~50MB each | live `application` excluded | 1.33–1.41% of a 2MB sample |
| ranger file logs | 3.3M | dated `.log.YYYY-MM-DD` | undated live file excluded | 1.40% of an 800KB admin-log sample |

Atlas stdout is the logback configurator banner. The 989MB application
log is the file the shipper already selects (`application-YYYY-MM-DD`,
no `.log` suffix). Copying the 20KB banner onto RustFS does not change
either disk.

Ranger stdout and stderr are the EclipseLink startup warnings, about
50KB together, frozen since the process started. The admin log that
matters is the 3.3MB file tree. Its large dated files gzip to about
1.4%, so the settled form of the whole Ranger log is on the order of
50KB. Harvesting stdout adds another 50KB of a different text, on
tmpfs, and frees nothing on `/`.

Polaris has no rotated log. Quarkus warned at startup that
`quarkus.log.file.enable` is unused, and the console capture is the
server log: 375,522 lines, about half access-log and half other
timestamped lines, 88.6MB over 10.4 days, about 8.5MB/day. At the
measured gzip ratio that is about 4.2MB settled so far and about
0.4MB/day after that. The file is an open devenv fd. Uploading it does
not return the tmpfs pages. 89MB is under 1% of the 13G tmpfs and is
not on `/`. The shipper leaves it. A closed copy can be passed later
with `--source polaris=DIR`.

The other large stdout captures, not part of this request, are
`signals-engine.stderr` (88MB), `kdc.stderr` (37MB), and
`postgres.stderr` (33MB), all on the same tmpfs.

## Not done

No backfill. `just service-log-settle` without `--limit` is the run that
would delete verified closed files and relieve `/`. Live files stay
where `devenv.nix` points them until a later change of `--log_dir`.
`.devenv/kudu` (abandoned tablets) was not touched.
