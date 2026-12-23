# Priority paths, and /raid/datasets left out

Restic has no priority field inside one snapshot. A snapshot is saved
only when its whole path list finishes, so a path that must land first
has to be its own snapshot, run first.

`/etc/restic/priority.txt` is that list, top to bottom. Tonight it is
one line: `/raid/signals/rustfs` (9.8G). The buckets there include
`signals-dataproducts`, `signals-nautilus`, `signals-lineage`,
`signals-artifacts`, and `signals-backup`. Each line is tagged
`priority` and `raid`. `forget` groups by host, tags, and paths, so
that snapshot does not compete with the later `/raid` snapshot for
retention.

The `/raid` walk then excludes every priority path. Otherwise restic
would read RustFS again, because the parent snapshot for `/raid` is
not the priority snapshot. Restore RustFS with:

```bash
tinybox-restic restore latest --tag priority --path /raid/signals/rustfs --target /mnt/restore
```

`/raid/datasets` is excluded. It is 777G, mostly `imagenet` (290G) and
`the-well` (284G), plus the other corpora. At 5.2 Mbps that tree alone
was about 15 days of upload time in front of nothing unique to this box.

Order each run: priority paths, then `/` and the ESP, then the rest of
`/raid`. At 640 KiB/s the 9.8G RustFS tree is about 4.5 hours, inside
the first off-hours window (start 03:44 UTC, pause 14:00 UTC).

`/raid/signals/kudu` is 41G and is still in the later raid walk. Another
line in `priority.txt` puts it second.
