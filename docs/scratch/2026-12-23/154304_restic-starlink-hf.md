# Hugging Face weights and the Starlink cap

The raid snapshot now keeps the Hugging Face downloads. The upload cap is
no longer 16 MiB/s.

## What is included

`/raid/hf_home` is 1.8M. The weights are the Hub cache.

| Tree | Size | In the raid snapshot |
|---|---:|---|
| `/raid/cache/huggingface/hub/models--*` | 1054 GiB | yes |
| `/raid/cache/huggingface/hub/blobs` | 20 GiB | yes |
| `/raid/cache/huggingface/hub/datasets--*` | 53 GiB | yes, same tree as the weights |
| `/raid/cache/sentence-transformers` | 31 GiB | yes (29 GiB of that is gte-Qwen2-7B) |
| `/raid/weights` | 4.8 GiB | yes, as before |
| `/raid/hf_home` | 1.8 MiB | yes |

Still excluded under `/raid/cache`: `uv` (19G), `vllm-qwen4` (a 10G virtualenv, not weights), `tinybox-driver`, `clef-demo`, `rch`. Also `/raid/dask-spill` and the restic cache.

`hub/` and `sentence-transformers/` both contain `CACHEDIR.TAG`. `--exclude-caches` would have skipped them even after taking `/raid/cache` off the exclude list. The raid invocation no longer passes that flag. The boot snapshot still does.

## Rate

A short put to `s3://zndx-tinybox-backup` this afternoon, then deleted:

| Test | Result |
|---|---:|
| one 32 MiB object | 16.0 Mbps (1.91 MiB/s) |
| four objects at once (32 MiB total) | 19.7 Mbps (2.35 MiB/s) |

That matches Starlink's published upload band (about 15–35 Mbps on residential, a bit higher on priority). US median upload in late 2026 is lower than this sample, around 7–21 Mbps depending on the study, so evenings can be slower than what we just saw.

16 MiB/s is 134 Mbps. The old cap sat above the dish and never limited anything. Restic's default of 5 S3 connections would have filled the uplink. On Starlink a full uplink queue drives latency from a few tens of milliseconds into seconds, for as long as the backup runs.

`RESTIC_LIMIT_UPLOAD` is now `1680` KiB/s, about 13.8 Mbps, 70% of the 19.7 Mbps measurement. Download cap is `8192` KiB/s (about 67 Mbps), because the down path is wider than the up path. `s3.connections` stays at the restic default of 5, under that aggregate cap.

At 13.8 Mbps the 1054 GiB of model files take about 7.6 days. The whole Hub, including the 53 GiB of datasets and the blobs, is about 8 days, plus about 6 hours for the sentence-transformers cache. Saturating the 19.7 Mbps we measured would cut the model files to about 5.3 days and make the link unusable for that week. The other ~1.5T on `/raid` outside `/raid/cache` is on top of the Hub either way.

The timer is unchanged: 03:30 UTC, idle IO, one CPU, and it runs until the snapshot finishes. The first run has still not been started.
