"""JavBus provider — broad coverage (censored + uncensored), bilingual.

Pages:
  Detail (JP):  https://www.javbus.com/ja/{ID}
  Detail (EN):  https://www.javbus.com/en/{ID}   (English genre names)
  Search:       https://www.javbus.com/ja/search/{ID}
                https://www.javbus.com/ja/uncensored/search/{ID}

The age gate is a cookie check (``dv=1``, ``existmag=all``, ``age=verified``
plus a Referer); without them the site redirects to /doc/driver-verify.

Markup (stable for years, shared by every open-source JavBus scraper):

  <h3>SSNI-672 タイトル</h3>
  <a class="bigImage" href="/pics/cover/7f8g_b.jpg">           landscape jacket
  <div class="col-md-3 info">
    <p><span class="header">品番:</span> <span>SSNI-672</span></p>
    <p><span class="header">発売日:</span> 2020-01-18</p>
    <p><span class="header">収録時間:</span> 120分</p>
    <p><span class="header">監督:</span> <a>...</a></p>
    <p><span class="header">メーカー:</span> <a>...</a></p>
    <p><span class="header">レーベル:</span> <a>...</a></p>
    <p><span class="header">シリーズ:</span> <a>...</a></p>
    <span class="genre"><label><input ..><a href="/ja/genre/4">巨乳</a></label></span>
    <span class="genre" onmouseover=...><a href="/ja/star/okq">三上悠亜</a></span>

Genres and stars share ``span.genre`` and are told apart by the link path
(``/genre/`` vs ``/star/``). The /en/ page uses the same genre/star slugs, so
English names are joined back by slug — free, exact English genres.
"""
from __future__ import annotations

import re
from typing import Optional

from bs4 import BeautifulSoup

from ..models import CanonicalId, ProviderResult, RawRecord, Verdict, has_cjk
from .base import (Provider, clean_text, iso_date, minutes, register,
                   strip_id_prefix, urljoin)

# header label (any of JA / ZH / EN) -> field
_LABELS = {
    "release": ("発売日", "發行日期", "发行日期", "Release Date"),
    "runtime": ("収録時間", "長度", "长度", "Length"),
    "director": ("監督", "導演", "导演", "Director"),
    "studio": ("メーカー", "製作商", "制作商", "Studio"),
    "label": ("レーベル", "發行商", "发行商", "Label"),
    "series": ("シリーズ", "系列", "Series"),
    "id": ("品番", "識別碼", "识别码", "ID"),
}


def _slug(href: str) -> str:
    m = re.search(r"/(genre|star)/([^/?#]+)", href or "")
    return f"{m.group(1)}:{m.group(2)}" if m else ""


