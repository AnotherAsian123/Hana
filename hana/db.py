"""SQLite storage layer.

Schema design goals (from the settled decisions):
- canonical_id (base number) is the identity of a work; variant suffixes are a
  separate axis (the ``variants`` table).
- per-field provenance: every merged field records which provider supplied it
  (``merged`` JSON), and the raw per-provider record is kept (``raw_provider``)
  so the merge can be recomputed later.
- translations are cached by source-text hash so recurring genre tags are only
  translated once.
- posters live on the filesystem; the DB stores path + content hash + dims and
  dedupes by hash.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterable, Optional

from .config import StorageConfig
from .models import RawRecord, text_hash

SCHEMA = """
CREATE TABLE IF NOT EXISTS releases (
    id             TEXT PRIMARY KEY,          -- canonical base id, e.g. SSNI-672
    title_orig     TEXT,
    title_lang     TEXT,
    title_en       TEXT,
    studio_orig    TEXT,
    studio_label   TEXT,                      -- English studio name (display)
    label          TEXT,
    label_en       TEXT,
    series         TEXT,
    series_en      TEXT,
    release_date   TEXT,
    overview_orig  TEXT,
    overview_en    TEXT,
    director       TEXT,
    runtime        TEXT,
    genres_json    TEXT,                      -- [{original, lang, en}, ...]
    people_json    TEXT,                      -- [{name, name_lang, name_en, role}, ...]
    merged_json    TEXT,                      -- per-field provenance
    pending        INTEGER DEFAULT 0,         -- 1 = some fields still need translation
    fetched_at     TEXT,
    updated_at     TEXT
);

CREATE TABLE IF NOT EXISTS variants (
    base_id    TEXT NOT NULL,
    suffix     TEXT NOT NULL,                 -- U / LTX / 4K / ...
    label      TEXT,
    source_id  TEXT,                          -- the id string it was seen as
    provider   TEXT,
    PRIMARY KEY (base_id, suffix)
);

