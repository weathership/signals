# Skip .devenv under ~/local/src

The boot exclude file now has `/home/rch/local/src/**/.devenv`. Restic 0.12
matches that against the full path, and a matching directory drops
everything under it. The pattern is absolute because the timer runs as
root: `$HOME` would be `/root`, and `~` is not expanded.

That covers the checkout shells under `local/src`, about 80 of them,
including nested ones (`atelier/external/embedding-atlas`,
`noetic-studio/pkgs/objectives`). The four specific Signals lines
(m2, abandoned kudu, venv, impala logs) are gone. They were a subset.

`signals/.devenv/state/postgres` is inside that tree, so the filesystem
snapshot does not carry the live catalog. `just backup` is still the
logical dump of that database.

Not excluded, because they are outside `local/src`:
`/home/rch/local/srv/serve/.devenv`,
`/home/rch/local/srv/optillm/.devenv`,
`/home/rch/local/bin/flink/.devenv`,
`/home/rch/local/tmp/sage/.devenv`.
No `.devenv` showed up under `/raid/repos` or `/raid/signals`.

The backup unit is still inactive. The first run picks this up at 03:44 UTC.