def parse_detail(html: str, page_url: str, base_url: str) -> dict:
    """Parse a JavBus detail page (any language) into a plain dict."""
    soup = BeautifulSoup(html, "lxml")
    out: dict = {"fields": {}, "genres": [], "stars": [], "cover": None, "samples": []}

    h3 = soup.select_one("div.container h3") or soup.find("h3")
    if h3:
        out["title"] = clean_text(h3.get_text(" "))
    if not out.get("title"):
        t = soup.find("title")
        if t:
            out["title"] = re.sub(r"\s*-\s*JavBus\s*$", "", clean_text(t.get_text()), flags=re.I)

    big = soup.select_one("a.bigImage")
    if big is not None:
        src = big.get("href") or (big.find("img") or {}).get("src")
        if src:
            out["cover"] = urljoin(page_url or base_url, src)

    info = soup.select_one("div.info") or soup.select_one("div.col-md-3")
    if info is not None:
        for p in info.find_all("p"):
            head = p.find("span", class_="header")
            if head is None:
                continue
            label = clean_text(head.get_text()).rstrip(":：").strip()
            # value = everything in <p> except the header span
            head_text = head.get_text()
            value = clean_text(p.get_text(" ").replace(head_text, "", 1)).lstrip(":： ").strip()
            for key, names in _LABELS.items():
                if label in names and value:
                    out["fields"][key] = value
        for span in info.select("span.genre"):
            a = span.find("a")
            if a is None:
                continue
            href = a.get("href") or ""
            name = clean_text(a.get_text())
            if not name:
                continue
            slug = _slug(href)
            if "/star/" in href:
                out["stars"].append({"name": name, "slug": slug})
            elif "/genre/" in href:
                out["genres"].append({"name": name, "slug": slug})

    # star block below the info column: names (sometimes "名前（旧名）")
    # and avatar photos, keyed by the same /star/ slug
    avatars: dict[str, str] = {}
    for a in soup.select("#star-div a.avatar-box, a.avatar-box"):
        img = a.find("img")
        slug = _slug(a.get("href") or "")
        if img is not None and slug:
            src = img.get("src") or ""
            if src and not re.search(r"nowprinting|noimage|printing", src, re.I):
                avatars[slug] = urljoin(page_url or base_url, src)
            if not any(s["slug"] == slug for s in out["stars"]):
                name = clean_text(img.get("title") or a.get_text())
                if name:
                    out["stars"].append({"name": name, "slug": slug})
    if not out["stars"]:
        for a in soup.select("div.star-name a"):
            name = clean_text(a.get("title") or a.get_text())
            if name:
                out["stars"].append({"name": name, "slug": _slug(a.get("href") or "")})
    for st in out["stars"]:
        if st["slug"] in avatars:
            st["image"] = avatars[st["slug"]]

    for a in soup.select("#sample-waterfall a.sample-box"):
        href = a.get("href")
        if href:
            out["samples"].append(urljoin(page_url or base_url, href))
    return out


