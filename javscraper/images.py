"""Poster / fanart selection, download and storage.

Goal: the best-looking artwork available, stored once on disk in a folder
Jellyfin can read directly.

1. Every provider contributes candidate URLs (FANZA's deterministic jacket
   URLs, JavBus' cover, ThePornDB's poster/background, ...).
2. All *cover* candidates (landscape jackets) are downloaded and measured; the
   largest real image wins. Placeholders ("now printing", tiny thumbnails)
   are rejected.
3. **Fanart** = that full jacket.
   **Poster** = a native portrait candidate if one is big enough, otherwise
   the front-cover half cropped from the jacket. JAV jackets are back +
   spine + front, so the front cover is the right ~47% of the image
   (379 px of an 800x538 FANZA ``pl.jpg``). Cropping the full-resolution
   jacket gives a far sharper poster than the 147x200 thumbnails providers
   ship as "posters".
4. Files: ``{images.dir}/{ID}-poster.jpg`` and ``{ID}-fanart.jpg`` (atomic
   writes), with path, size, dimensions and content hash recorded in the DB.
"""
from __future__ import annotations

import hashlib
import io
import logging
import os
from typing import Optional

from .antibot import Fetcher
from .config import ImagesConfig
from .db import Database
from .models import RawRecord

log = logging.getLogger("javscraper.images")

try:
    from PIL import Image  # type: ignore
    _HAVE_PIL = True
except Exception:  # pragma: no cover
    _HAVE_PIL = False

# front cover width as a fraction of jacket height (FANZA/JavBus standard)
FRONT_RATIO = 379 / 538
_PLACEHOLDER_MARKERS = ("now_printing", "nowprinting", "noimage", "no_image", "dummy")


def image_info(data: bytes) -> tuple[Optional[int], Optional[int], Optional[str]]:
    """(width, height, format) or (None, None, None) when not an image."""
    if _HAVE_PIL:
        try:
            with Image.open(io.BytesIO(data)) as im:
                return im.width, im.height, (im.format or "").upper()
        except Exception:
            return None, None, None
    return None, None, None  # pragma: no cover


def crop_front_cover(data: bytes, quality: int = 95) -> Optional[bytes]:
    """Crop the front cover (right side) out of a landscape jacket."""
    if not _HAVE_PIL:  # pragma: no cover
        return None
    with Image.open(io.BytesIO(data)) as im:
        w, h = im.size
        if w <= h * 1.2:             # already portrait-ish: nothing to crop
            return None
        fw = min(int(round(h * FRONT_RATIO)), w)
        box = (w - fw, 0, w, h)
        out = io.BytesIO()
        im.convert("RGB").crop(box).save(out, "JPEG", quality=quality, optimize=True,
                                          subsampling=0)
        return out.getvalue()


def to_jpeg(data: bytes, fmt: Optional[str], quality: int = 95) -> bytes:
    if fmt == "JPEG" or not _HAVE_PIL:
        return data
    with Image.open(io.BytesIO(data)) as im:
        out = io.BytesIO()
        im.convert("RGB").save(out, "JPEG", quality=quality, optimize=True, subsampling=0)
        return out.getvalue()


