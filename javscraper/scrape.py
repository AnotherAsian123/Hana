"""CLI entry point.

Run the API server:
    python -m javscraper.api
    # or
    uvicorn javscraper.api:app --host 0.0.0.0 --port 8090

Scrape ids directly (no server):
    python -m javscraper.scrape SSNI-672 SSIS-0012 U
    python -m javscraper.scrape --file ids.txt --concurrency 10
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from .config import load
from .scraper import Scraper


async def _scrape_ids(ids: list[str], concurrency: int, out: str | None) -> None:
    cfg = load()
    scraper = Scraper(cfg)
    try:
        results = await scraper.scrape_many(ids, concurrency=concurrency)
    finally:
        await scraper.close()
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(results, fh, ensure_ascii=False, indent=2)
        print(f"wrote {len(results)} records to {out}")
    else:
        print(json.dumps(results, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="javscraper", description=__doc__)
    p.add_argument("ids", nargs="*", help="release ids to scrape (may include suffixes)")
    p.add_argument("--file", help="read ids from a file (one per line)")
    p.add_argument("--concurrency", type=int, default=8)
    p.add_argument("--out", help="write results to this JSON file")
    args = p.parse_args(argv)

    ids = list(args.ids)
    if args.file:
        with open(args.file, "r", encoding="utf-8") as fh:
            ids += [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
    if not ids:
        p.print_help()
        return 1
    asyncio.run(_scrape_ids(ids, args.concurrency, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
