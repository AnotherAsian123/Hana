"""Core orchestration: scrape one or many IDs, merge, translate, persist.

This is the heart of the scraper. A :class:`Scraper` owns the HTTP client, the
anti-bot fetcher, the image store, the translator and the database, and exposes
:meth:`scrape` (one id) and :meth:`scrape_many` (a batch with bounded
concurrency).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Iterable, Optional

from .antibot import Fetcher
from .config import Config
from .db import Database
from .httpclient import HttpClient
from .images import ImageStore
from .merge import merge_results
from .models import CanonicalId, ProviderResult, Verdict
from .providers import get_provider_class
from .translate import Translator

log = logging.getLogger("javscraper")


class Scraper:
    def __init__(self, cfg: Config, db: Optional[Database] = None):
        self.cfg = cfg
        self.db = db or Database(cfg.storage)
        self.http = HttpClient(cfg.net)
        self.fetcher = Fetcher(
            self.http, cfg.net, cfg.browser,
            use_browser=cfg.providers.use_browser)
        self.images = ImageStore(self.fetcher, self.db, cfg.images)
        self.translator = Translator(cfg.translate, self.db)
        self._providers = []
        for name in cfg.providers.enabled:
            cls = get_provider_class(name)
            if cls is None:
                log.warning("unknown provider %r skipped", name)
                continue
            self._providers.append(cls(self.fetcher))

    async def close(self) -> None:
        await self.fetcher.aclose()

    # ---- single id ----------------------------------------------------

    async def scrape(self, raw_id: str) -> Optional[dict]:
        """Scrape one release id (with any variant suffix), merge, translate,
        persist, and return the stored record dict (or None)."""
        try:
            cid = CanonicalId.parse(raw_id)
        except ValueError:
            log.warning("unparseable id %r", raw_id)
            return None

        # record any variant suffixes seen
        if cid.suffixes:
            for suffix in cid.suffixes:
                self.db.add_variant(cid.value, suffix,
                                    label=_suffix_label(suffix),
                                    source_id=raw_id.strip(), provider="request")

        # fetch from every provider concurrently (bounded), keep results in
        # provider priority order
        results: list[ProviderResult] = []
        async def run(p):
            try:
                return await p.fetch(cid)
            except Exception as exc:
                log.warning("provider %s failed for %s: %s", p.name, cid.value, exc)
                return ProviderResult(verdict=Verdict.ERROR,
                                      canonical_id=cid.value, error=str(exc))
        results = await asyncio.gather(*(run(p) for p in self._providers))

        # store raw per-provider records (kept for re-merge)
        for r in results:
            if r.record is not None and r.record.raw is not None:
                self.db.store_raw(cid.value, r.record.provider, r.verdict.value, r.record.raw)

        merged, prov = merge_results(results)
        if merged is None:
            return None

        # download images from the provider that supplied the best poster
        # (use the primary/merged record's image list)
        await self.images.store(merged)

        # translate stored fields (genres via the dictionary, free text via LLM)
        translated = await self._translate(merged, prov)
        self.db.upsert_release(merged, prov, extra=translated)

        return self.db.get_release(cid.value)

    async def _translate(self, merged, prov: dict) -> dict:
        """Translate stored fields in place and return extras to store.

        Genres get an ``en`` key (dictionary first, LLM for unknowns);
        titles/overview get an English copy when the source has no reference
        English text (JavBus's /en/ page supplies it for free).
        """
        extra: dict = {}
        lang = merged.title_lang or "ja"
        for g in merged.genres:
            orig = (g.get("original") or "").strip()
            if not orig:
                continue
            if g.get("lang") == "en" and g.get("original"):
                # already English; keep as-is
                g.setdefault("en", orig)
                continue
            g["en"] = self.translator.translate_genre(orig, g.get("lang") or "ja")
        if merged.title_original and not merged.title_en:
            extra["title_en"] = await self.translator.translate(merged.title_original, lang)
        if merged.overview_original and not merged.overview_en:
            extra["overview_en"] = await self.translator.translate(merged.overview_original, lang)
        if merged.studio_original and not merged.studio_label:
            extra["studio_label"] = self.translator.translate_genre(
                merged.studio_original, lang) if not merged.studio_original.isascii() \
                else merged.studio_original
        return extra

    # ---- batch --------------------------------------------------------

    async def scrape_many(self, raw_ids: Iterable[str],
                          concurrency: int = 8) -> list[dict]:
        sem = asyncio.Semaphore(max(1, concurrency))
        out: list[dict] = []

        async def worker(raw_id: str):
            async with sem:
                rec = await self.scrape(raw_id)
                if rec is not None:
                    out.append(rec)

        await asyncio.gather(*(worker(i) for i in raw_ids))
        return out

    # ---- queries ------------------------------------------------------

    def search(self, text: str, limit: int = 50) -> list[dict]:
        """Search stored releases by id, title or studio (case-insensitive)."""
        like = f"%{text}%"
        c = self.db._conn()
        rows = c.execute(
            """
            SELECT id FROM releases
            WHERE id LIKE ? OR title_orig LIKE ? OR title_en LIKE ?
               OR studio_orig LIKE ?
            LIMIT ?
            """, (like, like, like, like, limit)).fetchall()
        return [self.db.get_release(r["id"]) for r in rows]


def _suffix_label(suffix: str) -> str:
    return {
        "U": "Uncensored",
        "LTX": "AI-enhanced",
        "4K": "4K",
        "UNC": "Uncensored",
    }.get(suffix.upper(), suffix.upper())