class ImageStore:
    def __init__(self, fetcher: Fetcher, db: Database, cfg: ImagesConfig):
        self.fetcher = fetcher
        self.db = db
        self.cfg = cfg
        os.makedirs(cfg.dir, exist_ok=True)

    def _have(self, release_id: str, kind: str) -> bool:
        for e in self.db.get_images(release_id):
            if e["kind"] == kind and e.get("path") and os.path.exists(e["path"]):
                return True
        return False

    async def _get(self, img: dict) -> Optional[tuple[bytes, int, int, str]]:
        url = img.get("url")
        if not url:
            return None
        headers = {"Referer": img["referer"]} if img.get("referer") else {}
        provider = img.get("_provider") or "images"
        try:
            data, final = await self.fetcher.http.download(provider, url, headers=headers)
        except Exception as exc:
            if not img.get("optional"):
                log.info("image download failed %s: %s", url, exc)
            return None
        if any(m in final.lower() for m in _PLACEHOLDER_MARKERS) or len(data) < 6000:
            return None
        w, h, fmt = image_info(data)
        if not w or not h or w < 120 or h < 120:
            return None
        return data, w, h, fmt or ""

    async def store(self, rec: RawRecord, *, force: bool = False) -> list[dict]:
        rid = rec.canonical_id
        want_poster = "poster" in self.cfg.kinds and (force or not self._have(rid, "poster"))
        want_fanart = any(k in self.cfg.kinds for k in ("fanart", "banner")) and \
            (force or not self._have(rid, "fanart"))
        if not (want_poster or want_fanart):
            return self.db.get_images(rid)

        covers = [i for i in rec.images if i.get("kind") in ("cover", "banner", "fanart")]
        portraits = [i for i in rec.images if i.get("kind") == "poster"]
        thumbs = [i for i in rec.images if i.get("kind") == "thumb"]

        best_cover: Optional[tuple[bytes, int, int, str, dict]] = None
        for img in covers:
            got = await self._get(img)
            if got is None:
                continue
            data, w, h, fmt = got
            if w < h:            # a portrait filed as a cover
                portraits.append(img)
                continue
            if best_cover is None or w * h > best_cover[1] * best_cover[2]:
                best_cover = (data, w, h, fmt, img)

        if want_fanart and best_cover is not None:
            data, w, h, fmt, img = best_cover
            self._save(rid, "fanart", to_jpeg(data, fmt, self.cfg.jpeg_quality), img)

        if want_poster:
            poster: Optional[tuple[bytes, dict]] = None
            best_native: Optional[tuple[bytes, int, int, str, dict]] = None
            for img in portraits:
                got = await self._get(img)
                if got and got[2] >= got[1] and (best_native is None or got[2] > best_native[2]):
                    best_native = (*got, img)
            cropped = None
            if self.cfg.crop_poster and best_cover is not None:
                cropped = crop_front_cover(best_cover[0], self.cfg.jpeg_quality)
            crop_h = best_cover[2] if (cropped and best_cover) else 0
            if best_native and best_native[2] >= max(self.cfg.min_poster_height, crop_h):
                poster = (to_jpeg(best_native[0], best_native[3], self.cfg.jpeg_quality), best_native[4])
            elif cropped:
                poster = (cropped, dict(best_cover[4], cropped=True))
            elif best_native:
                poster = (to_jpeg(best_native[0], best_native[3], self.cfg.jpeg_quality), best_native[4])
            else:
                for img in thumbs:   # last resort: small provider thumbnail
                    got = await self._get(img)
                    if got:
                        poster = (to_jpeg(got[0], got[3], self.cfg.jpeg_quality), img)
                        break
            if poster:
                self._save(rid, "poster", poster[0], poster[1])
        return self.db.get_images(rid)

    def _save(self, rid: str, kind: str, data: bytes, src: dict) -> None:
        content_hash = hashlib.sha256(data).hexdigest()
        target = os.path.join(self.cfg.dir, f"{_safe(rid)}-{kind}.jpg")
        path = target
        if self.cfg.dedupe:
            dup = self.db.image_by_hash(content_hash)
            if dup and dup.get("path") and os.path.exists(dup["path"]) and dup["id"] != rid:
                path = dup["path"]          # identical file already stored
        if path == target and not (os.path.exists(target) and _sha(target) == content_hash):
            tmp = target + ".part"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, target)
        w, h, _ = image_info(data)
        self.db.upsert_image(rid, kind, path=path, url=src.get("url"),
                             content_hash=content_hash, width=w, height=h,
                             provider=src.get("_provider") or "")
        log.info("%s %s saved (%sx%s) from %s%s", rid, kind, w, h,
                 src.get("_provider") or "?", " [cropped]" if src.get("cropped") else "")


def _safe(rid: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in rid)


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()
