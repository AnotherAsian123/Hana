"""ThePornDB provider — breadth aggregator (API, JS-challenge gated).

From the project notes: ``/api/videos/SSNI-672`` returns 302 to a JS challenge
that requires a ``js=`` JWT query param, so plain curl won't get through. This
provider therefore declares the challenge markers and relies on the browser
tier (or a pre-obtained token) to fetch. It's a *breadth* source, so its
priority is low: it fills gaps, it does not set fields.

The API shape (from thepublic docs / SDK): ``GET /api/videos/{code}`` returns
JSON with ``title``, ``genres`` (a list), ``actors`` (a list with ``name``),
``studio``, ``releaseDate`` and ``poster``.
"""
from __future__ import annotations

import json
import re
from typing import Optional

from ..models import CanonicalId, ProviderResult, RawRecord, Verdict
from ..providers.base import Provider, register, urljoin


@register
class ThePornDBProvider(Provider):
    name = "theporndb"
    base_url = "https://theporndb.com"
    priority = 400  # breadth only

    challenge_markers = ("js=", "cloudflare", "just a moment",
                         "challenge-platform", "cf-chl")

    def detail_url(self, cid: CanonicalId) -> str:
        return f"{self.base_url}/api/videos/{cid.value}"

    def request_headers(self) -> dict[str, str]:
        return {"Accept": "application/json",
                "Referer": self.base_url + "/"}

    def parse(self, cid: CanonicalId, body: bytes, final_url: str) -> Optional[ProviderResult]:
        text = body.decode("utf-8", "ignore").strip()
        if not text.startswith("{"):
            # a challenge HTML page landed here
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None

        rec = RawRecord(provider=self.name, canonical_id=cid.value)
        # the API may wrap the payload: {"videos": [...]} or an object
        node = data
        if isinstance(node, dict) and "videos" in node and isinstance(node["videos"], list) and node["videos"]:
            node = node["videos"][0]
        if not isinstance(node, dict):
            return None

        rec.title_original = node.get("title") or node.get("name")
        rec.title_lang = node.get("language", "en")
        rec.studio_original = (node.get("studio") or
                               (node.get("studioInfo") or {}).get("name"))
        rd = node.get("releaseDate") or node.get("release_date")
        if rd:
            rec.release_date = rd[:10] if isinstance(rd, str) else str(rd)
        rec.overview_original = node.get("description") or node.get("plot")

        for g in node.get("genres", []) or []:
            term = g.get("name") if isinstance(g, dict) else g
            if term:
                rec.genres.append({"original": term, "lang": "en"})
        for a in node.get("actors", []) or []:
            name = a.get("name") if isinstance(a, dict) else a
            if name:
                role = (a.get("role") if isinstance(a, dict) else "") or "actor"
                rec.people.append({"name": name, "name_lang": "en", "role": role})

        poster = node.get("poster") or node.get("image")
        if isinstance(poster, dict):
            poster = poster.get("url")
        if poster:
            rec.images.append({"kind": "poster", "url": urljoin(self.base_url, poster)})

        if not (rec.title_original or rec.genres):
            return None
        rec.raw = {"url": final_url, "title": rec.title_original}
        return ProviderResult(verdict=Verdict.SUCCESS, canonical_id=cid.value, record=rec)
