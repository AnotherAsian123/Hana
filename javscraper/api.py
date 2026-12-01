"""FastAPI application — the stable ``v1`` surface the Jellyfin plugin talks to.

Endpoints:
  GET  /health                     -> {"status": "ok", "count": N}
  GET  /v1/releases/{id}           -> full record (or 404)
  GET  /v1/releases/{id}/images    -> image list for a release
  GET  /v1/search?q=...            -> search stored releases
  GET  /v1/ids?raw=...             -> resolve a raw id (with suffixes) to a canonical id
  POST /v1/scrape                  -> {"id": "..."} trigger on-demand scrape
  GET  /images/...                 -> static serving of poster/banner files
"""
from __future__ import annotations

import logging
import os
import re
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from .config import Config, load
from .models import CanonicalId
from .scraper import Scraper
from .versions import find_in_text, normalize

log = logging.getLogger("javscraper.api")
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title="JAV Metadata Scraper", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # LAN service; Jellyfin plugin is a same-host client
    allow_methods=["*"],
    allow_headers=["*"],
)

_state: dict = {}


@app.on_event("startup")
async def _startup() -> None:
    cfg: Config = load()
    _state["cfg"] = cfg
    _state["scraper"] = Scraper(cfg)


@app.on_event("shutdown")
async def _shutdown() -> None:
    s = _state.get("scraper")
    if s is not None:
        await s.close()


def _scraper() -> Scraper:
    return _state["scraper"]


class ScrapeRequest(BaseModel):
    id: str
    providers: Optional[list[str]] = None  # optional override


@app.get("/health")
async def health() -> dict:
    s = _state.get("scraper")
    count = s.db.count() if s else 0
    return {"status": "ok", "count": count}


@app.get("/v1/ids")
async def resolve_id(raw: str = Query(..., description="raw id or filename text")) -> dict:
    found = raw if re.match(r"^[A-Za-z0-9.\-_ ]+$", raw) else find_in_text(raw)
    if not found:
        raise HTTPException(status_code=404, detail="no JAV id found")
    try:
        cid = normalize(found)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    release = _scraper().db.get_release(cid.value)
    return {
        "raw": raw,
        "canonical_id": cid.value,
        "suffixes": list(cid.suffixes),
        "variants": _scraper().db.get_variants(cid.value),
        "known": release is not None,
    }


@app.get("/v1/releases/{release_id}")
async def get_release(release_id: str) -> dict:
    s = _scraper()
    rid = release_id.strip().upper()
    # tolerate a variant suffix in the path: SSNI-672U -> SSNI-672
    try:
        cid = normalize(rid)
        rid = cid.value
    except ValueError:
        pass
    rec = s.db.get_release(rid)
    if rec is None:
        raise HTTPException(status_code=404, detail="not found")
    rec["images"] = s.db.get_images(rid)
    rec["variants"] = s.db.get_variants(rid)
    cfg: Config = _state["cfg"]
    base = cfg.api.images_url_base
    for img in rec["images"]:
        if img.get("path"):
            img["url"] = base + "/" + os.path.basename(img["path"])
    return rec


@app.get("/v1/releases/{release_id}/images")
async def get_images(release_id: str) -> dict:
    s = _scraper()
    rid = release_id.strip().upper()
    try:
        rid = normalize(rid).value
    except ValueError:
        pass
    if s.db.get_release(rid) is None:
        raise HTTPException(status_code=404, detail="not found")
    cfg: Config = _state["cfg"]
    base = cfg.api.images_url_base
    imgs = s.db.get_images(rid)
    for img in imgs:
        if img.get("path"):
            img["url"] = base + "/" + os.path.basename(img["path"])
    return {"id": rid, "images": imgs}


@app.get("/v1/search")
async def search(q: str = Query(..., min_length=1), limit: int = Query(50, le=200)) -> dict:
    results = _scraper().search(q, limit=limit)
    return {"query": q, "results": results}


@app.post("/v1/scrape")
async def scrape(req: ScrapeRequest) -> dict:
    s = _scraper()
    if req.providers:
        # temporarily narrow the provider set for this call
        from .providers import get_provider_class
        original = s._providers
        s._providers = [get_provider_class(p)(s.fetcher) for p in req.providers
                        if get_provider_class(p)]
    try:
        rec = await s.scrape(req.id)
    finally:
        if req.providers:
            s._providers = original
    if rec is None:
        return {"id": req.id, "scraped": False}
    return {"id": req.id, "scraped": True}


@app.get("/images/{filename}")
async def image(filename: str) -> FileResponse:
    cfg: Config = _state["cfg"]
    # prevent path traversal
    safe = os.path.basename(filename)
    path = os.path.join(cfg.images.dir, safe)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="image not found")
    return FileResponse(path)


def create_app(config_path: Optional[str] = None) -> FastAPI:
    """Entry point for uvicorn: ``uvicorn javscraper.api:app``."""
    return app