CREATE TABLE IF NOT EXISTS aliases (
    alias    TEXT PRIMARY KEY,                -- alternate numbering for a work
    base_id  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS raw_provider (
    id        TEXT NOT NULL,
    provider  TEXT NOT NULL,
    verdict   TEXT,
    fetched_at TEXT,
    raw_json  TEXT,
    PRIMARY KEY (id, provider)
);

CREATE TABLE IF NOT EXISTS translations (
    hash       TEXT PRIMARY KEY,
    source     TEXT NOT NULL,
    lang       TEXT NOT NULL,
    target     TEXT NOT NULL,
    target_lang TEXT NOT NULL,
    via        TEXT                           -- dict | llm | provider
);

CREATE TABLE IF NOT EXISTS images (
    id           TEXT NOT NULL,
    kind         TEXT NOT NULL,               -- poster / banner
    path         TEXT,
    url          TEXT,
    content_hash TEXT,
    width        INTEGER,
    height       INTEGER,
    provider     TEXT,
    fetched_at   TEXT,
    PRIMARY KEY (id, kind)
);

CREATE INDEX IF NOT EXISTS idx_releases_date   ON releases(release_date);
CREATE INDEX IF NOT EXISTS idx_releases_pending ON releases(pending);
CREATE INDEX IF NOT EXISTS idx_releases_studio ON releases(studio_orig);
CREATE INDEX IF NOT EXISTS idx_images_hash     ON images(content_hash);
CREATE INDEX IF NOT EXISTS idx_aliases_base    ON aliases(base_id);
CREATE INDEX IF NOT EXISTS idx_raw_id          ON raw_provider(id);
"""


_MIGRATIONS = (
    ("label", "TEXT"), ("label_en", "TEXT"), ("series", "TEXT"),
    ("series_en", "TEXT"), ("pending", "INTEGER DEFAULT 0"),
)


class Database:
    """A thread-safe wrapper around a single SQLite connection (WAL mode)."""

    def __init__(self, cfg: StorageConfig):
        os.makedirs(os.path.dirname(cfg.sqlite_path) or ".", exist_ok=True)
        self._local = threading.local()
        self.path = cfg.sqlite_path
        self.wal = cfg.wal
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, check_same_thread=False)
            c.row_factory = sqlite3.Row
            if self.wal:
                c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            self._local.conn = c
        return c

    def _init_schema(self) -> None:
        with self._tx() as c:
            # add columns introduced after the first release *before* the
            # schema script (which indexes some of them) runs
            have = {r[1] for r in c.execute("PRAGMA table_info(releases)")}
            if have:
                for col, decl in _MIGRATIONS:
                    if col not in have:
                        c.execute(f"ALTER TABLE releases ADD COLUMN {col} {decl}")
            c.executescript(SCHEMA)

    @contextmanager
    def _tx(self):
        c = self._conn()
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise

    # ---- releases -----------------------------------------------------

    def upsert_release(self, rec: RawRecord, provenance: dict[str, str],
                       extra: Optional[dict[str, Any]] = None) -> None:
        """Insert/update a merged release. ``extra`` carries translated
        fields (title_en, overview_en, studio_label, label_en, series_en,
        pending) that override what is on ``rec``."""
        extra = extra or {}
        vals = {
            "title_orig": extra.get("title_original", rec.title_original),
            "title_lang": rec.title_lang,
            "title_en": extra.get("title_en", rec.title_en),
            "studio_orig": rec.studio_original,
            "studio_label": extra.get("studio_label"),
            "label": rec.label,
            "label_en": extra.get("label_en"),
            "series": rec.series,
            "series_en": extra.get("series_en"),
            "release_date": rec.release_date,
            "overview_orig": rec.overview_original,
            "overview_en": extra.get("overview_en", rec.overview_en),
            "director": rec.director,
            "runtime": rec.runtime,
        }
        cols = list(vals)
        with self._tx() as c:
            c.execute(
                f"""
                INSERT INTO releases (id, {", ".join(cols)}, genres_json, people_json,
                                      merged_json, pending, fetched_at, updated_at)
                VALUES (?, {", ".join("?" for _ in cols)}, ?, ?, ?, ?,
                        datetime('now'), datetime('now'))
                ON CONFLICT(id) DO UPDATE SET
                    {", ".join(f"{k} = COALESCE(excluded.{k}, releases.{k})" for k in cols)},
                    genres_json = excluded.genres_json,
                    people_json = excluded.people_json,
                    merged_json = excluded.merged_json,
                    pending     = excluded.pending,
                    updated_at  = datetime('now')
                """,
                (rec.canonical_id, *vals.values(),
                 json.dumps(rec.genres, ensure_ascii=False),
                 json.dumps(rec.people, ensure_ascii=False),
                 json.dumps(provenance, ensure_ascii=False),
                 1 if extra.get("pending") else 0),
            )

    def update_fields(self, release_id: str, **fields: Any) -> None:
        """Patch individual columns (used by the translation backfill)."""
        allowed = {"title_en", "overview_en", "studio_label", "label_en", "series_en",
                   "genres_json", "people_json", "pending"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return
        with self._tx() as c:
            c.execute(
                f"UPDATE releases SET {', '.join(f'{k} = ?' for k in sets)}, "
                "updated_at = datetime('now') WHERE id = ?",
                (*sets.values(), release_id))

    def pending_ids(self, limit: int = 100) -> list[str]:
        c = self._conn()
        return [r["id"] for r in c.execute(
            "SELECT id FROM releases WHERE pending = 1 ORDER BY updated_at LIMIT ?", (limit,))]

    def search(self, text: str, limit: int = 50) -> list[str]:
        like = f"%{text}%"
        c = self._conn()
        return [r["id"] for r in c.execute(
            """SELECT id FROM releases
               WHERE id LIKE ? OR title_orig LIKE ? OR title_en LIKE ?
                  OR studio_orig LIKE ? OR studio_label LIKE ? OR people_json LIKE ?
               ORDER BY release_date DESC LIMIT ?""",
            (like, like, like, like, like, like, limit))]

    def get_release(self, release_id: str) -> Optional[dict[str, Any]]:
        c = self._conn()
        row = c.execute("SELECT * FROM releases WHERE id = ?", (release_id,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["pending"] = bool(out.get("pending"))
        for f in ("genres_json", "people_json", "merged_json"):
            try:
                out[f.replace("_json", "")] = json.loads(out.get(f) or "null")
            except json.JSONDecodeError:
                out[f.replace("_json", "")] = None
            out.pop(f, None)
        return out

    def iter_releases(self) -> Iterable[dict[str, Any]]:
        c = self._conn()
        for row in c.execute("SELECT id FROM releases"):
            yield self.get_release(row["id"]) or {}

    # ---- variants & aliases ------------------------------------------

    def add_variant(self, base_id: str, suffix: str, label: Optional[str],
                    source_id: Optional[str], provider: str) -> None:
        with self._tx() as c:
            c.execute(
                """
                INSERT INTO variants (base_id, suffix, label, source_id, provider)
                VALUES (?,?,?,?,?)
                ON CONFLICT(base_id, suffix) DO UPDATE SET
                    label = COALESCE(excluded.label, variants.label),
                    source_id = COALESCE(excluded.source_id, variants.source_id)
                """,
                (base_id, suffix, label, source_id, provider),
            )

    def get_variants(self, base_id: str) -> list[dict[str, Any]]:
        c = self._conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM variants WHERE base_id = ?", (base_id,))]

    def add_alias(self, alias: str, base_id: str) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO aliases (alias, base_id) VALUES (?,?) "
                "ON CONFLICT(alias) DO UPDATE SET base_id = excluded.base_id",
                (alias, base_id),
            )

    def resolve_alias(self, alias: str) -> Optional[str]:
        c = self._conn()
        row = c.execute("SELECT base_id FROM aliases WHERE alias = ?", (alias,)).fetchone()
        return row["base_id"] if row else None

    # ---- raw provider records -----------------------------------------

    def store_raw(self, release_id: str, provider: str, verdict: str,
                  raw: Optional[dict[str, Any]]) -> None:
        if raw is None:
            return
        with self._tx() as c:
            c.execute(
                "INSERT INTO raw_provider (id, provider, verdict, fetched_at, raw_json) "
                "VALUES (?,?,?,datetime('now'),?) "
                "ON CONFLICT(id, provider) DO UPDATE SET "
                "verdict = excluded.verdict, raw_json = excluded.raw_json, "
                "fetched_at = datetime('now')",
                (release_id, provider, verdict, json.dumps(raw, ensure_ascii=False)),
            )

    def get_raw(self, release_id: str) -> dict[str, Any]:
        c = self._conn()
        out: dict[str, Any] = {}
        for row in c.execute("SELECT provider, raw_json, verdict, fetched_at FROM raw_provider WHERE id = ?", (release_id,)):
            try:
                out[row["provider"]] = json.loads(row["raw_json"] or "{}")
            except json.JSONDecodeError:
                out[row["provider"]] = {}
        return out

    # ---- translations --------------------------------------------------

    def get_translation(self, h: str) -> Optional[dict[str, Any]]:
        c = self._conn()
        row = c.execute("SELECT * FROM translations WHERE hash = ?", (h,)).fetchone()
        return dict(row) if row else None

    def put_translation(self, source: str, lang: str, target: str,
                        target_lang: str, via: str) -> None:
        h = text_hash(source, lang)
        with self._tx() as c:
            c.execute(
                "INSERT INTO translations (hash, source, lang, target, target_lang, via) "
                "VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(hash) DO UPDATE SET target = excluded.target, via = excluded.via",
                (h, source, lang, target, target_lang, via),
            )

    # ---- images ----------------------------------------------------------

    def upsert_image(self, release_id: str, kind: str, path: Optional[str],
                     url: Optional[str], content_hash: Optional[str],
                     width: Optional[int], height: Optional[int],
                     provider: str) -> None:
        with self._tx() as c:
            c.execute(
                """
                INSERT INTO images (id, kind, path, url, content_hash, width, height, provider, fetched_at)
                VALUES (?,?,?,?,?,?,?,?,datetime('now'))
                ON CONFLICT(id, kind) DO UPDATE SET
                    path = COALESCE(excluded.path, images.path),
                    url = COALESCE(excluded.url, images.url),
                    content_hash = COALESCE(excluded.content_hash, images.content_hash),
                    width = COALESCE(excluded.width, images.width),
                    height = COALESCE(excluded.height, images.height),
                    provider = excluded.provider
                """,
                (release_id, kind, path, url, content_hash, width, height, provider),
            )

    def get_images(self, release_id: str) -> list[dict[str, Any]]:
        c = self._conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM images WHERE id = ?", (release_id,))]

    def delete_images(self, release_id: str, kind: Optional[str] = None) -> None:
        with self._tx() as c:
            if kind:
                c.execute("DELETE FROM images WHERE id = ? AND kind = ?", (release_id, kind))
            else:
                c.execute("DELETE FROM images WHERE id = ?", (release_id,))

    def image_by_hash(self, content_hash: str) -> Optional[dict[str, Any]]:
        c = self._conn()
        row = c.execute(
            "SELECT * FROM images WHERE content_hash = ? LIMIT 1", (content_hash,)).fetchone()
        return dict(row) if row else None

    def count(self) -> int:
        c = self._conn()
        row = c.execute("SELECT COUNT(*) AS n FROM releases").fetchone()
        return int(row["n"])
