"""ThePornDB provider — English-language breadth source (official API).

Uses the documented REST API at ``https://api.theporndb.net`` with a personal
bearer token (free account: https://theporndb.net/user/api-tokens). Without a
token this provider is skipped.

Lookups tried in order: ``/jav?parse=ID`` -> ``/jav?q=ID`` -> ``/movies?parse=ID``.
Results are only accepted when the release id appears in the hit's title,
external id or slug, so fuzzy search never attaches the wrong film.

Everything from here is already English (genres = tags, performer names), so
it doubles as a free source of English names for the translator.
"""
from __future__ import annotations

from typing import Optional

from ..models import CanonicalId, ProviderResult, RawRecord, Verdict, has_cjk
from .base import (Provider, clean_text, compact, iso_date, minutes, register,
                   strip_id_prefix)

API = "https://api.theporndb.net"


@register
class ThePornDBProvider(Provider):
    name = "theporndb"
    base_url = API
    challenge_markers = ("just a moment", "cf-chl", "challenge-platform")

    def _token(self) -> str:
        return (self.settings.tpdb_token if self.settings else "") or ""

    def request_headers(self) -> dict[str, str]:
        return {"Accept": "application/json", "Authorization": f"Bearer {self._token()}"}

    async def fetch(self, cid: CanonicalId) -> ProviderResult:
        if not self._token():
            return ProviderResult(verdict=Verdict.NOT_FOUND, canonical_id=cid.value,
                                  error="no ThePornDB token configured")
        last = "no hit"
        for path, key in (("/jav", "parse"), ("/jav", "q"), ("/movies", "parse")):
            try:
                r = await self.fetcher.http.get(self.name, API + path,
                                                headers=self.request_headers(),
                                                params={key: cid.value, "per_page": 10})
            except Exception as exc:
                last = str(exc)
                continue
            if r.status_code == 401:
                return ProviderResult(verdict=Verdict.ERROR, canonical_id=cid.value,
                                      error="ThePornDB token rejected (401)")
            if r.status_code != 200:
                last = f"HTTP {r.status_code}"
                continue
            try:
                data = r.json()
            except ValueError:
                continue
            items = data.get("data") if isinstance(data, dict) else None
            if isinstance(items, dict):
                items = [items]
            for node in items or []:
                if self._is_match(node, cid):
                    rec = self._record(cid, node)
                    return self.ok(cid, rec, str(r.url), {"id": node.get("id"),
                                                          "endpoint": path})
        return ProviderResult(verdict=Verdict.NOT_FOUND, canonical_id=cid.value, error=last)

    @staticmethod
    def _is_match(node: dict, cid: CanonicalId) -> bool:
        want = compact(cid.value)
        hay = " ".join(compact(str(node.get(k) or "")) for k in
                       ("external_id", "title", "slug", "sku", "code"))
        return want in hay

    def parse(self, cid, body, final_url):  # pragma: no cover - API provider
        return None

    def _record(self, cid: CanonicalId, n: dict) -> RawRecord:
        rec = RawRecord(provider=self.name, canonical_id=cid.value)
        title = strip_id_prefix(clean_text(n.get("title")), cid)
        if has_cjk(title):
            rec.title_original, rec.title_lang = title, "ja"
        else:
            rec.title_en = title or None
        desc = clean_text(n.get("description"))
        if desc:
            if has_cjk(desc):
                rec.overview_original = desc
            else:
                rec.overview_en = desc
        rec.release_date = iso_date(n.get("date") or n.get("release_date"))
        if n.get("duration"):
            rec.runtime = minutes(f"{n['duration']} sec")
        site = n.get("site") or {}
        if isinstance(site, dict) and site.get("name"):
            rec.studio_original = site["name"]
        for t in n.get("tags") or []:
            name = t.get("name") if isinstance(t, dict) else t
            if name:
                rec.genres.append({"original": name, "lang": "en", "en": name})
        for p in n.get("performers") or []:
            if not isinstance(p, dict):
                continue
            parent = p.get("parent") if isinstance(p.get("parent"), dict) else {}
            name = parent.get("name") or p.get("name")
            if name:
                aliases = [a for a in [p.get("name"), *(p.get("aliases") or []),
                                       *(parent.get("aliases") or [])]
                           if isinstance(a, str) and a.strip() and a != name]
                img = next((x for x in (parent.get("image"), p.get("image"), parent.get("face"),
                                        p.get("face")) if isinstance(x, str) and x), None)
                rec.people.append({"name": name, "name_lang": "en", "name_en": name,
                                   "role": "actor", "tpdb_name": name, "tpdb_aliases": aliases,
                                   **({"image": img} if img else {})})
        for d in n.get("directors") or []:
            if isinstance(d, dict) and d.get("name"):
                rec.director = rec.director or d["name"]
                rec.people.append({"name": d["name"], "name_lang": "en",
                                   "name_en": d["name"], "role": "director"})

        def pick(v):
            if isinstance(v, dict):
                return v.get("full") or v.get("large") or v.get("medium")
            return v

        poster = pick(n.get("posters")) or n.get("poster")
        if poster:
            rec.images.append({"kind": "poster", "url": poster})
        bg = pick(n.get("background")) or n.get("image")
        if bg:
            rec.images.append({"kind": "cover", "url": bg})
        return rec
