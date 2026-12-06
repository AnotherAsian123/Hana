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
  GET  /v1/translate/name?text=         romanize one name, with the model's raw reply
  GET  /v1/debug/{provider}/{id}        run one provider, return its parsed record
  GET  /v1/debug/stashdb?name=          StashDB search results and whether each hit matches
  POST /v1/people/{pid}/aliases         {"add": [...], "remove": [...]} edit a person's names
  GET  /people                          web page to manage actress names
  GET  /v1/stats                        anti-bot tier counters, translation stats, jobs
  GET  /images/{filename}               poster / fanart files
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from pathlib import Path
import re
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

from . import __version__
from .config import Config, load
from .models import has_cjk, tidy_name
from .providers import available_providers, get_provider_class
from .scraper import Scraper
from .people import image_id
from .versions import extract

log = logging.getLogger("hana.api")
logging.basicConfig(level=os.environ.get("HANA_LOG_LEVEL", "INFO").upper(),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")

_state: dict = {"jobs": {}}


async def _backfill_loop(scraper: Scraper, minutes: int) -> None:
    while True:
        await asyncio.sleep(max(1, minutes) * 60)
        try:
            n = await scraper.backfill_pending()
            if n:
                log.info("translation backfill: %d releases updated", n)
            n = await scraper.people.romanize_missing() if scraper.people else 0
            if n:
                log.info("translation backfill: %d people romanized", n)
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
    linked = s.db.release_people(rid)
    if linked:   # people grouped across stage names, with their main names
        from .people import name_key
        rec["people"] = [{"person_id": p["person_id"], "role": p["role"],
                          "name": p.get("name_ja") or p.get("credited") or p.get("name_en"),
                          "name_en": tidy_name(p.get("name_en")), "credited": p.get("credited"),
                          # set when this release used an older/other stage name
                          "credited_as": p.get("credited") if p.get("credited") and
                          name_key(p["credited"]) not in {name_key(p.get("name_ja") or ""),
                                                          name_key(p.get("name_en") or "")} else None,
                          "image_url": _person_image_url(request, p["person_id"])}
                         for p in linked]
    # convenience flat lists for simple clients
    rec["genres_en"] = [g.get("en") or g.get("original") for g in rec.get("genres") or []]
    for p in rec.get("people") or []:    # unlinked credits straight from providers
        p["name_en"] = tidy_name(p.get("name_en"))
    rec["actors_en"] = [p.get("name_en") or p.get("name") for p in rec.get("people") or []
                        if p.get("role", "actor") == "actor"]
    rec["title"] = rec.get("title_en") if rec.get("title_en") and not has_cjk(rec.get("title_en")) \
        else rec.get("title_orig")
    return rec


def _base(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def _person_image_url(request: Request, person_id: str) -> Optional[str]:
    p = _scraper().db.get_person(person_id)
    if not p or not p.get("images"):
        return None
    return f"{_base(request)}/v1/people/{person_id}/images/{image_id(p['images'][0]['url'])}.jpg"


def _person_public(p: dict, request: Request, with_releases: bool = True) -> dict:
    s = _scraper()
    out = dict(p)
    out["name_en"] = tidy_name(p.get("name_en"))
    out["images"] = [dict(i, id=image_id(i["url"]),
                          proxy_url=f"{_base(request)}/v1/people/{p['person_id']}/images/"
                                    f"{image_id(i['url'])}.jpg") for i in p.get("images") or []]
    if s.cfg.people.library_covers:
        base = _images_base(request)
        for row in s.db.solo_posters(p["person_id"], s.cfg.people.library_covers_max):
            if row.get("path") and os.path.exists(row["path"]):
                out["images"].append({
                    "url": row["path"], "source": f"library/{row['release_id']}",
                    "id": f"lib-{row['release_id']}", "width": row.get("width"),
                    "height": row.get("height"),
                    "proxy_url": f"{base}/{os.path.basename(row['path'])}"})
    out["also_known_as"] = [a["name"] for a in p.get("aliases") or [] if not a.get("removed")
                            and a["name"] not in (p.get("name_ja"), p.get("name_en"))]
    if with_releases:
        out["releases"] = s.db.person_releases(p["person_id"])
    return out


class ScrapeRequest(BaseModel):
    id: str
    force: bool = False
    refresh_images: bool = False
    providers: Optional[list[str]] = None


class ScanRequest(BaseModel):
    dir: str
    force: bool = False
    concurrency: int = 2


@app.get("/health")
async def health() -> dict:
    s = _state.get("scraper")
    out = {"status": "ok", "version": __version__, "count": s.db.count() if s else 0}
    if s:   # which optional keys/services this container actually received
        cfg = s.cfg
        out["configured"] = {
            "stashdb": bool(cfg.people.stashdb_api_key),
            "theporndb": bool(cfg.providers.tpdb_token),
            "flaresolverr": bool(cfg.net.flaresolverr_url),
            "dmm_api": bool(cfg.providers.dmm_api_id),
            "llm": cfg.translate.llm_base_url if cfg.translate.enabled else None,
        }
    return out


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


@app.get("/v1/releases/{release_id}/candidates")
async def get_candidates(release_id: str, request: Request) -> dict:
    """Every poster / fanart / sample-shot option for a release, served
    through Hana (``url``) with the current defaults listed first."""
    s = _scraper()
    rid = _rid(release_id)
    rec = s.db.get_release(rid)
    if rec is None:
        raise HTTPException(status_code=404, detail="not found")
    cands = s.db.get_candidates(rid)
    if not cands:   # scraped before candidates existed: collect them once
        await s.scrape(rid, force=True, refresh_images=False)
        cands = s.db.get_candidates(rid)
    base = _base(request)
    out = [{"id": c["cand_id"], "kind": c["kind"], "provider": c.get("provider"),
            "cropped": bool(c.get("crop")), "width": c.get("width"), "height": c.get("height"),
            "source_url": c["url"], "url": f"{base}/v1/candidates/{c['cand_id']}.jpg"}
           for c in cands]
    current = _public(rec, request)["images"]
    return {"id": rid, "current": current, "candidates": out}


@app.get("/v1/candidates/{cand_id}.jpg")
async def candidate_image(cand_id: int) -> Response:
    s = _scraper()
    cand = s.db.get_candidate(cand_id)
    if cand is None:
        raise HTTPException(status_code=404, detail="no such candidate")
    data = await s.images.candidate_bytes(cand)
    if data is None:
        raise HTTPException(status_code=502, detail="source image unavailable")
    return Response(content=data, media_type="image/jpeg",
                    headers={"Cache-Control": "public, max-age=604800"})


class SelectRequest(BaseModel):
    candidate_id: int


@app.post("/v1/releases/{release_id}/images/select")
async def select_image(release_id: str, req: SelectRequest, request: Request) -> dict:
    """Make a candidate the default poster/fanart (survives re-scrapes and
    Jellyfin "replace existing images" refreshes)."""
    s = _scraper()
    rid = _rid(release_id)
    imgs = await s.images.select(rid, req.candidate_id)
    if imgs is None:
        raise HTTPException(status_code=404, detail="candidate not found for this release")
    rec = s.db.get_release(rid)
    return _public(rec, request)


# ---- people ---------------------------------------------------------------

@app.get("/v1/people")
async def find_people(request: Request, name: Optional[str] = None, q: Optional[str] = None,
                      limit: int = Query(20, le=100)) -> dict:
    """``name``: exact lookup by any alias / romanization; ``q``: search."""
    s = _scraper()
    from .people import name_key
    ids: list[str] = []
    if name:
        pid = s.db.person_by_key(name_key(name) or "")
        if pid is None:      # a romanized display name (main name) is not a key
            ids = [i for i in s.db.search_people(name, limit)
                   if ((s.db.get_person(i) or {}).get("name_en") or "").lower() == name.lower()][:1]
        else:
            ids = [pid]
    elif q:
        ids = s.db.search_people(q, limit)
    return {"results": [_person_public(p, request, with_releases=False)
                        for p in (s.db.get_person(i) for i in ids) if p]}


@app.get("/v1/people/{person_id}")
async def get_person(person_id: str, request: Request) -> dict:
    p = _scraper().db.get_person(person_id)
    if p is None:
        raise HTTPException(status_code=404, detail="not found")
    return _person_public(p, request)


@app.get("/v1/people/{person_id}/images/{img}.jpg")
async def person_image(person_id: str, img: str) -> Response:
    s = _scraper()
    p = s.db.get_person(person_id)
    match = next((i for i in (p or {}).get("images") or [] if image_id(i["url"]) == img), None)
    if match is None:
        raise HTTPException(status_code=404, detail="not found")
    data = await s.images.person_image_bytes(person_id, match)
    if data is None:
        raise HTTPException(status_code=502, detail="source image unavailable")
    return Response(content=data, media_type="image/jpeg",
                    headers={"Cache-Control": "public, max-age=604800"})


class PrimaryRequest(BaseModel):
    name_ja: Optional[str] = None
    name_en: Optional[str] = None


def _retitle_later(background: BackgroundTasks, s, person_id: str) -> None:
    """Her name changed: redo her films' English titles/plots so they spell
    it the same way (cheap - only text containing her name is re-sent)."""
    async def run():
        for r in s.db.person_releases(person_id):
            try:
                await s.retranslate(r["release_id"])
            except Exception:
                log.exception("retitle %s", r["release_id"])
    background.add_task(run)


@app.post("/v1/people/{person_id}/primary")
async def set_primary(person_id: str, req: PrimaryRequest, request: Request,
                      background: BackgroundTasks) -> dict:
    s = _scraper()
    if s.people is None:
        raise HTTPException(status_code=400, detail="people disabled")
    p = s.people.set_primary(person_id, req.name_ja, req.name_en)
    if p is None:
        raise HTTPException(status_code=404, detail="not found")
    _retitle_later(background, s, person_id)
    return _person_public(p, request)


class AliasRequest(BaseModel):
    add: list[str] = []
    remove: list[str] = []


@app.post("/v1/people/{person_id}/aliases")
async def edit_aliases(person_id: str, req: AliasRequest, request: Request,
                       background: BackgroundTasks) -> dict:
    """Add or remove names. A name already used by another person comes back
    under ``conflicts`` (merge the two instead)."""
    s = _scraper()
    if s.people is None:
        raise HTTPException(status_code=400, detail="people disabled")
    p, conflicts = await s.people.edit_aliases(person_id, req.add, req.remove)
    if p is None:
        raise HTTPException(status_code=404, detail="not found")
    if any("error" in c for c in conflicts):
        raise HTTPException(status_code=400, detail=conflicts[0]["error"])
    _retitle_later(background, s, person_id)
    return {**_person_public(p, request), "conflicts": conflicts}


@app.get("/people", response_class=HTMLResponse, include_in_schema=False)
async def people_page() -> HTMLResponse:
    """Small page to fix actress names: aliases, main name, merges."""
    return HTMLResponse(_PEOPLE_PAGE.read_text(encoding="utf-8"))


_PEOPLE_PAGE = Path(__file__).with_name("people.html")


class MergeRequest(BaseModel):
    ids: list[str]
    primary: Optional[str] = None


@app.post("/v1/people/merge")
async def merge_people(req: MergeRequest, request: Request, background: BackgroundTasks) -> dict:
    s = _scraper()
    if s.people is None:
        raise HTTPException(status_code=400, detail="people disabled")
    p = s.people.merge(req.ids, req.primary)
    if p is None:
        raise HTTPException(status_code=404, detail="no such people")
    _retitle_later(background, s, p["person_id"])
    return _person_public(p, request)


class MaintenanceRequest(BaseModel):
    retranslate: bool = False       # re-apply translation + genre renames to all releases
    refresh_people: bool = False    # redo every photo/alias lookup for all people
    romanize_names: bool = False    # retry English names for people still shown in Japanese


@app.post("/v1/maintenance")
async def maintenance(req: MaintenanceRequest, background: BackgroundTasks) -> dict:
    """Library-wide jobs without re-scraping providers. Progress: /v1/stats."""
    s = _scraper()
    started = []
    if req.retranslate:
        job = _state["jobs"]["retranslate"] = {"running": True}

        async def run_rt():
            await s.retranslate_all(job)
            job["running"] = False
        background.add_task(run_rt)
        started.append("retranslate")
    if req.refresh_people and s.people is not None:
        pjob = _state["jobs"]["refresh_people"] = {"running": True}

        async def run_pp():
            await s.people.refresh_all(pjob)
            pjob["running"] = False
        background.add_task(run_pp)
        started.append("refresh_people")
    if req.romanize_names and s.people is not None:
        njob = _state["jobs"]["romanize_names"] = {"running": True}

        async def run_rn():
            njob["romanized"] = await s.people.romanize_missing(limit=100000)
            njob["still_japanese"] = len(s.db.people_without_english(100000))
            njob["running"] = False
        background.add_task(run_rn)
        started.append("romanize_names")
    return {"started": started}


@app.post("/v1/people/{person_id}/refresh")
async def refresh_person(person_id: str, request: Request) -> dict:
    """Re-run ThePornDB / gfriends lookups for one person."""
    s = _scraper()
    if s.people is None:
        raise HTTPException(status_code=400, detail="people disabled")
    p = await s.people.enrich(person_id, force=True)
    if p is None:
        raise HTTPException(status_code=404, detail="not found")
    return _person_public(p, request)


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
    rec = await s.scrape(req.id, force=req.force, providers=req.providers,
                         refresh_images=req.refresh_images)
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


@app.get("/v1/translate/name")
async def translate_name(text: str = Query(..., min_length=1)) -> dict:
    """Romanize one name and show the model's raw reply (diagnostics)."""
    tr = _scraper().translator
    out = await tr.translate(text, "ja", "name")
    return {"input": text, "romanized": out, "last_reply": tr.last_reply}


@app.get("/v1/debug/stashdb")
async def debug_stashdb(name: Optional[str] = None, person_id: Optional[str] = None) -> dict:
    """What StashDB returns for a name (or for each search term of a known
    person) and whether Hana accepts each hit."""
    s = _scraper()
    if s.people is None:
        raise HTTPException(status_code=400, detail="people disabled")
    if not s.cfg.people.stashdb_api_key:
        return {"error": "HANA_STASHDB_API_KEY is not set in this container"}
    person = s.db.get_person(person_id) if person_id else None
    if person_id and person is None:
        raise HTTPException(status_code=404, detail="no such person")
    if person is None and name:
        pids = s.db.search_people(name, 1)
        person = s.db.get_person(pids[0]) if pids else None
    terms = s.people._stash_terms(person) if person else [name] if name else []
    if not terms:
        raise HTTPException(status_code=400, detail="give ?name= or ?person_id=")
    out = []
    for t in terms:
        res = await s.people.stashdb_search(t)
        out.append({"term": t, "status": res["status"], "error": res["error"], "hits": [
            {"name": h.get("name"), "aliases": h.get("aliases"), "country": h.get("country"),
             "disambiguation": h.get("disambiguation"), "photos": len(h.get("images") or []),
             "match": s.people._stash_match(person, h) if person else None}
            for h in res["hits"]]})
    return {"person": {k: person.get(k) for k in ("person_id", "name_ja", "name_en")} if person else None,
            "searches": out}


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
    log_q = s.fetcher.diag_log.setdefault(provider, __import__("collections").deque(maxlen=12))
    before = len(log_q) and log_q[-1]
    r = await p.fetch(cid)
    rec = r.record
    pages = list(log_q)
    if before:
        pages = pages[pages.index(before) + 1:] if before in pages else pages
    return {"provider": provider, "id": cid.value, "suffixes": list(cid.suffixes),
            "verdict": r.verdict.value, "tier": r.tier, "error": r.error,
            # every page fetched for this lookup, per ladder tier:
            # status, final URL, page title, which challenge sign matched
            "pages": pages,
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
        os.environ["HANA_CONFIG"] = config_path
    return app
