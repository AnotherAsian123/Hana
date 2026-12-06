"""Core orchestration: scrape -> merge -> images -> translate -> persist.

A :class:`Scraper` owns the HTTP client, the anti-bot fetcher, the image
store, the translator and the database.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Iterable, Optional

from .antibot import Fetcher
from .config import Config
from .db import Database
from .httpclient import HttpClient
from .images import ImageStore
from .merge import merge_results
from .models import CanonicalId, ProviderResult, RawRecord, Verdict, has_cjk, tidy_name
from .people import PeopleService, name_key, split_aliases
from .romaji import fix_cast_names
from .providers import get_provider_class
from .translate import Translator
from .versions import extract, suffix_label

log = logging.getLogger("hana")


class Scraper:
    def __init__(self, cfg: Config, db: Optional[Database] = None):
        self.cfg = cfg
        self.db = db or Database(cfg.storage)
        self.http = HttpClient(cfg.net)
        self.fetcher = Fetcher(self.http, cfg.net, cfg.browser,
                               use_browser=cfg.providers.use_browser)
        self.images = ImageStore(self.fetcher, self.db, cfg.images)
        self.translator = Translator(cfg.translate, self.db, root_cfg=cfg)
        self.people = PeopleService(cfg, self.db, self.http, self.translator) \
            if cfg.people.enabled else None
        self._providers = self._build(cfg.providers.enabled)
        self._locks: dict[str, asyncio.Lock] = {}
        self.last_results: dict[str, list[dict]] = {}

    def _build(self, names: Iterable[str]) -> list:
        out = []
        for name in names:
            cls = get_provider_class(name)
            if cls is None:
                log.warning("unknown provider %r skipped", name)
                continue
            out.append(cls(self.fetcher, self.cfg.providers))
        return out

    async def close(self) -> None:
        await self.translator.aclose()
        await self.fetcher.aclose()

    # ---- single id ----------------------------------------------------

    async def scrape(self, raw_id: str, *, force: bool = False,
                     providers: Optional[list[str]] = None,
                     refresh_images: bool = False) -> Optional[dict]:
        """Scrape one id (suffixes / filename noise allowed), merge,
        download artwork, translate, persist; return the stored record."""
        cid = extract(raw_id or "")
        if cid is None:
            log.warning("unparseable id %r", raw_id)
            return None
        for suffix in cid.suffixes:
            self.db.add_variant(cid.value, suffix, label=suffix_label(suffix),
                                source_id=(raw_id or "").strip()[:200], provider="request")

        lock = self._locks.setdefault(cid.value, asyncio.Lock())
        async with lock:
            if not force:
                existing = self.db.get_release(cid.value)
                if existing is not None:
                    return existing
            return await self._scrape_locked(cid, providers, refresh_images)

    async def _scrape_locked(self, cid: CanonicalId, providers: Optional[list[str]],
                             refresh_images: bool) -> Optional[dict]:
        provs = self._build(providers) if providers else self._providers

        async def run(p) -> ProviderResult:
            try:
                return await p.fetch(cid)
            except Exception as exc:
                log.warning("provider %s failed for %s: %s", p.name, cid.value, exc)
                return ProviderResult(verdict=Verdict.ERROR, canonical_id=cid.value, error=str(exc))

        results = await asyncio.gather(*(run(p) for p in provs))
        self.last_results[cid.value] = [
            {"provider": p.name, "verdict": r.verdict.value, "tier": r.tier, "error": r.error}
            for p, r in zip(provs, results)]
        for p, r in zip(provs, results):
            log.info("%s %-10s %s%s", cid.value, p.name, r.verdict.value,
                     f" ({r.error})" if r.error and not r.ok else "")
            if r.record is not None and r.record.raw is not None:
                self.db.store_raw(cid.value, r.record.provider, r.verdict.value, r.record.raw)

        merged, prov = merge_results(results)
        if merged is None:
            return None
        merged.canonical_id = cid.value

        _split_people(merged)
        try:
            # existing default poster/fanart are kept unless explicitly
            # refreshed (they may be the user's own choice)
            await self.images.store(merged, force=refresh_images)
        except Exception as exc:  # artwork must never sink the metadata
            log.warning("image stage failed for %s: %s", cid.value, exc)

        extra = await self.translate_record(merged)
        self.db.upsert_release(merged, prov, extra=extra)
        await self._resolve_people(cid.value, merged.people)
        return self.db.get_release(cid.value)

    async def _resolve_people(self, release_id: str, people: list[dict]) -> None:
        if self.people is None or not people:
            return
        try:
            await self.people.resolve_release(release_id, people)
        except Exception as exc:  # never lose a release over people linking
            log.warning("people resolution failed for %s: %s", release_id, exc)

    # ---- translation --------------------------------------------------

    async def translate_record(self, merged: RawRecord) -> dict:
        """Fill English fields on ``merged`` (genres/people in place) and
        return the extra columns to store. ``pending`` is set when something
        could not be translated yet (LocalAI down) so the backfill retries."""
        tr = self.translator
        tcfg = self.cfg.translate
        extra: dict = {}
        pending = False
        en_raw = {}
        for praw in (merged.raw or {}).values():
            if isinstance(praw, dict) and isinstance(praw.get("en"), dict):
                for k, v in praw["en"].items():
                    en_raw.setdefault(k, v)

        # genres
        need = [g["original"] for g in merged.genres
                if g.get("original") and not (g.get("en") and not has_cjk(g["en"]))]
        mapping = await tr.translate_genres(need) if need else {}
        for g in merged.genres:
            if g.get("en") and not has_cjk(g["en"]):
                continue
            en = mapping.get(g.get("original", ""))
            if en:
                g["en"] = en
            elif has_cjk(g.get("original")):
                pending = True
        for g in merged.genres:   # same genre, same name ("Blow" -> "Blowjob")
            if g.get("en"):
                g["en"] = tr.normalize_genre(g["en"])
        merged.genres = _dedupe_genres(merged.genres, tcfg.genre_blocklist)

        # people
        if tcfg.names:
            for p in merged.people:
                if not has_cjk(p.get("name")):
                    if not p.get("name_en"):
                        p["name_en"] = p.get("name")
                    continue
                # always romanize the Japanese name ourselves: it is the
                # cross-check for provider English names (JavBus /en/ gave
                # 本庄鈴 as "Honjo Nakatani Rin") and groups credits in a release
                en = await tr.translate(p["name"], "ja", "name", hint=p.get("reading"))
                if en:
                    p["romaji_llm"] = en
                if p.get("name_en") and not has_cjk(p["name_en"]) and not p.get("name_en_llm"):
                    continue
                if en:
                    p["name_en"] = en
                    p["name_en_llm"] = True
                else:
                    pending = True
        merged.people = _dedupe_people(merged.people)

        # cast names as Hana shows them: the translator keeps them verbatim,
        # and provider English titles get misspellings corrected
        cast = self._cast_names(merged.people)
        glossary = [en for _, en in cast]

        def with_names(ja: str) -> str:
            for name_ja, en in cast:
                if name_ja and en and len(name_ja) >= 2:
                    ja = ja.replace(name_ja, f" {en} ")
            return re.sub(r" {2,}", " ", ja).strip()

        # title / overview
        if tcfg.titles:
            if merged.title_en and not has_cjk(merged.title_en):
                extra["title_en"] = merged.title_en
            elif merged.title_original:
                en = await tr.translate(with_names(merged.title_original), merged.title_lang or "ja", "title")
                if en:
                    extra["title_en"] = en
                elif has_cjk(merged.title_original):
                    pending = True
        if tcfg.overviews and merged.overview_original and not (
                merged.overview_en and not has_cjk(merged.overview_en)):
            en = await tr.translate(with_names(merged.overview_original), "ja", "overview")
            if en:
                extra["overview_en"] = en
            elif has_cjk(merged.overview_original):
                pending = True

        # studio / label / series
        for attr, col in (("studio_original", "studio_label"), ("label", "label_en"),
                          ("series", "series_en")):
            val = getattr(merged, attr)
            if not val:
                continue
            if en_raw.get(attr):
                extra[col] = en_raw[attr]
            elif not has_cjk(val):
                extra[col] = val
            elif tcfg.studios:
                en = await tr.translate(val, "ja", "studio")
                if en:
                    extra[col] = en
                else:
                    pending = True

        for col in ("title_en", "overview_en"):
            if extra.get(col):
                extra[col] = fix_cast_names(extra[col], glossary)
        extra["pending"] = bool(pending and tr.llm_enabled)
        return extra

    def _cast_names(self, people: list[dict]) -> list[tuple[Optional[str], str]]:
        """(Japanese credit, English name Hana shows) for each actor. A known
        person's chosen main name wins over this release's romanization."""
        out = []
        for p in people:
            if (p.get("role") or "actor") != "actor":
                continue
            ja = p.get("name") if has_cjk(p.get("name")) else None
            en = p.get("name_en") if p.get("name_en") and not has_cjk(p.get("name_en")) else None
            key = name_key(p.get("name") or "")
            pid = self.db.person_by_key(key) if key else None
            known = (self.db.get_person(pid) or {}).get("name_en") if pid else None
            en = tidy_name(known or en)
            if en and not has_cjk(en):
                out.append((ja, en))
        return out

    async def retranslate(self, release_id: str) -> Optional[dict]:
        """Re-run translation for a stored release from its raw provider
        records (no network to providers)."""
        rec = self.db.get_release(release_id)
        if rec is None:
            return None
        merged = RawRecord(provider="db", canonical_id=release_id,
                           title_original=rec.get("title_orig"),
                           title_lang=rec.get("title_lang"),
                           title_en=None if has_cjk(rec.get("title_en")) else rec.get("title_en"),
                           studio_original=rec.get("studio_orig"), label=rec.get("label"),
                           series=rec.get("series"), overview_original=rec.get("overview_orig"),
                           overview_en=None if has_cjk(rec.get("overview_en")) else rec.get("overview_en"))
        merged.genres = rec.get("genres") or []
        merged.people = rec.get("people") or []
        merged.raw = self.db.get_raw(release_id)
        _split_people(merged)
        extra = await self.translate_record(merged)
        self.db.update_fields(
            release_id,
            title_en=extra.get("title_en") or rec.get("title_en"),
            overview_en=extra.get("overview_en") or rec.get("overview_en"),
            studio_label=extra.get("studio_label") or rec.get("studio_label"),
            label_en=extra.get("label_en") or rec.get("label_en"),
            series_en=extra.get("series_en") or rec.get("series_en"),
            genres_json=json.dumps(merged.genres, ensure_ascii=False),
            people_json=json.dumps(merged.people, ensure_ascii=False),
            pending=1 if extra.get("pending") else 0)
        await self._resolve_people(release_id, merged.people)
        return self.db.get_release(release_id)

    async def retranslate_all(self, progress: Optional[dict] = None) -> int:
        """Re-run translation/genre normalization/people linking for every
        stored release (no provider requests; LLM results are cached)."""
        ids = self.db.all_release_ids()
        if progress is not None:
            progress.update(total=len(ids), done=0)
        for rid in ids:
            try:
                await self.retranslate(rid)
            except Exception as exc:  # pragma: no cover
                log.warning("retranslate failed for %s: %s", rid, exc)
            if progress is not None:
                progress["done"] += 1
        return len(ids)

    async def backfill_pending(self, limit: int = 50) -> int:
        n = 0
        for rid in self.db.pending_ids(limit):
            try:
                await self.retranslate(rid)
                n += 1
            except Exception as exc:  # pragma: no cover
                log.warning("backfill failed for %s: %s", rid, exc)
        return n

    # ---- batch --------------------------------------------------------

    async def scrape_many(self, raw_ids: Iterable[str], concurrency: int = 4,
                          force: bool = False) -> list[dict]:
        sem = asyncio.Semaphore(max(1, concurrency))
        out: list[dict] = []

        async def worker(raw_id: str):
            async with sem:
                try:
                    rec = await self.scrape(raw_id, force=force)
                except Exception as exc:
                    log.warning("scrape failed for %s: %s", raw_id, exc)
                    return
                if rec is not None:
                    out.append(rec)

        await asyncio.gather(*(worker(i) for i in raw_ids))
        return out

    @staticmethod
    def scan_dir(root: str, exts=(".mp4", ".mkv", ".avi", ".wmv", ".mov", ".ts",
                                  ".m2ts", ".m4v", ".iso", ".strm")) -> list[str]:
        """Every distinct base id found under ``root`` (by file name)."""
        seen: dict[str, str] = {}
        for dirpath, _dirs, files in os.walk(root):
            for f in files:
                if f.lower().endswith(exts):
                    cid = extract(os.path.join(dirpath, f))
                    if cid and cid.value not in seen:
                        seen[cid.value] = f
        return sorted(seen)

    # ---- queries ------------------------------------------------------

    def search(self, text: str, limit: int = 50) -> list[dict]:
        return [r for r in (self.db.get_release(i) for i in self.db.search(text, limit)) if r]


def _split_people(merged: RawRecord) -> None:
    """``本庄鈴（中谷凛）`` -> name ``本庄鈴`` + alias ``中谷凛`` *before*
    translation, so the LLM romanizes one name rather than a mashup."""
    for p in merged.people:
        name, aliases = split_aliases(p.get("name") or "")
        if name:
            p["name"] = name
        if aliases:
            p["aliases"] = list(dict.fromkeys([*(p.get("aliases") or []), *aliases]))
        if p.get("name_en"):
            en, en_aliases = split_aliases(p["name_en"])
            p["name_en"] = en or p["name_en"]
            if en_aliases:
                p["aliases_en"] = list(dict.fromkeys([*(p.get("aliases_en") or []), *en_aliases]))


def _dedupe_genres(genres: list[dict], blocklist: list[str]) -> list[dict]:
    block = {b.strip().lower() for b in blocklist or []}
    out, seen = [], set()
    for g in genres:
        key = (g.get("en") or g.get("original") or "").strip().lower()
        if not key or key in seen or key in block:
            continue
        seen.add(key)
        g.pop("_slug", None)
        out.append(g)
    return out


def _dedupe_people(people: list[dict]) -> list[dict]:
    out: list[dict] = []
    index: dict[tuple, int] = {}
    for p in people:
        key = (p.get("role", "actor"), (p.get("name_en") or p.get("name") or "").strip().lower())
        if not key[1]:
            continue
        p.pop("_slug", None)
        if key in index:
            cur = out[index[key]]
            # prefer the Japanese original as "name" when one side has it
            if has_cjk(p.get("name")) and not has_cjk(cur.get("name")):
                cur["name"] = p["name"]
            # a provider-supplied English name beats an LLM romanization
            if cur.get("name_en_llm") and p.get("name_en") and not p.get("name_en_llm"):
                cur["name_en"] = p["name_en"]
                cur.pop("name_en_llm", None)
            for k in ("aliases", "aliases_en", "tpdb_aliases"):
                if p.get(k):
                    cur[k] = list(dict.fromkeys([*(cur.get(k) or []), *p[k]]))
            for k, v in p.items():
                cur.setdefault(k, v)
            continue
        index[key] = len(out)
        out.append(p)
    return out
