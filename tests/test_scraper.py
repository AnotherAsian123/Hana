"""Test suite for the JAV Metadata Scraper.

Standard library only (``unittest``) so it runs anywhere Python 3.10+ does:

    python3 -m unittest discover -s tests -v        # from the project root
    python3 -m unittest tests.test_scraper -v       # single module

The API test is skipped automatically when FastAPI/Pydantic are not installed
(e.g. on the other chat's shell, which has no third-party packages yet).
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

# Make the project root importable when run as a plain script.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from javscraper import models  # noqa: E402
from javscraper.config import Config, load  # noqa: E402
from javscraper.models import (  # noqa: E402
    CanonicalId,
    ProviderResult,
    RawRecord,
    Verdict,
    text_hash,
)
from javscraper.versions import find_in_text, matches, normalize  # noqa: E402


def _ok(provider: str, cid: str, **kw) -> ProviderResult:
    rec = RawRecord(provider=provider, canonical_id=cid, **kw)
    return ProviderResult(verdict=Verdict.SUCCESS, canonical_id=cid, record=rec)


# ---------------------------------------------------------------------------
# versions.py
# ---------------------------------------------------------------------------
class TestNormalize(unittest.TestCase):
    def test_plain(self):
        cid = normalize("SSNI-672")
        self.assertEqual(cid.base_id, "SSNI-672")
        self.assertEqual(cid.suffixes, ())

    def test_lowercase_no_separator(self):
        cid = normalize("ssni672")
        self.assertEqual(cid.base_id, "SSNI-672")

    def test_dotted(self):
        cid = normalize("SSNI.672")
        self.assertEqual(cid.base_id, "SSNI-672")

    def test_suffix_uncensored(self):
        cid = normalize("SSNI-672U")
        self.assertEqual(cid.base_id, "SSNI-672")
        self.assertEqual(cid.suffixes, ("U",))

    def test_suffix_4k(self):
        cid = normalize("SSNI-6724K")
        self.assertEqual(cid.base_id, "SSNI-672")
        self.assertEqual(cid.suffixes, ("4K",))

    def test_stacked_suffixes(self):
        cid = normalize("SSNI-672U4K")
        self.assertEqual(cid.base_id, "SSNI-672")
        self.assertEqual(cid.suffixes, ("U", "4K"))
        self.assertEqual(cid.full(), "SSNI-672U4K")

    def test_stacked_suffixes_lowercase(self):
        cid = normalize("ssni672ltx4k")
        self.assertEqual(cid.base_id, "SSNI-672")
        self.assertEqual(cid.suffixes, ("LTX", "4K"))

    def test_unc_suffix(self):
        cid = normalize("SSNI-672UNC")
        self.assertEqual(cid.base_id, "SSNI-672")
        self.assertEqual(cid.suffixes, ("UNC",))

    def test_fc2_ppv(self):
        cid = normalize("FC2-PPV-1234567")
        self.assertEqual(cid.base_id, "FC2-PPV-1234567")
        self.assertEqual(cid.suffixes, ())

    def test_fc2_compact(self):
        cid = normalize("fc2ppv-1234567")
        self.assertEqual(cid.base_id, "FC2PPV-1234567")

    def test_suffix_does_not_swallow_number(self):
        # a bare "4" suffix must not be treated as the suffix "4K"
        cid = normalize("SSNI-6724")
        self.assertEqual(cid.base_id, "SSNI-6724")
        self.assertEqual(cid.suffixes, ())

    def test_canonicalid_parse_roundtrip(self):
        cid = CanonicalId.parse("SSNI-672U4K")
        self.assertEqual(cid.value, "SSNI-672")
        self.assertEqual(cid.full(), "SSNI-672U4K")

    def test_rejects_no_number(self):
        with self.assertRaises(ValueError):
            normalize("SSNI")

    def test_rejects_no_studio(self):
        with self.assertRaises(ValueError):
            normalize("12345")

    def test_rejects_empty(self):
        with self.assertRaises(ValueError):
            normalize("   ")


class TestMatches(unittest.TestCase):
    def test_true(self):
        self.assertTrue(matches("SSNI-672"))
        self.assertTrue(matches("ssni672u"))

    def test_false(self):
        self.assertFalse(matches("hello world"))
        self.assertFalse(matches(""))


class TestFindInText(unittest.TestCase):
    def test_in_filename(self):
        self.assertEqual(
            find_in_text("[JP] SSNI-672U4K [Subs] x264.mp4"), "SSNI-672U4K")

    def test_space_separated(self):
        self.assertEqual(find_in_text("SSNI 672 remastered.mp4"), "SSNI-672")

    def test_lowercase_in_text(self):
        self.assertEqual(find_in_text("found ssni.672 today"), "SSNI-672")

    def test_nothing(self):
        self.assertIsNone(find_in_text("no release id in here"))


# ---------------------------------------------------------------------------
# models.py
# ---------------------------------------------------------------------------
class TestRawRecordMerge(unittest.TestCase):
    def test_self_wins_on_scalars(self):
        a = RawRecord(provider="p1", canonical_id="SSNI-672", title_original="A",
                      release_date=None)
        b = RawRecord(provider="p2", canonical_id="SSNI-672", title_original="B",
                      release_date="2024-05-01")
        out = a.merged(b)
        self.assertEqual(out.title_original, "A")
        self.assertEqual(out.release_date, "2024-05-01")

    def test_genres_union_with_en_fill(self):
        a = RawRecord(provider="p1", canonical_id="X",
                      genres=[{"original": "ドラマ", "lang": "ja"}])
        b = RawRecord(provider="p2", canonical_id="X",
                      genres=[{"original": "ドラマ", "lang": "ja", "en": "Drama"},
                              {"original": "OL", "lang": "ja", "en": "Office Lady"}])
        out = a.merged(b)
        self.assertEqual(len(out.genres), 2)
        d = out.genres[0]
        self.assertEqual(d["original"], "ドラマ")
        self.assertEqual(d["en"], "Drama")

    def test_people_union_by_name(self):
        a = RawRecord(provider="p1", canonical_id="X",
                      people=[{"name": "Aoi Yuu", "role": "actor"}])
        b = RawRecord(provider="p2", canonical_id="X",
                      people=[{"name": "Aoi Yuu", "role": "actor"},
                              {"name": "Tanaka", "role": "director"}])
        out = a.merged(b)
        self.assertEqual([p["name"] for p in out.people], ["Aoi Yuu", "Tanaka"])

    def test_text_hash_stable_and_lang_scoped(self):
        h1 = text_hash("ドラマ", "ja")
        h2 = text_hash("ドラマ", "ja")
        h3 = text_hash("Drama", "en")
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)


# ---------------------------------------------------------------------------
# merge.py
# ---------------------------------------------------------------------------
class TestMergeResults(unittest.TestCase):
    def _candidates(self):
        p1 = _ok("javbus", "SSNI-672",
                 title_original="タイトル", title_lang="ja",
                 release_date="2024-05-01",
                 genres=[{"original": "ドラマ", "lang": "ja"},
                         {"original": "OL", "lang": "ja", "en": "Office Lady"}],
                 people=[{"name": "Aoi Yuu", "role": "actor"}],
                 images=[{"kind": "poster", "url": "http://x/p.jpg"}])
        p2 = _ok("fanza", "SSNI-672",
                 title_original="タイトル 別",
                 genres=[{"original": "ドラマ", "lang": "ja", "en": "Drama"},
                         {"original": "2人", "lang": "ja"}],
                 people=[{"name": "Tanaka", "role": "director"}],
                 images=[{"kind": "banner", "url": "http://y/b.jpg"}])
        return [p1, p2]

    def test_priority_first_wins(self):
        merged, prov = self._merge()
        self.assertEqual(merged.title_original, "タイトル")
        self.assertEqual(prov["title"], "javbus")
        self.assertEqual(merged.release_date, "2024-05-01")

    def test_lists_unioned(self):
        merged, _ = self._merge()
        genres = {g["original"] for g in merged.genres}
        self.assertEqual(genres, {"ドラマ", "OL", "2人"})
        names = {p["name"] for p in merged.people}
        self.assertEqual(names, {"Aoi Yuu", "Tanaka"})
        kinds = {i["kind"] for i in merged.images}
        self.assertEqual(kinds, {"poster", "banner"})

    def test_drama_en_filled_from_second(self):
        merged, _ = self._merge()
        drama = next(g for g in merged.genres if g["original"] == "ドラマ")
        self.assertEqual(drama["en"], "Drama")

    def test_per_item_provenance(self):
        merged, _ = self._merge()
        drama = next(g for g in merged.genres if g["original"] == "ドラマ")
        self.assertEqual(drama.get("_provider"), "javbus")
        ol = next(g for g in merged.genres if g["original"] == "2人")
        self.assertEqual(ol.get("_provider"), "fanza")

    def test_skip_non_ok(self):
        bad = ProviderResult(verdict=Verdict.ERROR, canonical_id="SSNI-672",
                             error="boom")
        merged, prov = self._merge([bad, self._candidates()[1]])
        self.assertIsNotNone(merged)
        self.assertEqual(merged.title_original, "タイトル 別")

    def test_all_failed(self):
        bad = ProviderResult(verdict=Verdict.ERROR, canonical_id="SSNI-672")
        merged, prov = self._merge([bad])
        self.assertIsNone(merged)
        self.assertEqual(prov, {})

    def _merge(self, cands=None):
        from javscraper.merge import merge_results
        return merge_results(cands or self._candidates())


# ---------------------------------------------------------------------------
# config.py
# ---------------------------------------------------------------------------
class TestConfig(unittest.TestCase):
    def test_defaults(self):
        cfg = Config()
        self.assertEqual(cfg.api.port, 8090)
        self.assertIn("javbus", cfg.providers.enabled)

    def test_env_overrides(self):
        with mock.patch.dict(os.environ, {
            "JAVSCRAPER_CONFIG": "/nonexistent/config.yaml",
            "JAVSCRAPER_PROXY": "http://example:1234",
            "JAVSCRAPER_API_PORT": "9999",
            "JAVSCRAPER_TRANSLATE": "0",
            "JAVSCRAPER_DB": "/tmp/whatever.db",
        }):
            cfg = load()
            self.assertEqual(cfg.net.proxy, "http://example:1234")
            self.assertEqual(cfg.api.port, 9999)
            self.assertFalse(cfg.translate.enabled)
            self.assertEqual(cfg.storage.sqlite_path, "/tmp/whatever.db")

    def test_env_bool_variants(self):
        for val, expected in (("1", True), ("yes", True),
                              ("0", False), ("off", False)):
            with mock.patch.dict(os.environ, {
                "JAVSCRAPER_CONFIG": "/nonexistent/config.yaml",
                "JAVSCRAPER_TRANSLATE": val,
            }):
                self.assertEqual(load().translate.enabled, expected, val)


# ---------------------------------------------------------------------------
# antibot.classify
# ---------------------------------------------------------------------------
class TestClassify(unittest.TestCase):
    M = ("just a moment", "driver-verify", "cf-challenge")

    def test_success(self):
        from javscraper.antibot import classify
        self.assertIs(classify(200, "https://x.com", b"<html>ok</html>",
                               challenge_markers=self.M), Verdict.SUCCESS)

    def test_not_found(self):
        from javscraper.antibot import classify
        self.assertIs(classify(404, "https://x.com", b"nope",
                               challenge_markers=self.M), Verdict.NOT_FOUND)

    def test_soft_block(self):
        from javscraper.antibot import classify
        self.assertIs(classify(429, "https://x.com", b"slow down",
                               challenge_markers=self.M), Verdict.SOFT_BLOCK)

    def test_challenge_by_body(self):
        from javscraper.antibot import classify
        self.assertIs(classify(403, "https://x.com",
                               b"<html>Just a Moment...</html>",
                               challenge_markers=self.M), Verdict.CHALLENGE)

    def test_challenge_by_url(self):
        from javscraper.antibot import classify
        self.assertIs(classify(403, "https://x.com/driver-verify?js=1",
                               b"denied", challenge_markers=self.M),
                      Verdict.CHALLENGE)

    def test_403_plain_is_soft_block(self):
        from javscraper.antibot import classify
        self.assertIs(classify(403, "https://x.com", b"access denied",
                               challenge_markers=self.M), Verdict.SOFT_BLOCK)

    def test_5xx_is_soft_block(self):
        from javscraper.antibot import classify
        self.assertIs(classify(503, "https://x.com", b"maintenance",
                               challenge_markers=self.M), Verdict.SOFT_BLOCK)


# ---------------------------------------------------------------------------
# db.py
# ---------------------------------------------------------------------------
class TestDatabase(unittest.TestCase):
    def setUp(self):
        from javscraper.config import StorageConfig
        from javscraper.db import Database
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = StorageConfig(
            sqlite_path=os.path.join(self._tmp.name, "test.db"), wal=True)
        self.db = Database(self.cfg)

    def tearDown(self):
        self._tmp.cleanup()

    def test_upsert_and_get(self):
        rec = RawRecord(
            provider="javbus", canonical_id="SSNI-672",
            title_original="タイトル", title_lang="ja", title_en="Title EN",
            studio_original="S1", label="S1", release_date="2024-05-01",
            overview_original="あらすじ", overview_en="Plot EN",
            genres=[{"original": "ドラマ", "lang": "ja", "en": "Drama"}],
            people=[{"name": "Aoi Yuu", "role": "actor"}],
        )
        self.db.upsert_release(rec, {"title": "javbus"})
        out = self.db.get_release("SSNI-672")
        self.assertIsNotNone(out)
        self.assertEqual(out["title_orig"], "タイトル")
        self.assertEqual(out["title_en"], "Title EN")
        self.assertEqual(out["genres"], [{"original": "ドラマ", "lang": "ja",
                                          "en": "Drama"}])
        self.assertEqual(out["merged"], {"title": "javbus"})

    def test_upsert_extra_overrides(self):
        rec = RawRecord(provider="javbus", canonical_id="SSNI-672",
                        title_original="日本語タイトル")
        self.db.upsert_release(rec, {}, extra={"title_en": "Stored English"})
        out = self.db.get_release("SSNI-672")
        self.assertEqual(out["title_en"], "Stored English")

    def test_upsert_coalesce_keeps_existing(self):
        rec = RawRecord(provider="javbus", canonical_id="SSNI-672",
                        title_original="A", release_date="2024-05-01")
        self.db.upsert_release(rec, {})
        rec2 = RawRecord(provider="fanza", canonical_id="SSNI-672",
                         title_original=None, release_date=None)
        self.db.upsert_release(rec2, {})
        out = self.db.get_release("SSNI-672")
        self.assertEqual(out["title_orig"], "A")
        self.assertEqual(out["release_date"], "2024-05-01")

    def test_variants(self):
        self.db.add_variant("SSNI-672", "U", "Uncensored", "SSNI-672U", "request")
        self.db.add_variant("SSNI-672", "4K", "4K", "SSNI-672U4K", "request")
        v = self.db.get_variants("SSNI-672")
        self.assertEqual(len(v), 2)
        self.assertEqual({x["suffix"] for x in v}, {"U", "4K"})

    def test_aliases(self):
        self.db.add_alias("ALIAS-001", "SSNI-672")
        self.assertEqual(self.db.resolve_alias("ALIAS-001"), "SSNI-672")
        self.assertIsNone(self.db.resolve_alias("NOPE-000"))

    def test_raw_roundtrip(self):
        self.db.store_raw("SSNI-672", "javbus", "success", {"a": 1, "jp": "日本語"})
        raw = self.db.get_raw("SSNI-672")
        self.assertEqual(raw["javbus"], {"a": 1, "jp": "日本語"})

    def test_translations(self):
        self.db.put_translation("ドラマ", "ja", "Drama", "en", "dict")
        got = self.db.get_translation(text_hash("ドラマ", "ja"))
        self.assertIsNotNone(got)
        self.assertEqual(got["target"], "Drama")
        self.assertIsNone(self.db.get_translation(text_hash("OL", "ja")))

    def test_images_dedupe_by_pk(self):
        self.db.upsert_image("SSNI-672", "poster", "/p.jpg", "http://x/p.jpg",
                             "abc123", 300, 450, "javbus")
        self.db.upsert_image("SSNI-672", "poster", None, None, None,
                             None, None, "fanza")
        imgs = self.db.get_images("SSNI-672")
        self.assertEqual(len(imgs), 1)
        self.assertEqual(imgs[0]["provider"], "fanza")
        self.assertEqual(imgs[0]["path"], "/p.jpg")
        self.assertEqual(imgs[0]["content_hash"], "abc123")

    def test_image_by_hash(self):
        self.db.upsert_image("SSNI-672", "poster", "/p.jpg", None, "deadbeef",
                             300, 450, "javbus")
        self.assertIsNotNone(self.db.image_by_hash("deadbeef"))
        self.assertIsNone(self.db.image_by_hash("00000000"))

    def test_count(self):
        self.assertEqual(self.db.count(), 0)
        self.db.upsert_release(
            RawRecord(provider="p", canonical_id="A-1"), {})
        self.assertEqual(self.db.count(), 1)

    def test_wal_mode_applied(self):
        row = self.db._conn().execute(
            "PRAGMA journal_mode").fetchone()
        self.assertEqual(row[0].lower(), "wal")


# ---------------------------------------------------------------------------
# api (skipped when fastapi/pydantic are missing)
# ---------------------------------------------------------------------------
def _api_importable() -> bool:
    try:
        import pydantic  # noqa: F401
        from fastapi.testclient import TestClient  # noqa: F401
        import javscraper.api  # noqa: F401
        return True
    except Exception:
        return False


@unittest.skipUnless(_api_importable(), "FastAPI/Pydantic not installed")
class TestApi(unittest.TestCase):
    def test_endpoints(self):
        from fastapi.testclient import TestClient
        from javscraper import api as api_mod

        tmp = tempfile.TemporaryDirectory()
        try:
            with mock.patch.dict(os.environ, {
                "JAVSCRAPER_CONFIG": "/nonexistent/config.yaml",
                "JAVSCRAPER_DB": os.path.join(tmp.name, "api.db"),
                "JAVSCRAPER_IMAGE_DIR": tmp.name,
                "JAVSCRAPER_PROXY": "http://127.0.0.1:1",
            }):
                with TestClient(api_mod.app) as client:
                    r = client.get("/health")
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["status"], "ok")

                    r = client.get("/v1/ids", params={"raw": "SSNI-672U4K"})
                    self.assertEqual(r.status_code, 200)
                    body = r.json()
                    self.assertEqual(body["canonical_id"], "SSNI-672")
                    self.assertEqual(body["suffixes"], ["U", "4K"])
                    self.assertFalse(body["known"])

                    r = client.get("/v1/ids", params={"raw": "nothing here"})
                    self.assertEqual(r.status_code, 404)

                    r = client.get("/v1/releases/SSNI-672")
                    self.assertEqual(r.status_code, 404)

                    r = client.get("/v1/search", params={"q": "SSNI"})
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["results"], [])

                    # a filename-style raw id should still resolve
                    r = client.get(
                        "/v1/ids",
                        params={"raw": "[JP] SSNI 672 [Subs].mp4"})
                    self.assertEqual(r.status_code, 200)
                    self.assertEqual(r.json()["canonical_id"], "SSNI-672")
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
