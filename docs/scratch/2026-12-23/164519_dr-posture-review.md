# DR posture review

Model: Grok 4.7. Framework generation: 1. Previous review: none.
Evidence: `build/dr-review/evidence.json`, collected 2026-12-23T16:44:23Z
on tinybox.lan at git `52e25f9`. That file stays local. Secret-file hashes
are in it. This note says only that the second collection in this session
recorded no hash drift, and that there is no older baseline.

This is the first review, so it is a new framework generation. The charter
is `docs/current/src/operations/dr-review.md`.

## Implementation

The machines match the schedule that is installed. They have not yet
produced an off-host copy.

| Check | Evidence |
|-------|----------|
| Restic | 0.12.1 (go1.18.1, linux/amd64). `snapshots` returned ok and an empty list. |
| Upload cap | `RESTIC_LIMIT_UPLOAD=640`, download cap 8192 KiB/s. |
| Backup timer | `restic-tinybox.timer` active. Next elapse Thu 2026-12-24 03:44:16 UTC. `Persistent=false`. |
| Backup service | `inactive` before and after this review. This review did not start it. |
| Pause / resume | Weekdays 09:00 America/New_York and 17:00 America/Los_Angeles. Next pause Thu 2026-12-24 14:00 UTC, next resume Thu 2026-12-24 01:00 UTC. |
| Prune | Next Sun 2026-12-27 05:21:42 UTC. Service inactive. |
| Priority path | `/raid/signals/rustfs` only. Measured 10,582,634,496 bytes (9.86 GiB). |
| Postgres timer | `signals-devenv-postgres-rustfs.timer` active. Next Thu 2026-12-24 03:01:57 UTC. Service inactive. |
| Signals LATEST | `20261223T162635Z` in `signals-backup`. |
| Peer prefixes | Present: signals. Missing: aegir, atelier, gaius, synth, semantica, optagent, signals-hardware, metabase. |
| DR evidence timer | Installed and enabled this review. Next Sun 2026-12-27 16:06:44 UTC. The timer unit has no last trigger. The oneshot has not run. |
| Disk | `/` has 8,214,245,376 bytes free (7.65 GiB of 916 GiB). `/raid` has 763,087,024,128 bytes free (711 GiB). Used on `/raid` is 2.70 TiB. |
| Host files | `/etc/restic/{priority,exclude-boot,exclude-raid,README,password,aws.env}` are present and root-only. The wrapper is present. |

`/etc/restic/exclude-boot.txt` still says the logical dump is `just backup`.
The disaster copy of devenv Postgres is the RustFS prefix. The comment is
stale. The exclude path itself is `/home/rch/local/src/**/.devenv`.

Raid excludes include `/raid/datasets`. The raid walk does not pass
`--exclude-caches` (wrapper line 130). The boot walk does (line 126).
Hub weights, sentence-transformers, and `/raid/weights` stay in the raid
snapshot by that policy.

## Design

Restore order for a fresh host, and where it stops:

1. Restic password and AWS credentials. Both live only on this boot disk
   (`/etc/restic/password`, `/etc/restic/aws.env`, `~/.aws`). `gaius` could
   not `ssm:PutParameter` when the repo was created. This review did not
   copy either file and did not retry SSM. A snapshot that does not exist
   yet would still be unopenable after the boot disk dies. This is the
   first hole.
2. Priority snapshot of `/raid/signals/rustfs`. The bucket has versioning
   and the repo id, and zero snapshots. The Postgres objects and the rest
   of RustFS exist only on RAID0. One disk failure loses them. At 640 KiB/s
   the 9.86 GiB tree is about 4.5 hours, inside the first off-hours window
   (about 03:44–14:00 UTC). The backup timer will start that on its own
   Thursday. This review left it alone.
3. `pg_restore` of the signals stamp. `LATEST` names `20261223T162635Z`.
   This review did not restore it onto the live cluster. The eight other
   peers with a Postgres port have no prefix. `helix_foundry` has no port
   of its own and rides the signals stamp.
4. Logical Kudu. The newest `just backup` stamp on disk is
   `20260808T161213Z` with `kudu_mode: skip`. It sits under
   `/raid/signals/backups`, which is the same RAID0 and is not a priority
   path. Nothing schedules `just backup`.
5. The rest of the box, including Hugging Face weights. No raid snapshot
   exists. The same-day size notes put the hub near 1054 GiB and
   sentence-transformers near 31 GiB. This review did not re-walk those
   trees. At 640 KiB/s that weight set is about 20 days of continuous
   upload, about five weeks once the weekday pause is included.