@register
class JavBusProvider(Provider):
    name = "javbus"
    base_url = "https://www.javbus.com"
    challenge_markers = ("driver-verify", "please enable cookies", "are you a robot",
                         "cf-chl", "just a moment")
    geo_markers = ()
    wait_selector = "a.bigImage"

    _COOKIES = "dv=1; existmag=all; age=verified"

    def supports(self, cid: CanonicalId) -> bool:
        return not cid.value.startswith("FC2-")

    def request_headers(self) -> dict[str, str]:
        return {"Cookie": self._COOKIES, "Referer": self.base_url + "/"}

    def detail_url(self, cid: CanonicalId) -> str:
        return f"{self.base_url}/ja/{cid.value}"

    def search_url(self, cid: CanonicalId) -> str:
        if re.match(r"^\d{6}[-_]\d+$", cid.value) or cid.value.startswith("HEYZO"):
            return f"{self.base_url}/ja/uncensored/search/{cid.value}&type=1"
        return f"{self.base_url}/ja/search/{cid.value}&type=&parent=ce"

    def extract_detail_link(self, cid: CanonicalId, html: str, page_url: str) -> Optional[str]:
        soup = BeautifulSoup(html, "lxml")
        want = re.sub(r"[^0-9a-z]", "", cid.value.lower())
        for a in soup.select("a.movie-box"):
            href = a.get("href") or ""
            date = a.find("date")
            code = (date.get_text() if date else href).lower()
            if re.sub(r"[^0-9a-z]", "", code) == want or href.lower().rstrip("/").endswith(cid.value.lower()):
                return urljoin(page_url, href)
        return None

    # ---- parse --------------------------------------------------------

    def parse(self, cid: CanonicalId, body: bytes, final_url: str) -> Optional[ProviderResult]:
        d = parse_detail(body.decode("utf-8", "ignore"), final_url, self.base_url)
        if not d.get("title") or not (d["genres"] or d["stars"] or d["cover"] or d["fields"]):
            return None
        # guard against search/landing pages: the page id must match
        page_id = d["fields"].get("id")
        if page_id and re.sub(r"[^0-9A-Z]", "", page_id.upper()) != re.sub(r"[^0-9A-Z]", "", cid.value):
            return None

        f = d["fields"]
        rec = RawRecord(provider=self.name, canonical_id=cid.value)
        rec.title_original = strip_id_prefix(d["title"], cid)
        rec.title_lang = "ja" if has_cjk(rec.title_original) else "en"
        rec.release_date = iso_date(f.get("release"))
        rec.runtime = minutes(f.get("runtime"))
        rec.director = f.get("director") or None
        rec.studio_original = f.get("studio") or None
        rec.label = f.get("label") or None
        rec.series = f.get("series") or None
        for g in d["genres"]:
            rec.genres.append({"original": g["name"], "lang": "ja" if has_cjk(g["name"]) else "en",
                               "_slug": g["slug"]})
        for s in d["stars"]:
            rec.people.append({"name": s["name"], "name_lang": "ja" if has_cjk(s["name"]) else "en",
                               "role": "actor", "_slug": s["slug"],
                               **({"image": s["image"], "image_referer": self.base_url + "/"}
                                  if s.get("image") else {})})
        if rec.director:
            rec.people.append({"name": rec.director, "role": "director",
                               "name_lang": "ja" if has_cjk(rec.director) else "en"})
        if d["cover"]:
            ref = {"referer": self.base_url + "/"}
            rec.images.append({"kind": "cover", "url": d["cover"], **ref})
            thumb = _thumb_from_cover(d["cover"])
            if thumb:
                rec.images.append({"kind": "thumb", "url": thumb, **ref})
        for url in d["samples"][:30]:
            rec.images.append({"kind": "sample", "url": url, "referer": self.base_url + "/"})
        return self.ok(cid, rec, final_url, {"title": d["title"], "fields": f,
                                              "samples": d["samples"][:20]})

    async def fetch(self, cid: CanonicalId) -> ProviderResult:
        """JP page for the data, then the /en/ page for English genre and
        star names (joined by slug)."""
        res = await super().fetch(cid)
        if not (res.ok and res.record is not None):
            return res
        url = (res.record.raw or {}).get("url") or self.detail_url(cid)
        en_url = re.sub(r"javbus\.com/(?:ja/|en/|ko/)?", "javbus.com/en/", url, count=1)
        try:
            verdict, body, final, _ = await self.fetcher.get_page(
                self.name, en_url, challenge_markers=self.challenge_markers,
                headers=self.request_headers())
        except Exception:
            return res
        if verdict is not Verdict.SUCCESS:
            return res
        en = parse_detail(body.decode("utf-8", "ignore"), final, self.base_url)
        en_genres = {g["slug"]: g["name"] for g in en["genres"] if g["slug"]}
        en_stars = {s["slug"]: s["name"] for s in en["stars"] if s["slug"]}
        for g in res.record.genres:
            name = en_genres.get(g.get("_slug", ""))
            if name and not has_cjk(name):
                g["en"] = name
        for p in res.record.people:
            name = en_stars.get(p.get("_slug", ""))
            if name and not has_cjk(name):
                p["name_en"] = name
        if en.get("title"):
            t = strip_id_prefix(en["title"], cid)
            if t and not has_cjk(t):
                res.record.title_en = t
        for key, attr in (("studio", "studio_original"), ("label", "label"), ("series", "series")):
            v = en["fields"].get(key)
            if v and not has_cjk(v):
                (res.record.raw or {}).setdefault("en", {})[attr] = v
        return res


def _thumb_from_cover(cover: str) -> Optional[str]:
    """JavBus thumbs: /pics/cover/xxx_b.jpg -> /pics/thumb/xxx.jpg (small
    portrait; only used as a last-resort poster)."""
    if "/pics/cover/" in cover:
        return re.sub(r"_b(\.\w+)$", r"\1", cover.replace("/pics/cover/", "/pics/thumb/"))
    if "/imgs/cover/" in cover:
        return re.sub(r"_b(\.\w+)$", r"\1", cover.replace("/imgs/cover/", "/imgs/thumbs/"))
    if "pl.jpg" in cover:   # DMM-hosted jacket -> DMM small portrait
        return cover.replace("pl.jpg", "ps.jpg")
    return None
