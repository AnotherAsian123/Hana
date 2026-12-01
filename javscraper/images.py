"""Image (poster/banner) download and deduplication.

Posters live on the filesystem (a volume shared with Jellyfin) and the DB
stores ``path + content_hash + dimensions``. ``dedupe`` means a poster that is
byte-identical to one already stored is not written again — the DB row points
at the existing file. Many variant versions of the same title share a poster,
so this saves real space.
"""
from __future__ import annotations

import hashlib
import logging
import os
import struct
from typing import Optional

from .antibot import Fetcher
from .config import ImagesConfig
from .db import Database
from .models import RawRecord

log = logging.getLogger("javscraper.images")


def _detect_dims(data: bytes) -> tuple[Optional[int], Optional[int]]:
    """Best-effort width/height from the first few hundred bytes."""
    if data[:3] == b"\xff\xd8\xff":  # JPEG
        i = 2
        while i < len(data) - 9:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9,
                          0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            length = struct.unpack(">H", data[i + 2:i + 4])[0]
            i += 2 + length
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", data[16:24])
        return w, h
    return None, None


class ImageStore:
    def __init__(self, fetcher: Fetcher, db: Database, cfg: ImagesConfig):
        self.fetcher = fetcher
        self.db = db
        self.cfg = cfg
        os.makedirs(cfg.dir, exist_ok=True)

    async def store(self, rec: RawRecord) -> list[dict]:
        """Download and persist all images on ``rec``. Returns the stored
        image dicts (from the DB) for this release."""
        for img in rec.images:
            kind = img.get("kind", "poster")
            if kind not in self.cfg.kinds:
                continue
            url = img.get("url")
            if not url:
                continue
            existing = self.db.get_images(rec.canonical_id)
            for e in existing:
                if e["kind"] == kind and e.get("path") and os.path.exists(e["path"]):
                    continue  # already have one for this kind
            try:
                data = await self.fetcher.http.download(rec.provider, url,
                                                        headers={"Referer": rec.provider and "https://www.javbus.com/" or ""})
            except Exception as exc:
                log.warning("image download failed for %s %s: %s",
                            rec.canonical_id, kind, exc)
                continue
            content_hash = hashlib.sha256(data).hexdigest()
            path = None
            if self.cfg.dedupe:
                dup = self.db.image_by_hash(content_hash)
                if dup and dup.get("path") and os.path.exists(dup["path"]):
                    path = dup["path"]
            if path is None:
                path = os.path.join(self.cfg.dir, f"{rec.canonical_id}_{kind}.jpg")
                # avoid clobbering an existing *different* image at that path
                if os.path.exists(path):
                    h = content_hash[:12]
                    path = os.path.join(self.cfg.dir, f"{rec.canonical_id}_{kind}_{h}.jpg")
                with open(path, "wb") as fh:
                    fh.write(data)
            w, h = _detect_dims(data)
            self.db.upsert_image(rec.canonical_id, kind, path=path, url=url,
                                 content_hash=content_hash, width=w, height=h,
                                 provider=rec.provider)
        return self.db.get_images(rec.canonical_id)
