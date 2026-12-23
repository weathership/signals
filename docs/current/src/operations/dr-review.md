# Weekly disaster-recovery review

The backup design and the running system are both reviewed every week.
A newer model does the review again from the start, including this page.

The weekly timer only collects evidence. Judgment happens when a model is
seated, because that is when a new model can see a hole the last one missed.
Grok scheduled tasks expire after seven days and run only while a session is
open, so they are not this duty.

## When it is due

A review is due when any of these is true:

- `build/dr-review/last-review.json` is missing
- `reviewed_utc` in that file is at least 7 days old
- `model` in that file is not the model seated in this session

`scripts/dr_review_due.sh` answers the first two. The seated model compares
its own name with `model`. Write that name as the system prompt states it.

Check at the start of a session. If the user opened with other work, finish
that work first, then run the review before the session goes idle. Say that
the review is starting.

## What a review is

Read the evidence, then the design, then the assumptions. Do not treat a
green timer as a sound design.

1. Collect evidence: `just dr-posture` (`scripts/dr_posture_collect.sh`).
   It is read-only. It does not start the host backup, prune, or a restore.
2. Read `build/dr-review/evidence.json`, this page, and
   [Storage and backup](./storage-and-backup.md).
3. **Implementation.** Did the machines do what the design says? Timers,
   snapshot ages, restic version, the upload cap, the Postgres `LATEST`
   object, peer prefixes, disk space, and whether host files drifted.
   Secret-file hashes stay in the local evidence file. The note says only
   whether they changed.
4. **Design.** Can a fresh host actually come back? Walk restore order:
   restic password and AWS credentials, priority RustFS snapshot, devenv
   Postgres `pg_restore`, logical Kudu, then the rest of the box. A step
   with no off-host copy is a design hole even if the job is "enabled."
5. **Assumptions.** Revisit every assumption below. Mark it still held,
   weakened, or false, and say what evidence you used. Add a new row when
   this review relied on something the list does not say.
6. **Model generation.** If `model` changed, or there is no previous review,
   this is a new framework generation, not a status delta. Re-read the
   policy and ask what this model can verify, explain, or automate that the
   previous one could not. Change this page when the policy should change,
   and bump `framework_generation`. Keep a procedure only when it is still
   the right procedure.
7. Write the note to `docs/scratch/$(date --iso-8601)/HHMMSS_dr-posture-review.md`.
8. Record the latch:
   `scripts/dr_review_record.sh --model "<model>" --note "<path>" --generation <n>`.

Do not print secret values. Do not copy `/etc/restic/password` or
`/etc/restic/aws.env` into the note, the chat, or git. Do not start
`restic-tinybox.service`. Do not `pg_restore` onto the live cluster unless
the operator asked for a drill. A hole found in the review is recorded.
It is not closed in that same change unless the operator asked.

## Assumptions to revisit

| Id | Assumption |
|----|------------|
| A1 | 640 KiB/s leaves the Starlink uplink usable, and the weekday pause still matches US business hours. |
| A2 | `/raid/cache` model weights belong in the raid snapshot. `/raid/datasets` can be fetched again. |
| A3 | RAID0 loss is survivable because an S3 snapshot of `/raid/signals/rustfs` exists and can be restored. |
| A4 | The restic password and the AWS credentials can be recovered after the boot disk is lost. |
| A5 | RustFS Postgres objects plus `pg_restore` recreate devenv databases. Role passwords come from the project secret store. |
| A6 | Each peer publishes its own Postgres. Signals does not dump peer ports. A database on the signals instance rides the signals stamp. |
| A7 | Kudu recovery is logical Parquet from `just backup`, and that stamp exists somewhere a fresh host can read. |
| A8 | A missed Postgres night loses at most a day, and that gap is acceptable. |
| A9 | Restic 0.12.1 without compression is acceptable at the upload cap. |
| A10 | Host backup config that lives only under `/etc/restic` and `/usr/local/sbin` can be rebuilt from this repo's notes. |
| A11 | Weekday `SIGSTOP` keeps a multi-day first snapshot from starting over. |
| A12 | Bucket versioning is an undo window. Object lock stays off so prune can delete packs. |
| A13 | `.devenv` trees outside `/home/rch/local/src` stay in the boot snapshot until the operator excludes them. |

## Where the pieces live

| Piece | Path |
|-------|------|
| Evidence (local) | `build/dr-review/evidence.json` |
| Latch (local) | `build/dr-review/last-review.json` |
| Collector | `scripts/dr_posture_collect.sh` |
| Due check | `scripts/dr_review_due.sh` |
| Weekly timer | `signals-dr-posture.timer` (Sunday 16:00 UTC) |
| Session notice | `.grok/hooks/dr-review.json` |
| Notes | `docs/scratch/<date>/HHMMSS_dr-posture-review.md` |
