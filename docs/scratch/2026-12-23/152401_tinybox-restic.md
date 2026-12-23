# tinybox restic to AWS S3

Filesystem backup for this host, separate from `just backup` (that path is
the portable logical stamp of Postgres and Kudu). rustic is not installed.
The system binary on `PATH` is `/usr/bin/restic` 0.12.1. It does not compress.
Dedup still makes a later run upload only changed blobs.

## Repository

Bucket `zndx-tinybox-backup` in `us-west-1`, account `293494727866`,
IAM user `gaius`. Created this afternoon. Public access is blocked, default
encryption is SSE-S3, versioning is off. Restic prefix:

`s3://zndx-tinybox-backup/restic`

`tinybox-restic init` created repository `10b0746934`. `config` and `keys/`
are the only objects. No snapshot yet.

The wrapper `/usr/local/sbin/tinybox-restic` clears `AWS_*` and
`LD_LIBRARY_PATH` before it sources `/etc/restic/aws.env`. A devenv shell
that points `AWS_ENDPOINT_URL_S3` at RustFS cannot retarget this client.
Checked by running `snapshots` with `AWS_ACCESS_KEY_ID=rustfsadmin` and
`AWS_ENDPOINT_URL_S3=http://127.0.0.1:9010` in the environment. It opened
the AWS repository.

`/etc/restic/aws.env` and `/etc/restic/password` are mode `0400` and are
excluded from the snapshot. `gaius` cannot `ssm:PutParameter`, so the
password is only at `/etc/restic/password`. Copy it off this host. A dead
boot disk also takes `~/.aws`.

Cache and temp files are `/raid/restic/cache` and `/raid/restic/tmp`, not
on the boot disk (`/` has about 8G free).

## What is backed up

`md0` is RAID0 (four NVMe, 3.6T, about 2.7T used). One disk failure loses
`/raid`. The boot disk is `sda2` (`/`, about 871G used). `sda1` is the 1G
ESP (`system-boot`, FAT, not in fstab). The boot snapshot mounts it
read-only at `/mnt/tinybox-esp` for the duration of the run.

| Tag | Paths | Left out |
|---|---|---|
| `boot` | `/`, ESP | `--one-file-system` skips `/raid` and virtual fs. Also `/nix/store`, `/snap`, snap package blobs, `/var/cache`, `/tmp`, `/var/tmp`, docker/containerd stores, `.cache`, `.venv`, `.m2`, `node_modules`, `__pycache__`, `target`, cargo registry/git, npm, rustup. Signals `.devenv/m2`, `.devenv/kudu`, `.devenv/state/venv`, `.devenv/impala`. |
| `raid` | `/raid` | `/raid/cache`, `/raid/dask-spill`, `/raid/hf_home`, `/raid/restic`, `lost+found` |

Kept on purpose: `/etc`, `/home`, `/nix/var`, `/var/lib` other than the
caches above, and `.devenv/state/postgres`. On the RAID: `signals`, `kudu`,
`datasets`, `checkpoints`, `weights`, `minio`, `qdrant`, `repos`, `build`.
`/raid/hf_home` is treated as a model cache. Drop that line from
`/etc/restic/exclude-raid.txt` if a model there is the only copy.
A directory named `target` anywhere on `/` is excluded (Cargo/Maven output).

Each boot run writes `/var/lib/tinybox-restic/layout.txt` first: `lsblk`,
`mdadm --detail`, mounts, fstab, `dpkg --get-selections`. No secrets.

## Pace and retention

The systemd units run as root at `nice` 19, idle IO class, and one CPU
(`CPUQuota=100%`). Upload and download are capped at 16 MiB/s
(`RESTIC_LIMIT_UPLOAD` in `/etc/restic/tinybox.env`).

| Timer | When | Does |
|---|---|---|
| `restic-tinybox.timer` | daily 03:30 UTC, no catch-up | both snapshots, then `forget` |
| `restic-tinybox-prune.timer` | Sunday 05:10 UTC, no catch-up | `prune --max-unused 10% --max-repack-size 2G` |

`forget` keeps the union of 14 daily, 8 weekly, 12 monthly, and 3 yearly
snapshots per tag. It does not prune. Next backup is
2026-12-24 03:30 UTC. The service was not started. The first run reads
every included file once; 0.12.1 will store those blobs uncompressed.

Restore, with the password file on the machine:

```bash
sudo tinybox-restic restore latest --tag boot --target /mnt/restore
sudo tinybox-restic restore latest --tag raid --target /mnt/restore
```
