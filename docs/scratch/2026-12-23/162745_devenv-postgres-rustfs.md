# Devenv Postgres dumps in RustFS

The live cluster directory is `.devenv/state/postgres`. The host backup skips
that tree. The disaster copy is a logical dump in the shared lab bucket, on
the RustFS volume the priority snapshot ships first.

## Layout

```text
s3://signals-backup/projects/<project-id>/postgres/<UTC-stamp>/
  <db>.dump
  roles.sql
  MANIFEST.json
  SHA256SUMS
s3://signals-backup/projects/<project-id>/postgres/LATEST
```

Contract: `config/platform/peer-contract.json` → `devenv_postgres_backup`.
Endpoint is `http://127.0.0.1:9010` only. `SIGNALS_RUSTFS_URL` and `AWS_*`
cannot retarget the upload. `roles.sql` is `pg_dumpall --roles-only
--no-role-passwords`.

Each peer with `pg_port` or `engine_pg_port` publishes its own instance as a
client of `:9010`. `helix_foundry` has no port of its own; that database lives
on signals `:5455` and rides the signals dump.

## Signals publish

Stamp `20261223T162635Z`. Cluster `:5455`, user `rch`. Custom-format sizes:

| Database | Dump |
|----------|------|
| airflow | 8.4 MiB |
| helix_foundry | 828 B |
| metaflow | 64.5 MiB |
| polaris | 19 KiB |
| ranger | 323 KiB |
| signals | 4.4 MiB |
| signals_catalog | 6 KiB |

`postgres` maintenance database is not dumped. `--pull 20261223T162635Z`
checked `SHA256SUMS`. `roles.sql` has no `PASSWORD` clause. `signals.dump`
is a `pg_restore` archive.

`just backup` publishes after its own postgres section, reusing those `-Fc`
files and dumping any other user database. `just backup-postgres` is the
postgres-only path. `just restore-postgres-rustfs` downloads `LATEST` and
`pg_restore`s it. That restore was not run.

## Schedule

`signals-devenv-postgres-rustfs.timer` is enabled. Next run Thu 2026-12-24
03:01:57 UTC. `Persistent=false`, so enable did not fire a second dump.
The service was inactive after enable. Restic stayed inactive. Fourteen
daily stamps are kept. `LATEST` is written only after every object matches
its local size.
