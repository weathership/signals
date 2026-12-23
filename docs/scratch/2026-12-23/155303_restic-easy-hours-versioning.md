# Easy hours, and bucket versioning

The first snapshot can take months. It should not own the box or the
Starlink uplink while the US is at work.

## Pace

Upload cap is `640` KiB/s, about 5.2 Mbps. The dish did 19.7 Mbps on the
four-stream probe, so this is about a quarter of that uplink. Idle IO,
one CPU, nice 19. Download cap stays 8192 KiB/s.

Weekdays the process is frozen, not killed:

| Timer | When |
|---|---|
| `restic-tinybox-pause.timer` | Mon–Fri 09:00 America/New_York |
| `restic-tinybox-resume.timer` | Mon–Fri 17:00 America/Los_Angeles |

That is 9:00 Eastern through 17:00 Pacific, and the zone names follow
DST. Weekends are not paused. SIGSTOP keeps the file walk and the index.
A stop/start would throw away the in-memory progress and, until the
first snapshot exists, restic has no parent to skip unchanged files.
`s3.retries=15` covers the socket that dies across an 11-hour pause.

The backup still starts at 03:30 UTC. It was not started early. Next
start is 2026-12-24 03:44 UTC, after Pacific close of business, and the
Thursday pause is 14:00 UTC.

At 5.2 Mbps the 1054 GiB of Hub model files are about 20 days of upload
time. The weekday window is 13 hours and weekends run, about 113 hours
a week, so those model files are a bit over four calendar weeks. The
rest of `/raid` is more than that. Call the first complete snapshot
about two to three months. After it exists, a night of changes is an
incremental and usually finishes before 09:00 Eastern.

Sunday prune does nothing while that first backup is still running.

## Versioning

Yes. Enabled on `zndx-tinybox-backup` before the backup writes real
data. Restic packs are content-addressed, so versioning is not how we
keep history. `forget` is. Versioning is the undo if the keys are used
to delete objects or a prune removes the wrong packs.

Noncurrent versions expire after 30 days. Incomplete multipart uploads
abort after 7 days. Expired delete markers are removed. Without that
lifecycle, prune would stop freeing bytes: S3 would keep every deleted
pack. Object lock is off, because a locked pack cannot be pruned.
