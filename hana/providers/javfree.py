"""JavFree provider — FC2-PPV / uncensored aggregator (javfree.me, WordPress).

Only consulted for ids the main sources do not carry (FC2-PPV, and as a
fallback for anything else that came back empty). Flow: WordPress search
``/?s={ID}`` -> first post whose title contains the id -> parse the post.

Being a blog, it has no structured fields: we take the post title, the
category/tag links as genres, the first large image in the post as the
cover, and the publish date only as a last-resort release date.
"""
from __future__ import annotations

import re
from typing import Optional

from bs4 import BeautifulSoup

from ..models import CanonicalId, ProviderResult, RawRecord, has_cjk
from .base import (Provider, clean_text, compact, iso_date, register,
                   strip_id_prefix, urljoin)

_SKIP_TAGS = {"uncensored", "censored", "fc2", "fc2-ppv", "fc2ppv", "jav", "hd",
              "download", "torrent", "free", "video", "amateur jav"}


@register
class JavFreeProvider(Provider):
    name = "javfree"
    base_url = "https://javfree.me"
    challenge_markers = ("captcha", "verify you are human", "unusual traffic",
                         "just a moment", "cf-chl")
    wait_selector = "article"

    def supports(self, cid: CanonicalId) -> bool:
        # FC2 and the numeric uncensored studios are what JavFree adds over
        # FANZA/JavBus; skipping the rest saves a search request per title
        return bool(cid.value.startswith(("FC2-", "HEYZO-")) or re.match(r"^\d{6}[-_]\d+$", cid.value))

    def search_url(self, cid: CanonicalId) -> str:
        q = cid.value
        if q.startswith("FC2-PPV-"):
            q = "FC2-PPV-" + cid.number
        return f"{self.base_url}/?s={q}"

    def extract_detail_link(self, cid: CanonicalId, html: str, page_url: str) -> Optional[str]:
        soup = BeautifulSoup(html, "lxml")
        want = compact(cid.value)
        alt = compact(cid.number) if cid.value.startswith("FC2") else None
        for a in soup.select("article a[href], h2 a[href], h3 a[href], .entry-title a[href]"):
            text = compact(a.get_text() + " " + (a.get("title") or "") + " " + a["href"])
            if want in text or (alt and alt in text and "fc2" in text):
                return urljoin(page_url, a["href"])
        return None

    def parse(self, cid: CanonicalId, body: bytes, final_url: str) -> Optional[ProviderResult]:
        soup = BeautifulSoup(body.decode("utf-8", "ignore"), "lxml")
        h1 = soup.select_one("h1.entry-title") or soup.select_one("article h1") or soup.find("h1")
        title = clean_text(h1.get_text()) if h1 else ""
        if not title:
            og = soup.find("meta", attrs={"property": "og:title"})
            title = clean_text(og.get("content")) if og else ""
        want = compact(cid.value)
        if not title or (want not in compact(title) and compact(cid.number) not in compact(title)):
            return None
        rec = RawRecord(provider=self.name, canonical_id=cid.value)
        title = strip_id_prefix(title, cid)
        title = re.sub(r"^(?:FC2[- ]?PPV[- ]?)?\d{5,8}\s*", "", title).strip() or title
        if has_cjk(title):
            rec.title_original, rec.title_lang = title, "ja"
        else:
            rec.title_en = title

        content = soup.select_one(".entry-content") or soup.select_one("article") or soup
        for a in soup.select('a[rel~="tag"], a[rel~="category"], .tags a, .cat-links a'):
            t = clean_text(a.get_text())
            if t and t.lower() not in _SKIP_TAGS and compact(t) != want and len(t) <= 40:
                rec.genres.append({"original": t, "lang": "ja" if has_cjk(t) else "en"})

        for img in content.find_all("img"):
            src = img.get("data-src") or img.get("data-lazy-src") or img.get("src") or ""
            if src and not src.startswith("data:") and not re.search(r"(logo|icon|avatar|banner)", src, re.I):
                rec.images.append({"kind": "cover", "url": urljoin(final_url, src),
                                   "referer": self.base_url + "/"})
                break

        meta_date = soup.find("meta", attrs={"property": "article:published_time"})
        t = soup.find("time")
        rec.release_date = iso_date((meta_date or {}).get("content") if meta_date else
                                    (t.get("datetime") if t else None))
        if cid.value.startswith("FC2"):
            rec.studio_original = "FC2"
        return self.ok(cid, rec, final_url)
