# Storage root and stack backup

## One path

```bash
just bootstrap           # Kerberos required (KDC, keytabs, kinit, FQDN env)
devenv up -d             # Impala + Kudu start only with Kerberos
just backup              # full portable snapshot of all services (GSSAPI Impala)
just restore <stamp>     # full portable restore + verify
```

There is **no** NOSASL fallback, no service menu, no Kudu physical mode, and no
partial success. Bootstrap and stack processes **require** Kerberos.

## Durable data plane

```text
$SIGNALS_DATA_ROOT/          # default lab: /raid/signals  (user-chosen)
  kudu/                      # live Kudu FS — local to this host only
  rustfs/                    # RustFS volume (S3 API :9010; see governance-scale-plane)
  flink/
  backups/<stamp>/           # portable stamps only
  logical-restore/kudu/      # staged Parquet after just restore
```

Override once: `SIGNALS_DATA_ROOT=/raid/signals` in `.env`.

**Scale:** Atlas/Ranger bulk paths use **Kudu projections** (`just gov-kudu-projections-seed`);
objects use **RustFS** on `rustfs/` — not Postgres heap. Metaflow run
snapshots (first data product) land in the `metaflow` bucket
(`s3://metaflow/metaflow`); local Metaflow datastores are refused.
Data-product **details / tx / `hx`** land in Kudu `*_tier0`, settle to
Iceberg `*_tier1` on that volume — no
Postgres AGE copies. Doctrine:
[Governance scale plane](../architecture/governance-scale-plane.md),
[Data Products History](../architecture/data-product-history.md).

## What is portable

| Service | Portable artifact |
|---------|-------------------|
| Atlas (`signals` PG + AGE) | `postgres/signals.dump` |
| Ranger | `postgres/ranger.dump` (+ conf if installed) |
| Catalog | `postgres/signals_catalog.dump` |
| Polaris | dump if DB exists, else `polaris.ABSENT` |
| **Kudu tables** | `logical/kudu/*.parquet` via **DataFusion** (not FS copy) |
| rustfs / flink | `filesystem/*.tgz` or `*.EMPTY` |

Kudu **on-disk** directories are never part of a successful stamp. Hostnames are
embedded in tablet metadata; cross-host restore is **logical only** (Impala scan
→ Parquet on backup; DataFusion verify + stage on restore; CREATE/INSERT on the
new cluster).

## Stamp layout

```text
$SIGNALS_BACKUP_DIR/<UTC-stamp>/
  MANIFEST.json          # path=full-portable-all-services, portable=true, status=ok
  SHA256SUMS
  postgres/
  logical/               # DataFusion package (signals-df)
    MANIFEST.json
    kudu/
  ranger-conf/
  filesystem/            # rustfs, flink only
```

Failed runs leave `FAILED` and `status=failed` — **`just restore` refuses them**.

## Devenv Postgres in RustFS

The live cluster directory is `.devenv/state/postgres`. That tree is
regenerable local state. The disaster copy is a logical dump in the shared
lab bucket, on the RustFS volume the host backup ships first:

```text
s3://signals-backup/projects/<project-id>/postgres/<UTC-stamp>/
  <db>.dump          pg_dump -Fc --no-owner --no-acl
  roles.sql          pg_dumpall --roles-only --no-role-passwords
  MANIFEST.json
  SHA256SUMS
s3://signals-backup/projects/<project-id>/postgres/LATEST
```

Endpoint is the contract value `http://127.0.0.1:9010` (`devenv_postgres_backup`
in `config/platform/peer-contract.json`). The publisher refuses any other
target. `roles.sql` has no password hashes. Passwords come back from the
project secret store.

Signals publishes every user database on `:5455` (not the `postgres`
maintenance database). `signals`, `ranger`, and `signals_catalog` are
required. `polaris`, `metaflow`, `airflow`, and `helix_foundry` are included
when they exist. `helix_foundry` lives on this instance, so it rides the
signals dump. A peer does not publish it again.

```bash
just backup-postgres                         # signals, all user databases
just backup                                  # full portable stamp, then the same publish
just restore-postgres-rustfs                 # pg_restore LATEST into the local cluster
just restore-postgres-rustfs <UTC-stamp>
```

`scripts/devenv_postgres_rustfs.sh --project <id>` is the peer entry. The
peer uses its own `pg_port` or `engine_pg_port` from the contract and is a
client of `:9010`. It does not bind that port. Fourteen daily stamps are
kept. `LATEST` is updated only after every object is uploaded and sized.

`signals-devenv-postgres-rustfs.timer` runs the signals publish at 03:00 UTC.
It does not catch up a missed night. The host filesystem backup reads this
volume later the same morning, so the fresh dump is what a lost disk returns.

## Requirements

| Command | Needs |
|---------|--------|
| `just backup` | **Kerberos** ticket + GSSAPI Impala HS2 on FQDN; Postgres; Kudu; `signals-df` |
| `just restore` | Postgres up; `signals-df` for logical verify; full ok stamp |

```bash
just bootstrap           # required once per machine
devenv up -d
just kerberos-status     # expect: impala HS2 GSSAPI OK
just signals-df-build    # optional; also auto-built on backup
```

Impala and Kudu **only** run with Kerberos. Clients dial `$SIGNALS_KRB_HOST`
(never `127.0.0.1`). Logical Kudu export uses `signals.impala` / `impala_query.py`
(GSSAPI only).

## DataFusion

`crates/signals-df` owns the logical plane for every table-shaped service over
time (`logical/<service>/`). Today Kudu export is Impala → CSV → Parquet; verify
and SQL scale through DataFusion without Spark.

## Atlas + OL

Atlas SoR is `signals` PG. Portable governance (+ future OL labels) rides in
`signals.dump`. Marquez-web has no separate database.

## Weekly review

The design and the running jobs are reviewed together every week, and again
when a newer model is seated. Evidence collection is
`signals-dr-posture.timer` (Sunday 16:00 UTC, read-only). The judgment and
the note are specified in [Weekly DR review](./dr-review.md).