## Assumptions

| Id | Verdict | Why |
|----|---------|-----|
| A1 | still held | Cap is still 640 KiB/s. Pause and resume calendars still match 09:00 Eastern and 17:00 Pacific on weekdays. The same-day Starlink probe (16.0 Mbps one stream, 19.7 Mbps four streams) is well above the cap. This review did not upload another probe. |
| A2 | still held | `/raid/datasets` is excluded. The raid walk does not pass `--exclude-caches`, so the weight trees with `CACHEDIR.TAG` stay in scope. |
| A3 | false | `snapshots` is empty. RAID0 loss still loses `/raid/signals/rustfs`. |
| A4 | false | Password and AWS credentials are only on the boot disk. No off-box copy was added. |
| A5 | weakened | The signals objects exist and `LATEST` resolves. Role passwords are omitted by contract. Nobody has applied `pg_restore` to a scratch cluster. |
| A6 | weakened | Signals published its own port and did not dump the others. Eight peer prefixes are absent, so "each peer publishes" is not true yet. |
| A7 | false | No logical Kudu stamp exists off this RAID0, and the August stamp skipped Kudu. `just backup` is not scheduled. |
| A8 | still held | The Postgres timer is `Persistent=false`. A missed night waits until the next 03:00 UTC. That one-day gap is still the policy. |
| A9 | weakened | 0.12.1 cannot compress. The cap is what keeps Starlink usable. The same cap makes the first weight snapshot a multi-week upload. A later review should look at the recorded `restic_version` before treating "no compression" as settled. |
| A10 | weakened | Scratch notes and `storage-and-backup.md` describe the host backup. The wrapper, unit files, and exclude lists are only under `/etc/restic` and `/usr/local/sbin`. Rebuilding them is a reconstruction, and A4 still blocks opening the repo. |
| A11 | weakened | Pause and resume timers are installed. No snapshot has been stopped and continued, so the "SIGSTOP keeps the walk" behavior is not yet observed on this host. |
| A12 | still held | Versioning is Enabled. Lifecycle rule `restic-undo-window` expires noncurrent versions after 30 days, aborts incomplete multipart uploads after 7 days, and drops expired delete markers. It does not expire current objects. Object lock is not configured. |
| A13 | still held | `.devenv` under `/home/rch/local/src` is excluded. These four are outside that pattern and stay in the boot snapshot: `/home/rch/local/srv/serve/.devenv`, `/home/rch/local/srv/optillm/.devenv`, `/home/rch/local/bin/flink/.devenv`, `/home/rch/local/tmp/sage/.devenv`. |

## Model generation

There was no previous review and no previous model on the latch. Generation
is 1.

What this model can do that the Sunday collector cannot: read the evidence
against the restore order, compare its own name with the latch, and check
bucket versioning, object lock, and the upload cap without printing
credentials. The session hook only knows age. The model name is the other
half of "due."

What the next model should ask again, because this one could not settle it:

- Whether a scratch restore drill is safe to run without touching the live
  cluster. This review did not invent one.
- Whether an off-box store for the restic password exists that `gaius` is
  allowed to write. SSM put was denied earlier. This review did not retry it.
- Whether a newer restic with compression should replace 0.12.1. The
  evidence file now records the version so a change is visible.
- Whether peer repos have started publishing. Look for their prefixes.
  Signals still does not dump their ports.
- Whether a Grok scheduled task has become durable. As of this review those
  tasks expire after seven days and run only while a session is open, so
  they are not this duty.

The charter now says a hole is recorded and is not closed in that same
change unless the operator asked. The due check is "at least 7 days"
(`age >= max_age`), so the weekly boundary is due and a zero limit is due
immediately. A fresh latch stays ok against 604800 seconds.

## Changes this review

The weekly duty is now the charter, `scripts/dr_review_due.sh`,
`scripts/dr_review_record.sh`, `scripts/dr_review_session_hook.sh`,
`scripts/dr_posture_collect.sh`, `signals-dr-posture.timer`, and
`.grok/hooks/dr-review.json`. `just dr-posture` collects evidence.
`CLAUDE.md` tells a seated model to run the due check.

Left open on purpose: no host backup start, no password copy, no
`pg_restore`, no peer dumps, no restic upgrade, no change to the four
`.devenv` trees outside `~/local/src`.
