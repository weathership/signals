#!/usr/bin/env python3
"""Settle closed service logs into signals_dataproducts.service_log_tier1.

Run with the gaius venv (pyiceberg, pyarrow, boto3), same as signal_settle:

  just service-log-settle
  just service-log-settle --dry-run
  just service-log-settle --service statestore --limit 1 --keep-local

Guru: #SL.00000031.LOGSHIP
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def main(argv: list[str] | None = None) -> int:
    from signals.ops.service_log import closed_logs, default_sources, settle_file

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", action="append", default=[], help="only these writers")
    parser.add_argument("--limit", type=int, default=0, help="stop after N closed files (0 = all)")
    parser.add_argument("--keep-local", action="store_true", help="leave the closed file in place")
    parser.add_argument("--dry-run", action="store_true", help="list closed segments and exit")
    parser.add_argument(
        "--source",
        action="append",
        default=[],
        metavar="SERVICE=DIR",
        help="extra closed-log directory (repeatable)",
    )
    args = parser.parse_args(argv)

    data_root = Path(os.environ.get("SIGNALS_DATA_ROOT", "/raid/signals"))
    scratch = Path(os.environ.get("SERVICE_LOG_SCRATCH", str(data_root / "log-analog")))
    sources = default_sources(ROOT, data_root)
    for item in args.source:
        service, _, directory = item.partition("=")
        if not service or not directory:
            print(f"bad --source {item!r} (want SERVICE=DIR)", file=sys.stderr)
            return 2
        sources.append((service, Path(directory)))
    wanted = set(args.service)
    settled = 0
    files = 0
    for service, directory in sources:
        if wanted and service not in wanted:
            continue
        closed = closed_logs(directory)
        total = sum(p.stat().st_size for p in closed)
        print(f"{service}: {len(closed)} closed file(s), {total} bytes, dir={directory}")
        if args.dry_run:
            for path in closed:
                print(f"  {path.stat().st_size:12}  {path.name}")
            continue
        for path in closed:
            if args.limit and files >= args.limit:
                print(f"limit {args.limit} reached")
                return 0
            files += 1
            settled += settle_file(
                path, service=service, scratch_dir=scratch, keep_local=args.keep_local
            )
    if args.dry_run:
        return 0
    print(f"verified slices: {settled}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
