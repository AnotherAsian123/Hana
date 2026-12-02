"""Command line interface.

    python -m javscraper scrape SSNI-672 "SSNI-672-4K.mp4" [--force]
    python -m javscraper batch ids.txt [--concurrency 2]
    python -m javscraper scan /media/jav            # every id under a folder
    python -m javscraper retranslate [ID ...]       # default: all pending
    python -m javscraper translate-test             # check LocalAI + model
    python -m javscraper parse "hhd800.com@SSNI-672-U.mp4"
    python -m javscraper serve [--port 8090]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from .config import load
from .scraper import Scraper
from .versions import extract


def _dump(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


async def _with_scraper(fn):
    s = Scraper(load())
    try:
        return await fn(s)
    finally:
        await s.close()


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="javscraper", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")
    a = sub.add_parser("scrape"); a.add_argument("ids", nargs="+"); a.add_argument("--force", action="store_true")
    b = sub.add_parser("batch"); b.add_argument("file"); b.add_argument("--concurrency", type=int, default=2)
    b.add_argument("--force", action="store_true")
    c = sub.add_parser("scan"); c.add_argument("dir"); c.add_argument("--concurrency", type=int, default=2)
    c.add_argument("--force", action="store_true"); c.add_argument("--dry-run", action="store_true")
    r = sub.add_parser("retranslate"); r.add_argument("ids", nargs="*")
    sub.add_parser("translate-test")
    pa = sub.add_parser("parse"); pa.add_argument("text", nargs="+")
    sv = sub.add_parser("serve"); sv.add_argument("--host", default=None); sv.add_argument("--port", type=int, default=None)
    args = p.parse_args(argv)

    if args.cmd == "parse":
        for t in args.text:
            cid = extract(t)
            _dump({"text": t, "id": cid.value if cid else None,
                   "suffixes": list(cid.suffixes) if cid else [], "part": cid.part if cid else None})
        return 0
    if args.cmd == "serve":
        import uvicorn
        cfg = load()
        uvicorn.run("javscraper.api:app", host=args.host or cfg.api.host, port=args.port or cfg.api.port)
        return 0
    if args.cmd == "scrape":
        _dump(asyncio.run(_with_scraper(lambda s: s.scrape_many(args.ids, 2, force=args.force))))
        return 0
    if args.cmd == "batch":
        with open(args.file, encoding="utf-8") as fh:
            ids = [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
        out = asyncio.run(_with_scraper(lambda s: s.scrape_many(ids, args.concurrency, force=args.force)))
        print(f"scraped {len(out)}/{len(ids)}")
        return 0
    if args.cmd == "scan":
        ids = Scraper.scan_dir(args.dir)
        print(f"found {len(ids)} ids under {args.dir}")
        if args.dry_run:
            print("\n".join(ids))
            return 0
        out = asyncio.run(_with_scraper(lambda s: s.scrape_many(ids, args.concurrency, force=args.force)))
        print(f"scraped {len(out)}/{len(ids)}")
        return 0
    if args.cmd == "retranslate":
        async def go(s):
            if args.ids:
                return [await s.retranslate(extract(i).value if extract(i) else i) for i in args.ids]
            return await s.backfill_pending(limit=100000)
        _dump(asyncio.run(_with_scraper(go)))
        return 0
    if args.cmd == "translate-test":
        _dump(asyncio.run(_with_scraper(lambda s: s.translator.health())))
        return 0
    p.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
