"""FastAPI application — the stable ``v1`` surface the Jellyfin plugin uses.

  GET  /health                          liveness + release count
  GET  /v1/ids?raw=...                  resolve filename text -> id + suffixes
  GET  /v1/releases/{id}[?scrape=1]     stored record (optionally scrape if missing)
  GET  /v1/releases/{id}/images         image list
  GET  /v1/search?q=...                 search stored releases
  POST /v1/scrape                       {"id": "...", "force": false, "providers": [...]}
  POST /v1/scan                         {"dir": "/library", "force": false} background batch
  POST /v1/releases/{id}/retranslate    re-run translation from stored data
  GET  /v1/translate/health             LocalAI reachability, model, sample translation
  GET  /v1/debug/{provider}/{id}        run one provider, return its parsed record
  GET  /v1/stats                        anti-bot tier counters, translation stats, jobs
  GET  /images/{filename}               poster / fanart files
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import __version__
from .config import Config, load
from .models import has_cjk
from .providers import available_providers, get_provider_class
from .scraper import Scraper
from .versions import extract

log = logging.getLogger("javscraper.api")
logging.basicConfig(level=os.environ.get("JAVSCRAPER_LOG_LEVEL", "INFO").upper(),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")

_state: dict = {"jobs": {}}


async def _backfill_loop(scraper: Scraper, minutes: int) -> None:
    while True:
        await asyncio.sleep(max(1, minutes) * 60)
        try:
            n = await scraper.backfill_pending()
            if n:
                log.info("translation backfill: %d releases updated", n)
        except Exception as exc:  # pragma: no cover
            log.warning("translation backfill failed: %s", exc)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    cfg: Config = load()
    scraper = Scraper(cfg)
    _state.update(cfg=cfg, scraper=scraper)
    log.info("Hana %s | providers=%s | proxy=%s | LLM=%s (%s)", __version__,
             cfg.providers.enabled, cfg.net.proxy or "none (direct / container network)",
             cfg.translate.llm_base_url if cfg.translate.enabled else "disabled",
             cfg.translate.llm_model)
    task = None
    if cfg.translate.enabled and cfg.translate.backfill_interval > 0:
        task = asyncio.create_task(_backfill_loop(scraper, cfg.translate.backfill_interval))
    try:
        yield
    finally:
        if task:
            task.cancel()
        await scraper.close()


app = FastAPI(title="Hana — JAV metadata", version=__version__, lifespan=lifespan)


def _scraper() -> Scraper:
    return _state["scraper"]


def _images_base(request: Request) -> str:
    cfg: Config = _state["cfg"]
    if cfg.api.images_url_base:
        return cfg.api.images_url_base.rstrip("/")
    return str(request.base_url).rstrip("/") + "/images"


def _public(rec: dict, request: Request) -> dict:
    """Stored record + images (with URLs) + variants, in the v1 shape."""
    s = _scraper()
    rid = rec["id"]
    base = _images_base(request)
    imgs = s.db.get_images(rid)
    for img in imgs:
        if img.get("path"):
            img["url"] = f"{base}/{os.path.basename(img['path'])}"
    rec["images"] = imgs
    rec["variants"] = s.db.get_variants(rid)
    # convenience flat lists for simple clients
    rec["genres_en"] = [g.get("en") or g.get("original") for g in rec.get("genres") or []]
    rec["actors_en"] = [p.get("name_en") or p.get("name") for p in rec.get("people") or []
                        if p.get("role", "actor") == "actor"]
    rec["title"] = rec.get("title_en") if rec.get("title_en") and not has_cjk(rec.get("title_en")) \
        else rec.get("title_orig")
    return rec


class ScrapeRequest(BaseModel):
    id: str
    force: bool = False
    providers: Optional[list[str]] = None


class ScanRequest(BaseModel):
    dir: str
    force: bool = False
    concurrency: int = 2


@app.get("/health")
async def health() -> dict:
    s = _state.get("scraper")
    return {"status": "ok", "version": __version__, "count": s.db.count() if s else 0}


@app.get("/v1/ids")
async def resolve_id(raw: str = Query(..., description="raw id or filename text")) -> dict:
    cid = extract(raw)
    if cid is None:
        raise HTTPException(status_code=404, detail="no JAV id found")
    s = _scraper()
    return {
        "raw": raw,
        "canonical_id": cid.value,
        "suffixes": list(cid.suffixes),
        "part": cid.part,
        "variants": s.db.get_variants(cid.value),
        "known": s.db.get_release(cid.value) is not None,
    }


def _rid(release_id: str) -> str:
    cid = extract(release_id)
    return cid.value if cid else release_id.strip().upper()


@app.get("/v1/releases/{release_id}")
async def get_release(release_id: str, request: Request,
                      scrape: bool = Query(False, description="scrape now if unknown")) -> dict:
    s = _scraper()
    rid = _rid(release_id)
    rec = s.db.get_release(rid)
    if rec is None and scrape:
        rec = await s.scrape(release_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="not found")
    return _public(rec, request)


@app.get("/v1/releases/{release_id}/images")
async def get_images(release_id: str, request: Request) -> dict:
    s = _scraper()
    rid = _rid(release_id)
    rec = s.db.get_release(rid)
    if rec is None:
        raise HTTPException(status_code=404, detail="not found")
    return {"id": rid, "images": _public(rec, request)["images"]}


@app.post("/v1/releases/{release_id}/retranslate")
async def retranslate(release_id: str, request: Request) -> dict:
    rec = await _scraper().retranslate(_rid(release_id))
    if rec is None:
        raise HTTPException(status_code=404, detail="not found")
    return _public(rec, request)


@app.get("/v1/search")
async def search(request: Request, q: str = Query(..., min_length=1),
                 limit: int = Query(50, le=200)) -> dict:
    return {"query": q, "results": [_public(r, request) for r in _scraper().search(q, limit=limit)]}


@app.post("/v1/scrape")
async def scrape(req: ScrapeRequest, request: Request) -> dict:
    s = _scraper()
    if req.providers:
        unknown = [p for p in req.providers if get_provider_class(p) is None]
        if unknown:
            raise HTTPException(status_code=400, detail=f"unknown providers: {unknown}")
    rec = await s.scrape(req.id, force=req.force, providers=req.providers)
    cid = extract(req.id)
    attempts = s.last_results.get(cid.value) if cid else None
    if rec is None:
        return {"id": req.id, "scraped": False, "providers": attempts}
    return {"id": rec["id"], "scraped": True, "providers": attempts,
            "release": _public(rec, request)}


@app.post("/v1/scan")
async def scan(req: ScanRequest, background: BackgroundTasks) -> dict:
    if not os.path.isdir(req.dir):
        raise HTTPException(status_code=400, detail=f"not a directory inside the container: {req.dir}")
    s = _scraper()
    ids = s.scan_dir(req.dir)
    todo = ids if req.force else [i for i in ids if s.db.get_release(i) is None]
    job = {"dir": req.dir, "found": len(ids), "queued": len(todo), "done": 0, "running": True}
    _state["jobs"][req.dir] = job

    async def run():
        sem = asyncio.Semaphore(max(1, req.concurrency))

        async def one(i):
            async with sem:
                try:
                    await s.scrape(i, force=req.force)
                finally:
                    job["done"] += 1

        await asyncio.gather(*(one(i) for i in todo))
        job["running"] = False

    background.add_task(run)
    return job


@app.get("/v1/translate/health")
async def translate_health() -> dict:
    return await _scraper().translator.health()


@app.get("/v1/debug/{provider}/{release_id}")
async def debug_provider(provider: str, release_id: str) -> dict:
    """Run a single provider and show exactly what it parsed (or why not).
    Use this after a VPN/server change or when a site changes its layout."""
    cls = get_provider_class(provider)
    if cls is None:
        raise HTTPException(status_code=404, detail=f"providers: {available_providers()}")
    cid = extract(release_id)
    if cid is None:
        raise HTTPException(status_code=400, detail="no id")
    s = _scraper()
    p = cls(s.fetcher, s.cfg.providers)
    r = await p.fetch(cid)
    rec = r.record
    return {"provider": provider, "id": cid.value, "suffixes": list(cid.suffixes),
            "verdict": r.verdict.value, "tier": r.tier, "error": r.error,
            "record": None if rec is None else {
                k: v for k, v in rec.__dict__.items() if k != "raw"},
            "raw": None if rec is None else rec.raw}


@app.get("/v1/stats")
async def stats() -> dict:
    s = _scraper()
    return {"tiers": s.fetcher.tier_log, "translation": s.translator.stats,
            "pending_translation": len(s.db.pending_ids(10000)),
            "releases": s.db.count(), "jobs": _state["jobs"]}


_SAFE_FILE = re.compile(r"^[A-Za-z0-9._-]+$")


@app.get("/images/{filename}")
async def image(filename: str) -> FileResponse:
    cfg: Config = _state["cfg"]
    safe = os.path.basename(filename)
    if not _SAFE_FILE.match(safe):
        raise HTTPException(status_code=400, detail="bad file name")
    path = os.path.join(cfg.images.dir, safe)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="image not found")
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "public, max-age=604800"})


def create_app(config_path: Optional[str] = None) -> FastAPI:
    if config_path:
        os.environ["JAVSCRAPER_CONFIG"] = config_path
    return app
