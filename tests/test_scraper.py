"""Test suite for Hana (stdlib unittest + the runtime deps).

    python -m unittest discover -s tests -v

No network: providers are tested against HTML/JSON fixtures, LocalAI is
replaced by an ``httpx.MockTransport`` and image downloads by fakes.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx  # noqa: E402

from hana.antibot import classify  # noqa: E402
from hana.config import Config, load  # noqa: E402
from hana.db import Database  # noqa: E402
from hana.merge import merge_results  # noqa: E402
from hana.models import (CanonicalId, ProviderResult, RawRecord,  # noqa: E402
                               Verdict, has_cjk, text_hash)
from hana.providers.base import iso_date, minutes, strip_id_prefix  # noqa: E402
from hana.versions import extract, find_in_text, matches, normalize  # noqa: E402


def run(coro):
    return asyncio.run(coro)


def tmp_config() -> Config:
    cfg = Config()
    d = tempfile.mkdtemp()
    cfg.storage.sqlite_path = os.path.join(d, "t.db")
    cfg.images.dir = os.path.join(d, "posters")
    cfg.translate.llm_base_url = "http://localai.test/v1"
    cfg.translate.backfill_interval = 0
    cfg.browser.enabled = False
    cfg.providers.use_browser = False
    cfg.people.gfriends = False          # no network in tests
    return cfg


def _ok(provider: str, cid: str, **kw) -> ProviderResult:
    rec = RawRecord(provider=provider, canonical_id=cid, **kw)
    return ProviderResult(verdict=Verdict.SUCCESS, canonical_id=cid, record=rec)


# ---------------------------------------------------------------------------
# ids & suffixes
# ---------------------------------------------------------------------------
class TestIds(unittest.TestCase):
    CASES = {
        "SSNI-672": ("SSNI-672", ()),
        "ssni672": ("SSNI-672", ()),
        "SSNI.672": ("SSNI-672", ()),
        "SSNI_672": ("SSNI-672", ()),
        "ssni00672": ("SSNI-672", ()),
        "SSNI-672-4K": ("SSNI-672", ("4K",)),
        "SSNI-6724K": ("SSNI-672", ("4K",)),
        "SSNI-672 4K": ("SSNI-672", ("4K",)),
        "SSNI-672_4K.mp4": ("SSNI-672", ("4K",)),
        "SSNI-672-U": ("SSNI-672", ("U",)),
        "SSNI-672U": ("SSNI-672", ("U",)),
        "SSNI-672-UC": ("SSNI-672", ("UC",)),
        "SSNI-672-C": ("SSNI-672", ("C",)),
        "SSNI-672-LTX": ("SSNI-672", ("LTX",)),
        "SSNI-672LTX": ("SSNI-672", ("LTX",)),
        "SSNI-672U4K": ("SSNI-672", ("U", "4K")),
        "SSNI-672-LTX-4K": ("SSNI-672", ("LTX", "4K")),
        "ssni672ltx4k": ("SSNI-672", ("LTX", "4K")),
        "SSNI-672UNC": ("SSNI-672", ("U",)),
        "STARS-123-uncensored-leak": ("STARS-123", ("U", "LEAK")),
        "hhd800.com@SSNI-672-U.mp4": ("SSNI-672", ("U",)),
        "[Thz.la]ssni-672.mp4": ("SSNI-672", ()),
        "[JP] SSNI 672 [Subs].mp4": ("SSNI-672", ()),
        "SSNI-672 1080p x265 AAC.mkv": ("SSNI-672", ()),
        "/mnt/user/JAV/SSNI-672/movie.mp4": ("SSNI-672", ()),
        "FC2-PPV-1234567": ("FC2-PPV-1234567", ()),
        "fc2ppv1234567": ("FC2-PPV-1234567", ()),
        "FC2-1234567-U": ("FC2-PPV-1234567", ("U",)),
        "HEYZO-1234": ("HEYZO-1234", ()),
        "123456-789": ("123456-789", ()),
        "123456_789-U": ("123456_789", ("U",)),
        "300MIUM-123": ("300MIUM-123", ()),
        "IPX-1234": ("IPX-1234", ()),
        "SSIS-001": ("SSIS-001", ()),
    }

    def test_table(self):
        for raw, (base, suffixes) in self.CASES.items():
            with self.subTest(raw=raw):
                cid = normalize(raw)
                self.assertEqual(cid.base_id, base)
                self.assertEqual(cid.suffixes, suffixes)

    def test_parts(self):
        self.assertEqual(extract("SSNI-672-cd2.mp4").part, "2")
        self.assertEqual(extract("SSNI-672-pt1.mkv").part, "1")

    def test_rejects(self):
        for raw in ("", "nothing here", "DDP5.1 audio", "movie.mp4"):
            with self.subTest(raw=raw):
                self.assertFalse(matches(raw))
        with self.assertRaises(ValueError):
            normalize("")

    def test_full_and_find(self):
        self.assertEqual(normalize("SSNI-672U4K").full(), "SSNI-672U4K")
        self.assertEqual(find_in_text("hhd800.com@SSNI-672-U.mp4"), "SSNI-672U")
        self.assertIsNone(find_in_text("holiday video.mp4"))

    def test_canonicalid_parts(self):
        cid = CanonicalId.parse("ssni-672")
        self.assertEqual((cid.studio, cid.number), ("SSNI", "672"))


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
class TestHelpers(unittest.TestCase):
    def test_dates_and_minutes(self):
        self.assertEqual(iso_date("2020/01/18"), "2020-01-18")
        self.assertEqual(iso_date("2020年1月8日"), "2020-01-08")
        self.assertIsNone(iso_date("----"))
        self.assertEqual(minutes("120分"), "120")
        self.assertEqual(minutes("02:00:00"), "120")
        self.assertEqual(minutes("7200 sec"), "120")

    def test_strip_id_prefix(self):
        cid = normalize("SSNI-672")
        self.assertEqual(strip_id_prefix("SSNI-672 新人NO.1", cid), "新人NO.1")
        self.assertEqual(strip_id_prefix("【SSNI672】 Title", cid), "Title")
        self.assertEqual(strip_id_prefix("Plain Title", cid), "Plain Title")

    def test_has_cjk(self):
        self.assertTrue(has_cjk("巨乳"))
        self.assertTrue(has_cjk("ハイビジョン"))
        self.assertFalse(has_cjk("Big Tits"))

    def test_text_hash(self):
        self.assertEqual(text_hash("a", "ja"), text_hash("a", "ja"))
        self.assertNotEqual(text_hash("a", "ja"), text_hash("a", "zh"))


class TestClassify(unittest.TestCase):
    M = ("driver-verify",)

    def test_basic(self):
        self.assertIs(classify(200, "https://x/a", b"<html>ok</html>", challenge_markers=self.M), Verdict.SUCCESS)
        self.assertIs(classify(404, "https://x/a", b"", challenge_markers=self.M), Verdict.NOT_FOUND)
        self.assertIs(classify(429, "https://x/a", b"", challenge_markers=self.M), Verdict.SOFT_BLOCK)
        self.assertIs(classify(503, "https://x/a", b"", challenge_markers=self.M), Verdict.SOFT_BLOCK)
        self.assertIs(classify(200, "https://x/doc/driver-verify?r=1", b"", challenge_markers=self.M),
                      Verdict.CHALLENGE)

    def test_geo(self):
        v = classify(200, "https://www.dmm.co.jp/top/-/error/area/", b"",
                     challenge_markers=(), geo_markers=("/error/area",))
        self.assertIs(v, Verdict.GEO_BLOCK)


class TestDependencies(unittest.TestCase):
    def test_no_vulnerable_brotli_requirement(self):
        """CVE-2026-111497: no standalone brotli package (httpx would then
        decode untrusted br bodies); curl_cffi pinned to a patched bundle."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        req = open(os.path.join(root, "requirements.txt")).read().lower()
        self.assertNotIn("\nbrotli", "\n" + req)
        self.assertIn("curl_cffi>=0.17.0", req)


class TestLadder(unittest.TestCase):
    CF_PAGE = (b"<html><head><title>Just a moment...</title></head><body>"
               b"<script src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1'></script></body></html>")
    NORMAL_WITH_CF_SCRIPT = (b"<html><head><title>GESY-079 | JavDB</title></head><body>content"
                             b"<script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js'></script></body></html>")

    def test_cloudflare_script_on_normal_page_is_not_a_challenge(self):
        from hana.providers.javdb import JavDBProvider
        v = classify(200, "https://javdb.com/search?q=x", self.NORMAL_WITH_CF_SCRIPT,
                     challenge_markers=JavDBProvider.challenge_markers)
        self.assertIs(v, Verdict.SUCCESS)

    def test_real_challenge_page(self):
        from hana.providers.javdb import JavDBProvider
        for status in (200, 403):
            v = classify(status, "https://javdb.com/search?q=x", self.CF_PAGE,
                         challenge_markers=JavDBProvider.challenge_markers)
            self.assertIs(v, Verdict.CHALLENGE)

    def _fetcher(self, impersonate_body=None, flaresolverr=None):
        from hana.antibot import Fetcher
        from hana.config import BrowserConfig, NetConfig
        net = NetConfig(min_interval=0, jitter=0, flaresolverr_url=flaresolverr or "")
        http = mock.Mock()

        class R:
            status_code = 403
            content = self.CF_PAGE
            url = "https://javdb.com/search?q=x"

        async def get(*a, **k):
            return R()
        http.get = get
        http.can_impersonate = impersonate_body is not None

        async def get_imp(provider, url, **k):
            return 200, impersonate_body, url
        http.get_impersonate = get_imp

        async def post(provider, url, json=None, **k):
            class FR:
                def json(self_):
                    return {"status": "ok", "solution": {"status": 200, "url": json["url"],
                                                         "response": "<title>ok</title>solved"}}
            return FR()
        http.post = post
        return Fetcher(http, net, BrowserConfig(enabled=False), use_browser=False)

    def test_impersonation_tier_recovers(self):
        f = self._fetcher(impersonate_body=self.NORMAL_WITH_CF_SCRIPT)
        v, body, final, tier = run(f.get_page("javdb", "https://javdb.com/search?q=x",
                                              challenge_markers=("just a moment",)))
        self.assertEqual((v, tier), (Verdict.SUCCESS, 2))
        trace = list(f.diag_log["javdb"])[-1]["tiers"]
        self.assertEqual([t["via"] for t in trace], ["http", "impersonate"])
        self.assertEqual(trace[0]["status"], 403)
        self.assertEqual(trace[0]["title"], "Just a moment...")

    def test_unexpected_page_escalates_and_is_explained(self):
        """GESY-079 on a Japanese exit: 200, no title, no results list."""
        from hana.antibot import Fetcher, page_snippet
        from hana.config import BrowserConfig, NetConfig
        http = mock.Mock()

        class R:
            status_code = 200
            content = b"<html><body><p>This site is not available.</p></body></html>"
            url = "https://javdb.com/search?q=GESY-079"
            headers = {"content-type": "text/html", "server": "cloudflare"}

        async def get(*a, **k):
            return R()

        async def get_imp(provider, url, **k):
            return 200, JAVDB_SEARCH.encode(), url
        http.get, http.get_impersonate, http.can_impersonate = get, get_imp, True
        f = Fetcher(http, NetConfig(min_interval=0, jitter=0), BrowserConfig(enabled=False),
                    use_browser=False)
        v, body, final, tier = run(f.get_page("javdb", R.url, challenge_markers=(),
                                              expect=("movie-list", "empty-message")))
        self.assertEqual((v, tier), (Verdict.SUCCESS, 2))
        first = list(f.diag_log["javdb"])[-1]["tiers"][0]
        self.assertEqual(first["marker"], "unexpected-page")
        self.assertIn("not available", first["snippet"])
        self.assertEqual(first["headers"]["server"], "cloudflare")
        self.assertIn("non-text", page_snippet(b"\x8b\x1f\x00binary"))

    def test_javdb_japan_block_is_geo_block(self):
        from hana.providers.javdb import JavDBProvider
        body = ("<html><body><p>Due to copyright restrictions, access to this site is prohibited in "
                "the country where your internet is located. 由於版權限制，本站禁止了你的網路所在國家的訪問。"
                "</p></body></html>").encode()
        v = classify(200, "https://javdb.com/search?q=GESY-079", body,
                     challenge_markers=JavDBProvider.challenge_markers,
                     geo_markers=JavDBProvider.geo_markers)
        self.assertIs(v, Verdict.GEO_BLOCK)

    def test_browser_tier_uses_provider_proxy(self):
        from hana.antibot import Fetcher
        from hana.config import BrowserConfig, NetConfig
        net = NetConfig(min_interval=0, jitter=0, impersonate=False,
                        provider_proxies={"javdb": "http://192.168.1.3:8890"})
        http = mock.Mock(can_impersonate=False)

        class R:
            status_code = 403
            content = TestLadder.CF_PAGE
            url = "https://javdb.com/x"
            headers = {}

        async def get(*a, **k):
            return R()
        http.get = get
        f = Fetcher(http, net, BrowserConfig(enabled=False), use_browser=False)
        seen = {}

        class B:
            async def fetch(self, url, headers=None, wait_selector=None, proxy=None):
                seen["proxy"] = proxy
                return 200, "<title>ok</title><div class='movie-list'></div>", url
        f.browser = B()
        v, *_ = run(f.get_page("javdb", "https://javdb.com/x", challenge_markers=("just a moment",)))
        self.assertIs(v, Verdict.SUCCESS)
        self.assertEqual(seen["proxy"], "http://192.168.1.3:8890")

    def test_flaresolverr_last_resort(self):
        f = self._fetcher(impersonate_body=self.CF_PAGE, flaresolverr="http://127.0.0.1:8191")
        v, body, final, tier = run(f.get_page("javdb", "https://javdb.com/search?q=x",
                                              challenge_markers=("just a moment",),
                                              headers={"Cookie": "over18=1"}))
        self.assertEqual((v, tier), (Verdict.SUCCESS, 4))
        self.assertIn(b"solved", body)


# ---------------------------------------------------------------------------
# provider parsers (fixtures)
# ---------------------------------------------------------------------------
JAVBUS_JA = """<html><head><title>SSNI-672 新人テスト作品 - JavBus</title></head><body>
<div class="container"><h3>SSNI-672 新人テスト作品</h3>
<div class="row movie"><div class="col-md-9 screencap">
<a class="bigImage" href="/pics/cover/7f8g_b.jpg"><img src="/pics/cover/7f8g_b.jpg"></a></div>
<div class="col-md-3 info">
<p><span class="header">品番:</span> <span style="color:#CC0000;">SSNI-672</span></p>
<p><span class="header">発売日:</span> 2020-01-18</p>
<p><span class="header">収録時間:</span> 120分</p>
<p><span class="header">監督:</span> <a href="https://www.javbus.com/ja/director/abc">紋℃</a></p>
<p><span class="header">メーカー:</span> <a href="https://www.javbus.com/ja/studio/7q">エスワン ナンバーワンスタイル</a></p>
<p><span class="header">レーベル:</span> <a href="https://www.javbus.com/ja/label/9x">S1 NO.1 STYLE</a></p>
<p class="header">ジャンル:</p>
<p><span class="genre"><label><input type="checkbox" value="4"><a href="https://www.javbus.com/ja/genre/4">巨乳</a></label></span>
<span class="genre"><label><input type="checkbox" value="e"><a href="https://www.javbus.com/ja/genre/e">ハイビジョン</a></label></span>
<span class="genre"><label><input type="checkbox" value="zz"><a href="https://www.javbus.com/ja/genre/zz">珍しいタグ</a></label></span></p>
<p class="star-show"><span class="header">出演者</span>:</p>
<p><span class="genre" onmouseover="hoverdiv(event,'okq')"><a href="https://www.javbus.com/ja/star/okq">三上悠亜</a></span></p>
</div></div></div></body></html>"""

JAVBUS_EN = JAVBUS_JA.replace("新人テスト作品", "Rookie Test Title").replace(
    ">巨乳<", ">Big Tits<").replace(">ハイビジョン<", ">High Definition<").replace(
    ">三上悠亜<", ">Yua Mikami<").replace("品番", "ID").replace("発売日", "Release Date").replace(
    "エスワン ナンバーワンスタイル", "S1 NO.1 STYLE")


class TestJavBus(unittest.TestCase):
    def setUp(self):
        from hana.providers.javbus import JavBusProvider
        self.p = JavBusProvider(fetcher=mock.Mock())

    def test_parse(self):
        cid = normalize("SSNI-672")
        r = self.p.parse(cid, JAVBUS_JA.encode(), "https://www.javbus.com/ja/SSNI-672")
        self.assertTrue(r.ok)
        rec = r.record
        self.assertEqual(rec.title_original, "新人テスト作品")
        self.assertEqual(rec.release_date, "2020-01-18")
        self.assertEqual(rec.runtime, "120")
        self.assertEqual(rec.studio_original, "エスワン ナンバーワンスタイル")
        self.assertEqual(rec.label, "S1 NO.1 STYLE")
        self.assertEqual([g["original"] for g in rec.genres], ["巨乳", "ハイビジョン", "珍しいタグ"])
        self.assertIn("三上悠亜", [p["name"] for p in rec.people])
        self.assertEqual(rec.images[0]["url"], "https://www.javbus.com/pics/cover/7f8g_b.jpg")
        self.assertEqual(rec.images[1]["url"], "https://www.javbus.com/pics/thumb/7f8g.jpg")

    def test_wrong_id_rejected(self):
        self.assertIsNone(self.p.parse(normalize("ABP-123"), JAVBUS_JA.encode(), "u"))

    def test_english_join_by_slug(self):
        from hana.providers import javbus

        async def fake_super_fetch(self_, cid):
            return self.p.parse(cid, JAVBUS_JA.encode(), "https://www.javbus.com/ja/SSNI-672")

        fetcher = mock.Mock()

        async def get_page(*a, **k):
            return Verdict.SUCCESS, JAVBUS_EN.encode(), "https://www.javbus.com/en/SSNI-672", 1
        fetcher.get_page = get_page
        self.p.fetcher = fetcher
        with mock.patch.object(javbus.Provider, "fetch", fake_super_fetch):
            r = run(self.p.fetch(normalize("SSNI-672")))
        en = {g["original"]: g.get("en") for g in r.record.genres}
        self.assertEqual(en["巨乳"], "Big Tits")
        self.assertIsNone(en["珍しいタグ"])
        self.assertEqual(r.record.title_en, "Rookie Test Title")
        actor = [p for p in r.record.people if p["role"] == "actor"][0]
        self.assertEqual(actor["name_en"], "Yua Mikami")
        self.assertEqual(r.record.raw["en"]["studio_original"], "S1 NO.1 STYLE")


FANZA_HTML = """<html><head><meta property="og:description" content="大人気女優のデビュー作。"></head><body>
<h1 id="title" class="item fn">SSNI-672 新人NO.1</h1>
<table class="mg-b20">
<tr><td class="nw">配信開始日：</td><td>2020/01/18</td></tr>
<tr><td class="nw">収録時間：</td><td>120分</td></tr>
<tr><td class="nw">出演者：</td><td><span id="performer"><a href="/x">三上悠亜</a></span></td></tr>
<tr><td class="nw">監督：</td><td><a>紋℃</a></td></tr>
<tr><td class="nw">シリーズ：</td><td>----</td></tr>
<tr><td class="nw">メーカー：</td><td><a>エスワン ナンバーワンスタイル</a></td></tr>
<tr><td class="nw">ジャンル：</td><td><a>巨乳</a> <a>単体作品</a></td></tr>
<tr><td class="nw">品番：</td><td>ssni00672</td></tr>
</table>
<div class="mg-b20 lh4"><p class="mg-b20">ずっと会いたかった。※配信方法によって収録内容が異なる場合があります。</p></div>
<a name="package-image" href="https://pics.dmm.co.jp/digital/video/ssni00672/ssni00672pl.jpg">x</a>
</body></html>"""


class TestFanza(unittest.TestCase):
    def test_cid(self):
        from hana.providers.fanza import cid_matches, guess_cid, jacket_urls
        cid = normalize("SSNI-672")
        self.assertEqual(guess_cid(cid), "ssni00672")
        self.assertTrue(cid_matches("ssni00672", cid))
        self.assertTrue(cid_matches("1ssni00672", cid))
        self.assertTrue(cid_matches("h_1133ssni00672", cid))
        self.assertFalse(cid_matches("ssni00673", cid))
        self.assertFalse(cid_matches("xssni006720", cid))
        self.assertIsNone(guess_cid(normalize("FC2-PPV-1234567")))
        self.assertTrue(jacket_urls("ssni00672")[0]["url"].endswith("ssni00672pl.jpg"))

    def test_parse_html(self):
        from hana.providers.fanza import FanzaProvider
        p = FanzaProvider(fetcher=mock.Mock())
        r = p.parse(normalize("SSNI-672"), FANZA_HTML.encode(), "https://www.dmm.co.jp/x")
        rec = r.record
        self.assertEqual(rec.title_original, "新人NO.1")
        self.assertEqual(rec.release_date, "2020-01-18")
        self.assertIsNone(rec.series)
        self.assertEqual([g["original"] for g in rec.genres], ["巨乳", "単体作品"])
        self.assertEqual(rec.overview_original, "ずっと会いたかった。")
        self.assertEqual(rec.images[0]["kind"], "cover")

    def test_api_record(self):
        from hana.providers.fanza import FanzaProvider
        p = FanzaProvider(fetcher=mock.Mock())
        item = {"content_id": "ssni00672", "title": "新人NO.1", "date": "2020-01-18 10:00:00",
                "volume": "120", "imageURL": {"large": "https://pics.dmm.co.jp/x/ssni00672pl.jpg"},
                "iteminfo": {"genre": [{"name": "巨乳"}], "maker": [{"name": "エスワン"}],
                             "actress": [{"name": "三上悠亜", "ruby": "みかみゆあ"}]}}
        rec = p._rec_from_api(normalize("SSNI-672"), item)
        self.assertEqual(rec.people[0]["reading"], "みかみゆあ")
        self.assertEqual(rec.studio_original, "エスワン")
        self.assertEqual(rec.runtime, "120")


class TestThePornDB(unittest.TestCase):
    def test_record_and_match(self):
        from hana.providers.theporndb import ThePornDBProvider
        node = {"title": "SSNI-672 Rookie Debut", "date": "2020-01-18", "duration": 7200,
                "tags": [{"name": "Big Tits"}], "site": {"name": "S1"},
                "performers": [{"name": "Yua", "parent": {"name": "Yua Mikami"}}],
                "posters": {"large": "https://cdn/p.jpg"}, "background": {"full": "https://cdn/b.jpg"}}
        cid = normalize("SSNI-672")
        self.assertTrue(ThePornDBProvider._is_match(node, cid))
        self.assertFalse(ThePornDBProvider._is_match({"title": "ABP-123"}, cid))
        rec = ThePornDBProvider(fetcher=mock.Mock())._record(cid, node)
        self.assertEqual(rec.title_en, "Rookie Debut")
        self.assertEqual(rec.runtime, "120")
        self.assertEqual(rec.people[0]["name_en"], "Yua Mikami")
        self.assertEqual({i["kind"] for i in rec.images}, {"poster", "cover"})

    def test_no_token_skips(self):
        from hana.providers.theporndb import ThePornDBProvider
        r = run(ThePornDBProvider(fetcher=mock.Mock()).fetch(normalize("SSNI-672")))
        self.assertIs(r.verdict, Verdict.NOT_FOUND)


class TestJavFree(unittest.TestCase):
    def test_parse(self):
        from hana.providers.javfree import JavFreeProvider
        html = """<html><body><article><h1 class="entry-title">FC2-PPV-1234567 素人ちゃん</h1>
        <div class="entry-content"><img src="https://img.example/cover.jpg"></div>
        <a rel="tag" href="/t/1">巨乳</a><a rel="tag" href="/t/2">FC2</a></article>
        <time datetime="2023-04-05T10:00:00"></time></body></html>"""
        r = JavFreeProvider(fetcher=mock.Mock()).parse(
            normalize("FC2-PPV-1234567"), html.encode(), "https://javfree.me/1")
        self.assertEqual(r.record.title_original, "素人ちゃん")
        self.assertEqual([g["original"] for g in r.record.genres], ["巨乳"])
        self.assertEqual(r.record.release_date, "2023-04-05")


JAVDB_SEARCH = """<html><body><div class="movie-list h cols-4 vcols-8">
<div class="item"><a href="/v/nKqxra" class="box" title="Yちゃん"><div class="cover"><img src="https://c0.jdbstatic.com/covers/nk/nKqxra.jpg"></div>
<div class="video-title"><strong>GESY-079</strong> Yちゃん</div></a></div>
<div class="item"><a href="/v/mePNv" class="box" title="x"><div class="video-title"><strong>GESD-079</strong> ご近所</div></a></div>
</div></body></html>"""

JAVDB_DETAIL = """<html><body><div class="modal is-active">Are you at least 18 years old?</div>
<h2 class="title is-4"> <strong>GESY-079 </strong> <strong class="current-title">Yちゃん </strong> </h2>
<div class="column-video-cover"><a data-fancybox="gallery" href="https://c0.jdbstatic.com/covers/nk/nKqxra.jpg">
<img class="video-cover" width="600" height="404" src="https://c0.jdbstatic.com/covers/nk/nKqxra.jpg"></a></div>
<nav class="panel movie-panel-info">
<div class="panel-block first-block"> <strong>ID:</strong> &nbsp;<span class="value"><a href="/video_codes/GESY">GESY</a>-079</span> </div>
<div class="panel-block"> <strong>Released Date:</strong> &nbsp;<span class="value">2025-08-15</span> </div>
<div class="panel-block"> <strong>Duration:</strong> &nbsp;<span class="value">61 minute(s)</span> </div>
<div class="panel-block"> <strong>Maker:</strong> &nbsp;<span class="value"><a href="/makers/V713?f=download">ゲスヤミ</a></span> </div>
<div class="panel-block"> <strong>Rating:</strong> &nbsp;<span class="value">4.11, by 73 users</span> </div>
<div class="panel-block"> <strong>Tags:</strong> &nbsp;<span class="value"><a href="/tags?c5=72">Blow</a>,&nbsp;<a href="/tags?c7=330">Amateur</a>,&nbsp;<a href="/tags?c5=18">Creampie</a></span> </div>
<div class="panel-block"> <strong>Actor(s):</strong> &nbsp;<span class="value"> <a class="actor-female" href="/actors/M0xA">天馬ゆい</a> <a class="actor-male" href="/actors/zz">男優</a> </span> </div>
</nav>
<div class="tile-images preview-images">
<a class="tile-item" href="https://c0.jdbstatic.com/samples/nk/nKqxra_l_0.jpg" data-fancybox="gallery"><img src="https://c0.jdbstatic.com/samples/nk/nKqxra_s_0.jpg"></a>
<a class="tile-item" href="https://c0.jdbstatic.com/samples/nk/nKqxra_l_1.jpg" data-fancybox="gallery"><img src="https://c0.jdbstatic.com/samples/nk/nKqxra_s_1.jpg"></a>
</div></body></html>"""

JAVDB_ACTOR = """<html><body><div class="columns is-desktop section-columns"> <div class="column actor-avatar"> <div class="image">
<span class="avatar" style="background-image: url(https://c0.jdbstatic.com/avatars/m0/M0xA.jpg)"></span> </div> </div>
<div class="column section-title"> <h2 class="title is-4 has-text-justified"> <span class="actor-section-name">天馬唯, 天馬ゆい</span> <br>
<span class="section-meta">上川星空, 上山美琴, 戸田あおい, 桜城ちひろ, 登坂まおみ, 笹川そら</span> <br>
<span class="section-meta">1350 movie(s)</span> </h2> </div> </div></body></html>"""


class TestJavDB(unittest.TestCase):
    def _provider(self):
        from hana.providers.javdb import JavDBProvider
        return JavDBProvider(fetcher=mock.Mock())

    def test_search_picks_exact_id(self):
        url = self._provider().extract_detail_link(normalize("GESY-079"), JAVDB_SEARCH,
                                                   "https://javdb.com/search?q=GESY-079")
        self.assertEqual(url, "https://javdb.com/v/nKqxra?locale=en")

    def test_detail(self):
        r = self._provider().parse(normalize("GESY-079 Y.mp4"), JAVDB_DETAIL.encode(),
                                   "https://javdb.com/v/nKqxra")
        rec = r.record
        self.assertEqual(rec.title_original, "Yちゃん")
        self.assertEqual((rec.release_date, rec.runtime, rec.studio_original), ("2025-08-15", "61", "ゲスヤミ"))
        self.assertEqual([g["en"] for g in rec.genres], ["Blow", "Amateur", "Creampie"])
        self.assertEqual([p["name"] for p in rec.people], ["天馬ゆい"])        # male actor skipped
        self.assertEqual(rec.people[0]["javdb_actor"], "https://javdb.com/actors/M0xA")
        kinds = [i["kind"] for i in rec.images]
        self.assertEqual(kinds, ["cover", "sample", "sample"])

    def test_wrong_id_rejected(self):
        self.assertIsNone(self._provider().parse(normalize("GESY-080"), JAVDB_DETAIL.encode(), "u"))

    def test_actor_page_aliases_and_photo(self):
        from hana.providers.javdb import parse_actor
        info = parse_actor(JAVDB_ACTOR)
        self.assertEqual(info["names"][:2], ["天馬唯", "天馬ゆい"])
        self.assertIn("戸田あおい", info["names"])
        self.assertNotIn("1350 movie(s)", info["names"])
        self.assertEqual(info["photo"], "https://c0.jdbstatic.com/avatars/m0/M0xA.jpg")

    def test_fetch_attaches_aliases(self):
        p = self._provider()
        pages = {"search": JAVDB_SEARCH, "/v/": JAVDB_DETAIL, "/actors/": JAVDB_ACTOR}

        async def get_page(provider, url, **kw):
            body = next(v for k, v in pages.items() if k in url)
            return Verdict.SUCCESS, body.encode(), url, 1

        async def fetch(provider, url, *, parse, canonical_id, **kw):
            return parse(JAVDB_DETAIL.encode(), url)
        p.fetcher = mock.Mock(get_page=get_page, fetch=fetch)
        r = run(p.fetch(normalize("GESY-079")))
        actress = r.record.people[0]
        self.assertIn("天馬唯", actress["aliases"])
        self.assertIn("笹川そら", actress["aliases"])
        self.assertEqual(actress["image"], "https://c0.jdbstatic.com/avatars/m0/M0xA.jpg")

    def test_gesy_079_gets_its_actress_end_to_end(self):
        """FANZA/JavBus credit nobody on GESY titles; JavDB supplies 天馬ゆい
        with her other stage names grouped under one person."""
        from hana.scraper import Scraper
        cfg = tmp_config()
        cfg.providers.enabled = []
        s = Scraper(cfg)
        s.translator._client = httpx.AsyncClient(base_url=cfg.translate.llm_base_url,
                                                 transport=mock_localai({"天馬ゆい": "Yui Tenma", "Yちゃん": "Y-chan"}))
        s.images.fetcher = mock.Mock(http=FakeHttp({}))

        class Official:      # FANZA-style record: title but no actress
            name = "fanza"

            async def fetch(self, cid):
                return _ok("fanza", cid.value, title_original="Yちゃん", title_lang="ja")

        class JavDBStub:
            name = "javdb"

            async def fetch(self, cid):
                return _ok("javdb", cid.value, title_original="Yちゃん", title_lang="ja",
                           people=[{"name": "天馬ゆい", "role": "actor",
                                    "aliases": ["天馬唯", "上川星空", "戸田あおい"]}])
        s._providers = [Official(), JavDBStub()]
        run(s.scrape("GESY-079 Y.mp4"))
        cast = s.db.release_people("GESY-079")
        self.assertEqual([(c["name_ja"], c["name_en"]) for c in cast], [("天馬ゆい", "Yui Tenma")])
        p = s.db.get_person(cast[0]["person_id"])
        self.assertTrue({"天馬唯", "上川星空", "戸田あおい"} <= {a["name"] for a in p["aliases"]})
        run(s.close())


# ---------------------------------------------------------------------------
# merge
# ---------------------------------------------------------------------------
class TestMerge(unittest.TestCase):
    def test_priority_union_provenance(self):
        a = _ok("fanza", "X-1", title_original="A", genres=[{"original": "巨乳", "lang": "ja"}],
                images=[{"kind": "cover", "url": "u1"}])
        b = _ok("javbus", "X-1", title_original="B", release_date="2020-01-01",
                genres=[{"original": "巨乳", "lang": "ja", "en": "Big Tits"}, {"original": "ドラマ", "lang": "ja"}],
                images=[{"kind": "cover", "url": "u2"}])
        m, prov = merge_results([a, b])
        self.assertEqual(m.title_original, "A")
        self.assertEqual(prov["title"], "fanza")
        self.assertEqual(prov["release_date"], "javbus")
        self.assertEqual(m.genres[0]["en"], "Big Tits")
        self.assertEqual(len(m.genres), 2)
        self.assertEqual([i["url"] for i in m.images], ["u1", "u2"])

    def test_images_only_provider_cannot_carry_release(self):
        imgs = _ok("fanza", "X-1", images=[{"kind": "cover", "url": "u"}])
        self.assertEqual(merge_results([imgs]), (None, {}))
        m, _ = merge_results([imgs, _ok("javbus", "X-1", title_original="T")])
        self.assertEqual(m.images[0]["url"], "u")

    def test_all_failed(self):
        bad = ProviderResult(verdict=Verdict.ERROR, canonical_id="X")
        self.assertEqual(merge_results([bad]), (None, {}))


# ---------------------------------------------------------------------------
# translation (mock LocalAI)
# ---------------------------------------------------------------------------
def mock_localai(answers: dict | None = None, models=("Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M",),
                 calls: list | None = None):
    """A fake LocalAI: answers by looking for known source strings."""
    answers = answers or {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": m} for m in models]})
        body = json.loads(request.content)
        prompt = body["messages"][-1]["content"]
        if calls is not None:
            calls.append(body)
        if "JSON object" in prompt:
            tags = json.loads(prompt.rsplit("\n\n", 1)[1])
            out = {t: answers.get(t, "Rare Tag") for t in tags}
            content = "<think>hmm</think>```json\n" + json.dumps(out, ensure_ascii=False) + "\n```"
        else:
            text = prompt.rsplit("\n\n", 1)[1].split("\n(reading")[0]
            content = answers.get(text, "Translated: " + text.encode("unicode_escape").decode()[:20])
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
    return httpx.MockTransport(handler)


def make_translator(cfg, db, transport):
    from hana.translate import Translator
    t = Translator(cfg.translate, db, root_cfg=cfg)
    t._client = httpx.AsyncClient(base_url=cfg.translate.llm_base_url, transport=transport)
    return t


class TestTranslator(unittest.TestCase):
    def setUp(self):
        self.cfg = tmp_config()
        self.db = Database(self.cfg.storage)

    def test_dictionary_first(self):
        calls = []
        t = make_translator(self.cfg, self.db, mock_localai(calls=calls))
        out = run(t.translate_genres(["巨乳", "Big Tits"]))
        self.assertEqual(out, {"巨乳": "Big Tits", "Big Tits": "Big Tits"})
        self.assertEqual(calls, [])

    def test_genre_batch_llm_and_cache(self):
        calls = []
        t = make_translator(self.cfg, self.db, mock_localai({"珍しいタグ": "Rare Tag"}, calls=calls))
        self.assertEqual(run(t.translate_genres(["珍しいタグ"])), {"珍しいタグ": "Rare Tag"})
        self.assertEqual(len(calls), 1)
        self.assertNotIn("system", [m["role"] for m in calls[0]["messages"]])
        self.assertEqual(run(t.translate_genres(["珍しいタグ"])), {"珍しいタグ": "Rare Tag"})
        self.assertEqual(len(calls), 1)  # cached

    def test_title_and_cjk_rejection(self):
        t = make_translator(self.cfg, self.db, mock_localai({"新人NO.1": "Rookie No.1",
                                                             "失敗": "まだ日本語"}))
        self.assertEqual(run(t.translate("新人NO.1")), "Rookie No.1")
        self.assertIsNone(run(t.translate("失敗")))   # model kept answering in Japanese
        self.assertEqual(run(t.translate("Already English")), "Already English")

    def test_name_reply_with_echo_is_cleaned(self):
        """Gemma tends to echo the original: "Shizuha Takimoto (瀧本雫葉)" used
        to be rejected as Japanese, leaving the actress unromanized."""
        t = make_translator(self.cfg, self.db, mock_localai({
            "瀧本雫葉": "Shizuha Takimoto (瀧本雫葉)", "天馬ゆい": "天馬ゆい -> Yui Tenma",
            "楓ふうあ": "Romanized name: fua kaede"}))
        self.assertEqual(run(t.translate("瀧本雫葉", "ja", "name")), "Shizuha Takimoto")
        self.assertEqual(run(t.translate("天馬ゆい", "ja", "name")), "Yui Tenma")
        self.assertEqual(run(t.translate("楓ふうあ", "ja", "name")), "Fua Kaede")
        from hana.translate import clean_name_reply
        self.assertIsNone(clean_name_reply("瀧本雫葉"))
        self.assertIsNone(clean_name_reply("Sure! The romanized name of this actress is X, a star"))

    def test_name_translated_by_meaning_is_rejected(self):
        """小野坂ゆいか came back as "Is Itchy" (ゆいか read as かゆい, itchy).
        The kana must appear in the romanization; a guided retry fixes it."""
        bodies = []

        def handler(request):
            if request.url.path.endswith("/models"):
                return httpx.Response(200, json={"data": [{"id": "m"}]})
            body = json.loads(request.content)
            bodies.append(body["messages"][-1]["content"])
            text = "Yuika Onosaka" if "Yuika" in bodies[-1] else "Is Itchy"
            return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})
        t = make_translator(self.cfg, self.db, httpx.MockTransport(handler))
        self.assertEqual(run(t.translate("小野坂ゆいか", "ja", "name")), "Yuika Onosaka")
        self.assertIn("ゆいか = Yuika", bodies[-1])            # retry carried the reading
        # a bad answer cached by an older version is not served again
        self.db.put_translation("小野坂ゆいか", "name:ja", "Is Itchy", "en", "llm")
        self.assertEqual(run(t.translate("小野坂ゆいか", "ja", "name")), "Yuika Onosaka")

    def test_name_composed_when_model_keeps_translating(self):
        def handler(request):
            if request.url.path.endswith("/models"):
                return httpx.Response(200, json={"data": [{"id": "m"}]})
            prompt = json.loads(request.content)["messages"][-1]["content"]
            text = "Onosaka" if prompt.endswith("\n\n小野坂") else "Is Itchy"
            return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})
        t = make_translator(self.cfg, self.db, httpx.MockTransport(handler))
        self.assertEqual(run(t.translate("小野坂ゆいか", "ja", "name")), "Yuika Onosaka")

    def test_romaji_checks(self):
        from hana.romaji import kana_to_romaji, matches_reading
        from hana.translate import plausible_name
        self.assertEqual(kana_to_romaji("まっちゃ"), "matcha")
        self.assertEqual(kana_to_romaji("しょうこ"), "shouko")
        self.assertTrue(plausible_name("楓ふうあ", "Fua Kaede"))
        self.assertTrue(plausible_name("ゆうり", "Yūri"))
        self.assertTrue(plausible_name("瀧本雫葉", "Shizuha Takimoto"))
        self.assertFalse(plausible_name("瀧本雫葉", "Drop Leaf Takimoto"))   # meaning, not sound
        self.assertTrue(plausible_name("メロディー・雛・マークス", "Melody Hina Marks"))
        self.assertFalse(matches_reading("小野坂ゆいか", "Is Itchy"))

    def test_llm_down_returns_none(self):
        def boom(request):
            raise httpx.ConnectError("down")
        t = make_translator(self.cfg, self.db, httpx.MockTransport(boom))
        self.assertIsNone(run(t.translate("新人")))
        self.assertGreaterEqual(t.stats["llm_failures"], 1)

    def test_reasoning_model_cut_off_then_escalates(self):
        """Gemma-style: small budget -> all tokens spent in `reasoning`,
        empty content, finish_reason=length (as seen on LocalAI)."""
        bodies = []

        def handler(request):
            body = json.loads(request.content)
            bodies.append(body)
            if body["max_tokens"] < 500:
                msg = {"role": "assistant", "content": "", "reasoning": "* Japanese: 巨乳..."}
                return httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": msg}]})
            msg = {"role": "assistant", "content": "Busty Female Teacher", "reasoning": "..."}
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": msg}]})
        t = make_translator(self.cfg, self.db, httpx.MockTransport(handler))
        self.assertEqual(run(t.translate("巨乳の女教師")), "Busty Female Teacher")
        self.assertEqual(bodies[0]["chat_template_kwargs"], {"enable_thinking": False})
        self.assertGreater(bodies[1]["max_tokens"], bodies[0]["max_tokens"])
        # later calls reserve reasoning headroom up front: one request, not two
        n = len(bodies)
        self.assertEqual(run(t.translate("新人女優")), "Busty Female Teacher")
        self.assertEqual(len(bodies), n + 1)

    def test_template_switch_rejected_is_dropped(self):
        bodies = []

        def handler(request):
            body = json.loads(request.content)
            bodies.append(body)
            if "chat_template_kwargs" in body:
                return httpx.Response(400, json={"error": "unknown field"})
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                          "message": {"content": "Rookie"}}]})
        t = make_translator(self.cfg, self.db, httpx.MockTransport(handler))
        self.assertEqual(run(t.translate("新人")), "Rookie")
        self.assertEqual(run(t.translate("新人2")), "Rookie")
        self.assertEqual(sum("chat_template_kwargs" in b for b in bodies), 1)

    def test_unclosed_think_is_not_an_answer(self):
        from hana.translate import _clean_output
        self.assertEqual(_clean_output("<think>still reasoning about 巨乳"), "")

    def test_english_genre_renames(self):
        t = make_translator(self.cfg, self.db, mock_localai())
        self.assertEqual([t.normalize_genre(x) for x in ["Blow", "beautiful girl movie", "Huge Butt", "Creampie"]],
                         ["Blowjob", "Beautiful Girl", "Big Ass", "Creampie"])

    def test_pick_model(self):
        from hana.translate import pick_model
        want = "Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M"
        self.assertEqual(pick_model(want, [want, "other"]), want)
        self.assertEqual(pick_model(want, ["gemma4-12b-qat-uncensored-hauhaucs-balanced-q4_k_m.gguf", "x"]),
                         "gemma4-12b-qat-uncensored-hauhaucs-balanced-q4_k_m.gguf")
        self.assertEqual(pick_model(want, ["llama-3", "gemma4-12b-balanced"]), "gemma4-12b-balanced")

    def test_clean_output(self):
        from hana.translate import _clean_output, _extract_json
        self.assertEqual(_clean_output("<think>x</think>Translation: \"Hello\""), "Hello")
        self.assertEqual(_extract_json("```json\n{\"a\": \"b\"}\n```"), {"a": "b"})


# ---------------------------------------------------------------------------
# images
# ---------------------------------------------------------------------------
def jpeg(w, h, color=(200, 30, 30)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.effect_noise((w, h), 64).convert("RGB").save(buf, "JPEG", quality=95)
    return buf.getvalue()


class FakeHttp:
    def __init__(self, files: dict):
        self.files = files
        self.calls = []

    async def download(self, provider, url, headers=None):
        self.calls.append(url)
        if url not in self.files:
            raise httpx.HTTPStatusError("404", request=None, response=None)
        return self.files[url], url


class TestImages(unittest.TestCase):
    def setUp(self):
        self.cfg = tmp_config()
        self.db = Database(self.cfg.storage)

    def _store(self, files, images):
        from hana.images import ImageStore
        fetcher = mock.Mock()
        fetcher.http = FakeHttp(files)
        store = ImageStore(fetcher, self.db, self.cfg.images)
        rec = RawRecord(provider="x", canonical_id="SSNI-672", images=images)
        return run(store.store(rec)), fetcher.http

    def test_largest_cover_and_crop(self):
        files = {"small": jpeg(400, 269), "big": jpeg(800, 538), "thumb": jpeg(147, 200)}
        imgs, _ = self._store(files, [
            {"kind": "cover", "url": "small"}, {"kind": "cover", "url": "missing", "optional": True},
            {"kind": "cover", "url": "big"}, {"kind": "thumb", "url": "thumb"}])
        by = {i["kind"]: i for i in imgs}
        self.assertEqual((by["fanart"]["width"], by["fanart"]["height"]), (800, 538))
        self.assertEqual((by["poster"]["width"], by["poster"]["height"]), (379, 538))
        self.assertTrue(os.path.exists(by["poster"]["path"]))
        self.assertTrue(by["poster"]["path"].endswith("SSNI-672-poster.jpg"))

    def test_native_portrait_preferred_when_bigger(self):
        files = {"cover": jpeg(800, 538), "poster": jpeg(1000, 1500)}
        imgs, _ = self._store(files, [{"kind": "cover", "url": "cover"},
                                      {"kind": "poster", "url": "poster"}])
        by = {i["kind"]: i for i in imgs}
        self.assertEqual(by["poster"]["height"], 1500)

    def test_placeholder_rejected_and_no_refetch(self):
        files = {"tiny": b"x" * 100, "big": jpeg(800, 538)}
        imgs, http = self._store(files, [{"kind": "cover", "url": "tiny"}, {"kind": "cover", "url": "big"}])
        self.assertEqual({i["kind"] for i in imgs}, {"poster", "fanart"})
        poster = [i for i in imgs if i["kind"] == "poster"][0]
        before = os.path.getmtime(poster["path"])
        files2 = {"big": jpeg(1000, 672)}      # a bigger jacket appears later
        self._store(files2, [{"kind": "cover", "url": "big"}])
        self.assertEqual(os.path.getmtime(poster["path"]), before)   # default kept
        cands = self.db.get_candidates("SSNI-672")
        self.assertEqual(len([c for c in cands if c["kind"] == "fanart"]), 1)  # no duplicates


# ---------------------------------------------------------------------------
# end to end (fake providers + mock LocalAI)
# ---------------------------------------------------------------------------
class TestEndToEnd(unittest.TestCase):
    def test_scrape_suffixed_filename(self):
        from hana.scraper import Scraper
        cfg = tmp_config()
        cfg.providers.enabled = []
        s = Scraper(cfg)
        s.translator._client = httpx.AsyncClient(
            base_url=cfg.translate.llm_base_url,
            transport=mock_localai({"新人NO.1": "Rookie No.1", "珍しいタグ": "Rare Tag",
                                    "三上悠亜": "Yua Mikami", "ずっと会いたかった。": "I always wanted to meet you."}))
        s.images.fetcher = mock.Mock(http=FakeHttp({"c": jpeg(800, 538)}))

        class P:
            name = "fake"

            async def fetch(self, cid):
                return _ok("fake", cid.value, title_original="新人NO.1", title_lang="ja",
                           overview_original="ずっと会いたかった。",
                           studio_original="S1 NO.1 STYLE",
                           genres=[{"original": "巨乳", "lang": "ja"}, {"original": "珍しいタグ", "lang": "ja"},
                                   {"original": "サンプル動画", "lang": "ja"}],
                           people=[{"name": "三上悠亜", "role": "actor", "name_lang": "ja"}],
                           images=[{"kind": "cover", "url": "c"}])
        s._providers = [P()]
        rec = run(s.scrape("hhd800.com@SSNI-672-4K.mp4"))
        self.assertEqual(rec["id"], "SSNI-672")
        self.assertEqual(rec["title_en"], "Rookie No.1")
        self.assertEqual(rec["overview_en"], "I always wanted to meet you.")
        self.assertEqual([g["en"] for g in rec["genres"]], ["Big Tits", "Rare Tag"])  # sample video blocked
        self.assertEqual(rec["people"][0]["name_en"], "Yua Mikami")
        self.assertEqual(rec["studio_label"], "S1 NO.1 STYLE")
        self.assertFalse(rec["pending"])
        self.assertEqual([v["suffix"] for v in s.db.get_variants("SSNI-672")], ["4K"])
        self.assertEqual({i["kind"] for i in s.db.get_images("SSNI-672")}, {"poster", "fanart"})
        # different suffix -> same record, no re-scrape
        rec2 = run(s.scrape("SSNI-672-U"))
        self.assertEqual(rec2["id"], "SSNI-672")
        self.assertEqual(sorted(v["suffix"] for v in s.db.get_variants("SSNI-672")), ["4K", "U"])
        run(s.close())

    def test_llm_down_marks_pending_then_backfills(self):
        from hana.scraper import Scraper
        cfg = tmp_config()
        cfg.providers.enabled = []
        s = Scraper(cfg)

        def boom(request):
            raise httpx.ConnectError("down")
        s.translator._client = httpx.AsyncClient(base_url=cfg.translate.llm_base_url,
                                                 transport=httpx.MockTransport(boom))
        s.images.fetcher = mock.Mock(http=FakeHttp({}))

        class P:
            name = "fake"

            async def fetch(self, cid):
                return _ok("fake", cid.value, title_original="新人NO.1", title_lang="ja")
        s._providers = [P()]
        rec = run(s.scrape("SSNI-672"))
        self.assertTrue(rec["pending"])
        self.assertIsNone(rec["title_en"])
        s.translator._client = httpx.AsyncClient(base_url=cfg.translate.llm_base_url,
                                                 transport=mock_localai({"新人NO.1": "Rookie No.1"}))
        self.assertEqual(run(s.backfill_pending()), 1)
        rec = s.db.get_release("SSNI-672")
        self.assertEqual(rec["title_en"], "Rookie No.1")
        self.assertFalse(rec["pending"])
        run(s.close())


# ---------------------------------------------------------------------------
# people: aliases, grouping, main name
# ---------------------------------------------------------------------------
class TestPeople(unittest.TestCase):
    def _scraper(self, answers=None, overrides=None):
        from hana.scraper import Scraper
        cfg = tmp_config()
        cfg.providers.enabled = []
        cfg.people.gfriends = True           # index injected below, never downloaded
        if overrides is not None:
            path = os.path.join(os.path.dirname(cfg.storage.sqlite_path), "people_aliases.yaml")
            import yaml
            with open(path, "w", encoding="utf-8") as fh:
                yaml.safe_dump(overrides, fh, allow_unicode=True)
            cfg.people.aliases_file = path
        s = Scraper(cfg)
        s.translator._client = httpx.AsyncClient(
            base_url=cfg.translate.llm_base_url,
            transport=mock_localai(answers or {"本庄鈴": "Suzu Honjo", "中谷凛": "Rin Nakatani",
                                               "本条鈴": "Suzu Honjo", "新作": "New Work"}))
        s.images.fetcher = mock.Mock(http=FakeHttp({}))
        # gfriends: photos filed under 本庄鈴 (well known) but none under 中谷凛
        s.people.gfriends._index = {"ja:本庄鈴": [("y-Minnano", "本庄鈴.jpg"), ("y-AVDC", "本庄鈴.jpg")]}
        return s

    @staticmethod
    def _provider(credits_by_id):
        class P:
            name = "fake"

            async def fetch(self, cid):
                return _ok("fake", cid.value, title_original="新作", title_lang="ja",
                           people=[dict(c) for c in credits_by_id[cid.value]])
        return P()

    def test_split_aliases_and_keys(self):
        from hana.people import name_key, split_aliases
        self.assertEqual(split_aliases("本庄鈴（中谷凛）"), ("本庄鈴", ["中谷凛"]))
        self.assertEqual(split_aliases("A (B、C)"), ("A", ["B", "C"]))
        self.assertEqual(name_key("Honjo Suzu"), name_key("Suzu Honjou"))
        self.assertEqual(name_key("本庄 鈴"), name_key("本庄鈴"))

    def test_unromanized_person_is_retried(self):
        """LocalAI unusable at scrape time -> name stays Japanese; the
        backfill sweep romanizes it once the model answers."""
        s = self._scraper(answers={"新作": "New Work", "瀧本雫葉": "瀧本雫葉"})
        s._providers = [self._provider({"ABC-001": [
            {"name": "瀧本雫葉", "role": "actor", "_provider": "javdb"}]})]
        run(s.scrape("ABC-001"))
        pid = s.db.release_people("ABC-001")[0]["person_id"]
        self.assertIsNone(s.db.get_person(pid)["name_en"])
        self.assertEqual(s.db.people_without_english(), [pid])
        s.translator._client = httpx.AsyncClient(
            base_url=s.cfg.translate.llm_base_url,
            transport=mock_localai({"瀧本雫葉": "Shizuha Takimoto"}))
        self.assertEqual(run(s.people.romanize_missing()), 1)
        self.assertEqual(s.db.get_person(pid)["name_en"], "Shizuha Takimoto")
        self.assertEqual(s.db.people_without_english(), [])
        run(s.close())

    def test_meaning_translation_healed_on_people(self):
        """People stored with "Is Itchy" before the check existed are found
        by the romanize sweep and fixed."""
        s = self._scraper(answers={"新作": "New Work", "小野坂ゆいか": "Yuika Onosaka"})
        s._providers = [self._provider({"ABC-002": [
            {"name": "小野坂ゆいか", "role": "actor", "_provider": "javdb"}]})]
        run(s.scrape("ABC-002"))
        pid = s.db.release_people("ABC-002")[0]["person_id"]
        p = s.db.get_person(pid)
        for a in p["aliases"]:
            a["en_llm"] = "Is Itchy"
        p["name_en"] = "Is Itchy"
        s.db.save_person(p, s.people._keys_of(p))
        self.assertEqual(s.db.people_without_english(), [pid])
        self.assertEqual(run(s.people.romanize_missing()), 1)
        self.assertEqual(s.db.get_person(pid)["name_en"], "Yuika Onosaka")
        run(s.close())

    def test_names_capitalised(self):
        from hana.models import tidy_name
        self.assertEqual(tidy_name("Miyagi rie"), "Miyagi Rie")
        self.assertEqual(tidy_name("miru"), "Miru")
        self.assertEqual(tidy_name("AIKA"), "AIKA")
        self.assertEqual(tidy_name("yu-ri Kanda"), "Yu-Ri Kanda")
        self.assertEqual(tidy_name("宮城りえ"), "宮城りえ")
        # a provider's lower-case English name is tidied on the person
        s = self._scraper(answers={"新作": "New Work", "宮城りえ": "Rie Miyagi"})
        s._providers = [self._provider({"ABC-004": [
            {"name": "Miyagi rie", "name_en": "Miyagi rie", "role": "actor", "_provider": "javbus"}]})]
        run(s.scrape("ABC-004"))
        p = s.db.get_person(s.db.release_people("ABC-004")[0]["person_id"])
        self.assertEqual(p["name_en"], "Miyagi Rie")
        # and records stored before the fix are picked up by the sweep
        p["name_en"] = "Miyagi rie"
        s.db.save_person(p, s.people._keys_of(p))
        self.assertEqual(s.db.people_without_english(), [p["person_id"]])
        run(s.people.romanize_missing())
        self.assertEqual(s.db.get_person(p["person_id"])["name_en"], "Miyagi Rie")
        run(s.close())

    def test_titles_use_her_name(self):
        """PFES-094: ThePornDB's English title said "Yuka Onosaka"; the LLM is
        handed her name in Latin letters, and English text is corrected to
        the name Hana shows (the user chose family-first "Onosaka Yuika")."""
        sent = []
        s = self._scraper(answers={"新作": "New Work", "小野坂ゆいか": "Yuika Onosaka"})
        s._providers = [self._provider({"PFES-094": [
            {"name": "小野坂ゆいか", "role": "actor", "_provider": "javbus"}]})]
        run(s.scrape("PFES-094"))
        pid = s.db.release_people("PFES-094")[0]["person_id"]
        s.people.set_primary(pid, None, "Onosaka Yuika")
        s.db.update_fields("PFES-094", title_en="A Man Can Never Say No! Yuka Onosaka, The Sister",
                           overview_en=None)
        with s.db._tx() as c:
            c.execute("UPDATE releases SET title_orig = ?, overview_orig = ? WHERE id = ?",
                      ("男なら絶対断れない！ お姉さん 小野坂ゆいか", "向かいの部屋のお姉さん 小野坂ゆいか", "PFES-094"))
        orig = s.translator._chat

        async def spy(instr, body, max_tokens=None):
            sent.append(body)
            return await orig(instr, body, max_tokens=max_tokens)
        s.translator._chat = spy
        run(s.retranslate("PFES-094"))
        rec = s.db.get_release("PFES-094")
        self.assertEqual(rec["title_en"], "A Man Can Never Say No! Onosaka Yuika, The Sister")
        self.assertTrue(any("Onosaka Yuika" in b and "小野坂ゆいか" not in b for b in sent), sent)
        run(s.close())

    def test_start_085_two_credits_one_person(self):
        """JavBus credits 本庄鈴（中谷凛）, ThePornDB credits Suzu Honjo:
        previously two cast members ("Honjo Nakatani Rin" + "Suzu Honjo")."""
        s = self._scraper()
        s._providers = [self._provider({"START-085": [
            {"name": "本庄鈴（中谷凛）", "role": "actor", "_provider": "javbus",
             "image": "https://www.javbus.com/pics/actress/abc_a.jpg"},
            {"name": "Suzu Honjo", "name_en": "Suzu Honjo", "role": "actor",
             "tpdb_name": "Suzu Honjo", "_provider": "theporndb"}]})]
        run(s.scrape("START-085"))
        cast = s.db.release_people("START-085")
        self.assertEqual(len(cast), 1)
        p = s.db.get_person(cast[0]["person_id"])
        self.assertEqual((p["name_ja"], p["name_en"]), ("本庄鈴", "Suzu Honjo"))
        names = {a["name"] for a in p["aliases"]}
        self.assertTrue({"本庄鈴", "中谷凛", "Suzu Honjo"} <= names)
        sources = [i["source"] for i in p["images"]]
        self.assertIn("https://www.javbus.com/pics/actress/abc_a.jpg", [i["url"] for i in p["images"]])
        self.assertTrue(any(x.startswith("gfriends/") for x in sources))
        run(s.close())

    def test_start_085_garbled_javbus_english_name(self):
        """Real START-085 data: JavBus' English page names 本庄鈴
        "Honjo Nakatani Rin"; ThePornDB credits "Suzu Honjo"."""
        s = self._scraper()
        s._providers = [self._provider({"START-085": [
            {"name": "本庄鈴", "name_en": "Honjo Nakatani Rin", "role": "actor", "_provider": "javbus"},
            {"name": "Suzu Honjo", "name_en": "Suzu Honjo", "role": "actor",
             "tpdb_name": "Suzu Honjo", "_provider": "theporndb"}]})]
        run(s.scrape("START-085"))
        cast = s.db.release_people("START-085")
        self.assertEqual(len(cast), 1)
        self.assertEqual((cast[0]["name_ja"], cast[0]["name_en"]), ("本庄鈴", "Suzu Honjo"))
        p = s.db.get_person(cast[0]["person_id"])
        self.assertNotIn("Honjo Nakatani Rin", json.dumps(p["aliases"], ensure_ascii=False))
        run(s.close())

    def test_bad_stored_record_heals_on_rescrape(self):
        """A person saved by the previous version with the garbled name and a
        separate "Suzu Honjo" record merge into one on a forced re-scrape."""
        s = self._scraper()
        s.db.save_person({"person_id": "pbad", "name_ja": "本庄鈴", "name_en": "Honjo Nakatani Rin",
                          "aliases": [{"name": "本庄鈴", "lang": "ja", "source": "javbus",
                                       "en": "Honjo Nakatani Rin"},
                                      {"name": "Honjo Nakatani Rin", "lang": "en", "source": "javbus"}],
                          "enriched_at": "2026-12-03 01:47:28"},
                         ["ja:本庄鈴", "en:honjo nakatani rin"])
        s.db.save_person({"person_id": "ptpdb", "name_en": "Suzu Honjo",
                          "aliases": [{"name": "Suzu Honjo", "lang": "en", "source": "theporndb"}]},
                         ["en:honjo suzu"])
        s._providers = [self._provider({"START-085": [
            {"name": "本庄鈴", "name_en": "Honjo Nakatani Rin", "role": "actor", "_provider": "javbus"},
            {"name": "Suzu Honjo", "name_en": "Suzu Honjo", "role": "actor",
             "tpdb_name": "Suzu Honjo", "_provider": "theporndb"}]})]
        run(s.scrape("START-085", force=True))
        cast = s.db.release_people("START-085")
        self.assertEqual(len(cast), 1)
        self.assertEqual(cast[0]["name_en"], "Suzu Honjo")
        p = s.db.get_person(cast[0]["person_id"])
        self.assertEqual({a["name"] for a in p["aliases"]}, {"本庄鈴", "Suzu Honjo"})
        self.assertEqual(len([x for x in ("pbad", "ptpdb") if s.db.get_person(x)]), 1)
        run(s.close())

    def test_start_085_kanji_reading_mismatch(self):
        """鈴 reads "Rin" or "Suzu": the LLM said "Rin Honjo", ThePornDB says
        "Suzu Honjo" (what Jellyfin showed as two cast members)."""
        s = self._scraper(answers={"本庄鈴": "Rin Honjo", "新作": "New Work"})
        s._providers = [self._provider({"START-085": [
            {"name": "本庄鈴", "name_en": "Honjo Nakatani Rin", "role": "actor", "_provider": "javbus"},
            {"name": "Suzu Honjo", "name_en": "Suzu Honjo", "role": "actor",
             "tpdb_name": "Suzu Honjo", "_provider": "theporndb"}]})]
        run(s.scrape("START-085"))
        cast = s.db.release_people("START-085")
        self.assertEqual([(c["name_ja"], c["name_en"]) for c in cast], [("本庄鈴", "Suzu Honjo")])
        run(s.close())

    def test_pairing_heals_two_stored_records(self):
        """State left by the previous build: 本庄鈴 saved as "Rin Honjo" and a
        separate ThePornDB "Suzu Honjo" person -> one person after re-scrape."""
        s = self._scraper(answers={"本庄鈴": "Rin Honjo", "新作": "New Work"})
        s.db.save_person({"person_id": "pjav", "name_ja": "本庄鈴", "name_en": "Rin Honjo",
                          "aliases": [{"name": "本庄鈴", "lang": "ja", "source": "javbus",
                                       "en_llm": "Rin Honjo"}],
                          "enriched_at": "2026-12-03 02:10:00"}, ["ja:本庄鈴"])
        s.db.save_person({"person_id": "ptpdb", "name_en": "Suzu Honjo",
                          "aliases": [{"name": "Suzu Honjo", "lang": "en", "source": "theporndb"}]},
                         ["en:honjo suzu"])
        s._providers = [self._provider({"START-085": [
            {"name": "本庄鈴", "name_en": "Honjo Nakatani Rin", "role": "actor", "_provider": "javbus"},
            {"name": "Suzu Honjo", "name_en": "Suzu Honjo", "role": "actor",
             "tpdb_name": "Suzu Honjo", "_provider": "theporndb"}]})]
        run(s.scrape("START-085", force=True))
        cast = s.db.release_people("START-085")
        self.assertEqual(len(cast), 1)
        self.assertEqual(cast[0]["name_en"], "Suzu Honjo")
        self.assertEqual(len([x for x in ("pjav", "ptpdb") if s.db.get_person(x)]), 1)
        run(s.close())

    def test_pairing_by_surname_with_two_actresses(self):
        s = self._scraper(answers={"本庄鈴": "Rin Honjo", "三上悠亜": "Yua Mikami", "新作": "New Work"})
        s._providers = [self._provider({"ABC-123": [
            {"name": "本庄鈴", "role": "actor"}, {"name": "三上悠亜", "role": "actor"},
            {"name": "Yua Mikami", "name_en": "Yua Mikami", "tpdb_name": "Yua Mikami", "role": "actor"},
            {"name": "Suzu Honjo", "name_en": "Suzu Honjo", "tpdb_name": "Suzu Honjo", "role": "actor"}]})]
        run(s.scrape("ABC-123"))
        cast = {c["name_ja"]: c["name_en"] for c in s.db.release_people("ABC-123")}
        self.assertEqual(cast, {"本庄鈴": "Suzu Honjo", "三上悠亜": "Yua Mikami"})
        run(s.close())

    def test_no_pairing_when_ambiguous(self):
        """Two Japanese credits, one unrelated English credit: don't guess."""
        s = self._scraper(answers={"本庄鈴": "Rin Honjo", "三上悠亜": "Yua Mikami", "新作": "New Work"})
        s._providers = [self._provider({"ABC-124": [
            {"name": "本庄鈴", "role": "actor"}, {"name": "三上悠亜", "role": "actor"},
            {"name": "Ken Tanaka", "name_en": "Ken Tanaka", "tpdb_name": "Ken Tanaka", "role": "actor"}]})]
        run(s.scrape("ABC-124"))
        self.assertEqual(len(s.db.release_people("ABC-124")), 3)
        run(s.close())

    def test_old_name_release_joins_and_shows_main_name(self):
        s = self._scraper()
        s._providers = [self._provider({
            "ABC-001": [{"name": "中谷凛", "role": "actor"}],
            "START-085": [{"name": "本庄鈴（中谷凛）", "role": "actor"}]})]
        run(s.scrape("ABC-001"))
        run(s.scrape("START-085"))
        a = s.db.release_people("ABC-001")
        b = s.db.release_people("START-085")
        self.assertEqual(a[0]["person_id"], b[0]["person_id"])
        self.assertEqual(a[0]["credited"], "中谷凛")       # what the release said
        self.assertEqual(a[0]["name_ja"], "本庄鈴")        # her best-known name
        run(s.close())

    def test_homophones_stay_separate(self):
        """本庄鈴 and 本条鈴 both romanize to "Suzu Honjo" — different people."""
        s = self._scraper()
        s._providers = [self._provider({
            "AAA-001": [{"name": "本庄鈴", "role": "actor"}],
            "BBB-002": [{"name": "本条鈴", "role": "actor"}]})]
        run(s.scrape("AAA-001"))
        run(s.scrape("BBB-002"))
        self.assertNotEqual(s.db.release_people("AAA-001")[0]["person_id"],
                            s.db.release_people("BBB-002")[0]["person_id"])
        run(s.close())

    def test_user_override_groups_and_pins_main_name(self):
        s = self._scraper(overrides=[{"primary": "中谷凛", "name_en": "Rin Nakatani",
                                      "aliases": ["本庄鈴"]}])
        s._providers = [self._provider({
            "AAA-001": [{"name": "本庄鈴", "role": "actor"}],
            "BBB-002": [{"name": "中谷凛", "role": "actor"}]})]
        run(s.scrape("AAA-001"))
        run(s.scrape("BBB-002"))
        a, b = s.db.release_people("AAA-001")[0], s.db.release_people("BBB-002")[0]
        self.assertEqual(a["person_id"], b["person_id"])
        self.assertEqual((a["name_ja"], a["name_en"]), ("中谷凛", "Rin Nakatani"))
        run(s.close())

    def test_manual_merge_and_primary(self):
        s = self._scraper()
        s._providers = [self._provider({
            "AAA-001": [{"name": "本庄鈴", "role": "actor"}],
            "BBB-002": [{"name": "中谷凛", "role": "actor"}]})]
        run(s.scrape("AAA-001"))
        run(s.scrape("BBB-002"))
        ida = s.db.release_people("AAA-001")[0]["person_id"]
        idb = s.db.release_people("BBB-002")[0]["person_id"]
        merged = s.people.merge([idb, ida], primary=ida)
        self.assertEqual(s.db.release_people("BBB-002")[0]["person_id"], ida)
        self.assertIsNone(s.db.get_person(idb))
        p = s.people.set_primary(ida, "本庄鈴", "Suzu Honjo")
        self.assertTrue(p["locked"])
        self.assertIn("中谷凛", {a["name"] for a in merged["aliases"]})
        run(s.close())

    def test_javdb_tags_merge_with_other_providers(self):
        """JavDB says "Blow", JavBus says フェラ (-> Blowjob): one genre."""
        s = self._scraper()

        class P:
            name = "fake"

            async def fetch(self, cid):
                return _ok("fake", cid.value, title_original="新作", title_lang="ja",
                           genres=[{"original": "フェラ", "lang": "ja"},
                                   {"original": "Blow", "lang": "en", "en": "Blow"},
                                   {"original": "Beautiful Girl Movie", "lang": "en", "en": "Beautiful Girl Movie"}])
        s._providers = [P()]
        rec = run(s.scrape("GESY-079"))
        self.assertEqual([g["en"] for g in rec["genres"]], ["Blowjob", "Beautiful Girl"])
        run(s.close())

    def test_stashdb_photos_and_aliases(self):
        s = self._scraper()
        s.cfg.people.stashdb_api_key = "key"
        sent = {}

        class Resp:
            status_code = 200

            def json(self):
                return {"data": {"searchPerformer": [
                    {"id": "x", "name": "Yui Tenma", "aliases": ["天馬ゆい", "Aoi Toda", "戸田あおい"],
                     "images": [{"url": "https://cdn.stashdb.org/a.jpg", "width": 600, "height": 900},
                                {"url": "https://cdn.stashdb.org/b.jpg", "width": 800, "height": 1200}]}]}}

        async def post(provider, url, headers=None, json=None, data=None):
            sent.update(headers=headers, body=json)
            return Resp()
        s.people.http = mock.Mock(post=post)
        s._providers = [self._provider({"GESY-079": [{"name": "天馬ゆい", "role": "actor"}]})]
        run(s.scrape("GESY-079"))
        p = s.db.get_person(s.db.release_people("GESY-079")[0]["person_id"])
        stash = [i for i in p["images"] if i["source"] == "stashdb"]
        self.assertEqual([i["height"] for i in stash], [900, 1200])
        self.assertIn("戸田あおい", {a["name"] for a in p["aliases"]})
        self.assertEqual(sent["headers"]["ApiKey"], "key")
        self.assertIn("searchPerformer", sent["body"]["query"])
        run(s.close())

    def test_stashdb_romaji_only_performer(self):
        """StashDB often has no Japanese alias: the Japanese search finds
        nothing, the romanized search finds a JP performer -> accepted. A
        same-named non-Japanese performer is not."""
        s = self._scraper(answers={"新作": "New Work", "瀧本雫葉": "Shizuha Takimoto"})
        s.cfg.people.stashdb_api_key = "key"
        terms = []

        class Resp:
            status_code = 200

            def __init__(self, hits):
                self.hits = hits

            def json(self):
                return {"data": {"searchPerformer": self.hits}}

        async def post(provider, url, headers=None, json=None, data=None):
            t = json["variables"]["t"]
            terms.append(t)
            if t != "Shizuha Takimoto":
                return Resp([])
            return Resp([
                {"id": "us", "name": "Shizuha Takimoto", "aliases": [], "country": "US",
                 "images": [{"url": "https://cdn.stashdb.org/wrong.jpg"}]},
                {"id": "jp", "name": "Shizuha Takimoto", "aliases": ["Shizuha"], "country": "JP",
                 "images": [{"url": "https://cdn.stashdb.org/right.jpg", "width": 600, "height": 900}]}])
        s.people.http = mock.Mock(post=post)
        s._providers = [self._provider({"ABC-003": [{"name": "瀧本雫葉", "role": "actor"}]})]
        run(s.scrape("ABC-003"))
        p = s.db.get_person(s.db.release_people("ABC-003")[0]["person_id"])
        self.assertEqual(terms[:2], ["瀧本雫葉", "Shizuha Takimoto"])
        self.assertEqual([i["url"] for i in p["images"] if i["source"] == "stashdb"],
                         ["https://cdn.stashdb.org/right.jpg"])
        run(s.close())

    def test_stashdb_debug_endpoint(self):
        from fastapi.testclient import TestClient
        import yaml
        cfg = tmp_config()
        cfg_path = os.path.join(os.path.dirname(cfg.storage.sqlite_path), "c.yaml")
        with open(cfg_path, "w") as fh:
            yaml.safe_dump({"storage": {"sqlite_path": cfg.storage.sqlite_path},
                            "images": {"dir": cfg.images.dir},
                            "translate": {"enabled": False},
                            "people": {"gfriends": False},
                            "providers": {"enabled": [], "use_browser": False}}, fh)
        with mock.patch.dict(os.environ, {"HANA_CONFIG": cfg_path}):
            from hana.api import app, _state
            with TestClient(app) as client:
                s = _state["scraper"]
                s.cfg.people.stashdb_api_key = ""
                self.assertIn("not set", client.get("/v1/debug/stashdb?name=x").json()["error"])
                self.assertFalse(client.get("/health").json()["configured"]["stashdb"])
                s.cfg.people.stashdb_api_key = "k"

                class Resp:
                    status_code = 403
                    text = "<html>Just a moment...</html>"

                async def post(*a, **k):
                    return Resp()
                s.people.http = mock.Mock(post=post)
                out = client.get("/v1/debug/stashdb", params={"name": "Yui Tenma"}).json()
                self.assertEqual(out["searches"][0]["status"], 403)
                self.assertIn("Just a moment", out["searches"][0]["error"])

    def test_tpdb_performer_aliases_link_records(self):
        """ThePornDB performer search returns aliases -> two records merge."""
        s = self._scraper()
        s.cfg.providers.tpdb_token = "tok"

        class Resp:
            status_code = 200

            def json(self):
                return {"data": [{"id": 77, "name": "Suzu Honjo", "aliases": ["Rin Nakatani", "中谷凛"],
                                  "image": "https://cdn.tpdb/suzu.jpg", "posters": [{"url": "https://cdn.tpdb/p1.jpg"}]}]}

        async def get(provider, url, headers=None, params=None):
            return Resp()
        s.people.http = mock.Mock(get=get)
        s._providers = [self._provider({
            "AAA-001": [{"name": "中谷凛", "role": "actor"}],
            "BBB-002": [{"name": "本庄鈴", "name_en": "Suzu Honjo", "role": "actor", "_provider": "javbus"}]})]
        run(s.scrape("AAA-001"))
        run(s.scrape("BBB-002"))
        a, b = s.db.release_people("AAA-001")[0], s.db.release_people("BBB-002")[0]
        self.assertEqual(a["person_id"], b["person_id"])
        p = s.db.get_person(a["person_id"])
        self.assertEqual(p["name_en"], "Suzu Honjo")
        self.assertIn("https://cdn.tpdb/p1.jpg", [i["url"] for i in p["images"]])
        run(s.close())


# ---------------------------------------------------------------------------
# config / db / api
# ---------------------------------------------------------------------------
class TestConfig(unittest.TestCase):
    def test_defaults(self):
        c = Config()
        self.assertEqual(c.net.proxy, "")
        self.assertIn("Gemma4", c.translate.llm_model)

    def test_env_overrides(self):
        env = {"HANA_PROXY": "http://gluetun:8888", "HANA_LLM_URL": "http://10.0.0.5:8080/v1/",
               "HANA_LLM_MODEL": "m", "HANA_TRANSLATE": "0",
               "HANA_PROVIDERS": "javbus, fanza", "TPDB_TOKEN": "tok",
               "HANA_CONFIG": "/nonexistent.yaml"}
        with mock.patch.dict(os.environ, env, clear=False):
            c = load()
        self.assertEqual(c.net.proxy, "http://gluetun:8888")
        self.assertEqual(c.translate.llm_base_url, "http://10.0.0.5:8080/v1")
        self.assertFalse(c.translate.enabled)
        self.assertEqual(c.providers.enabled, ["javbus", "fanza"])
        self.assertEqual(c.providers.tpdb_token, "tok")

    def test_yaml_and_genre_dict_resolution(self):
        from hana.config import resolve_path
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        c = load(os.path.join(root, "config.yaml"))
        self.assertEqual(c.net.proxy, "")
        self.assertIsNotNone(resolve_path(c, c.translate.genre_dict))
        self.assertIsInstance(c.images.kinds, tuple)


class TestDatabase(unittest.TestCase):
    def test_migration_from_v1_schema(self):
        import sqlite3
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE releases (id TEXT PRIMARY KEY, title_orig TEXT, title_lang TEXT, "
                    "title_en TEXT, studio_orig TEXT, studio_label TEXT, release_date TEXT, "
                    "overview_orig TEXT, overview_en TEXT, director TEXT, runtime TEXT, "
                    "genres_json TEXT, people_json TEXT, merged_json TEXT, fetched_at TEXT, updated_at TEXT)")
        con.execute("INSERT INTO releases (id, title_orig) VALUES ('A-1', 't')")
        con.commit()
        con.close()
        cfg = tmp_config()
        cfg.storage.sqlite_path = path
        db = Database(cfg.storage)
        rec = db.get_release("A-1")
        self.assertEqual(rec["title_orig"], "t")
        self.assertIn("series_en", rec)
        self.assertFalse(rec["pending"])


class TestApi(unittest.TestCase):
    def test_endpoints(self):
        from fastapi.testclient import TestClient
        cfg = tmp_config()
        cfg_path = os.path.join(os.path.dirname(cfg.storage.sqlite_path), "c.yaml")
        import yaml
        with open(cfg_path, "w") as fh:
            yaml.safe_dump({"storage": {"sqlite_path": cfg.storage.sqlite_path},
                            "images": {"dir": cfg.images.dir},
                            "translate": {"enabled": False, "backfill_interval": 0},
                            "providers": {"enabled": [], "use_browser": False}}, fh)
        with mock.patch.dict(os.environ, {"HANA_CONFIG": cfg_path}):
            from hana.api import app, _state
            with TestClient(app) as client:
                self.assertEqual(client.get("/health").json()["status"], "ok")
                r = client.get("/v1/ids", params={"raw": "hhd800.com@SSNI-672-LTX-4K.mp4"}).json()
                self.assertEqual((r["canonical_id"], r["suffixes"]), ("SSNI-672", ["LTX", "4K"]))
                self.assertEqual(client.get("/v1/ids", params={"raw": "nothing"}).status_code, 404)
                self.assertEqual(client.get("/v1/releases/SSNI-672").status_code, 404)
                s = _state["scraper"]
                s.db.upsert_release(RawRecord(provider="x", canonical_id="SSNI-672",
                                              title_original="新人"), {}, extra={"title_en": "Rookie"})
                s.db.upsert_image("SSNI-672", "poster", path=os.path.join(cfg.images.dir, "SSNI-672-poster.jpg"),
                                  url=None, content_hash="h", width=379, height=538, provider="x")
                rec = client.get("/v1/releases/SSNI-672U").json()
                self.assertEqual(rec["title"], "Rookie")
                self.assertTrue(rec["images"][0]["url"].endswith("/images/SSNI-672-poster.jpg"))
                self.assertEqual(client.get("/v1/search", params={"q": "Rookie"}).json()["results"][0]["id"],
                                 "SSNI-672")
                self.assertEqual(client.get("/images/..%2F..%2Fetc%2Fpasswd").status_code, 404)
                self.assertEqual(client.get("/v1/debug/nope/SSNI-672").status_code, 404)

                # candidates: jacket -> fanart + cropped poster, served via Hana
                s.images.fetcher = mock.Mock(http=FakeHttp({"jacket": jpeg(800, 538)}))
                run(s.images.store(RawRecord(provider="x", canonical_id="SSNI-672",
                                             images=[{"kind": "cover", "url": "jacket"},
                                                     {"kind": "sample", "url": "shot1"}])))
                c = client.get("/v1/releases/SSNI-672/candidates").json()
                kinds = sorted((x["kind"], x["cropped"]) for x in c["candidates"])
                self.assertEqual(kinds, [("fanart", False), ("poster", True), ("sample", False)])
                crop = [x for x in c["candidates"] if x["cropped"]][0]
                r = client.get(crop["url"].replace("http://testserver", ""))
                self.assertEqual(r.status_code, 200)
                from PIL import Image
                self.assertEqual(Image.open(io.BytesIO(r.content)).size, (379, 538))
                sel = client.post("/v1/releases/SSNI-672/images/select",
                                  json={"candidate_id": crop["id"]}).json()
                self.assertIn("poster", [i["kind"] for i in sel["images"]])

                # people
                s.db.save_person({"person_id": "p1", "name_ja": "本庄鈴", "name_en": "Suzu Honjo",
                                  "aliases": [{"name": "本庄鈴", "lang": "ja"},
                                              {"name": "中谷凛", "lang": "ja"}]},
                                 ["ja:本庄鈴", "ja:中谷凛"])
                s.db.set_release_people("SSNI-672", [("p1", "actor", "中谷凛")])
                rec = client.get("/v1/releases/SSNI-672").json()
                self.assertEqual(rec["people"][0]["name_en"], "Suzu Honjo")
                self.assertEqual(rec["people"][0]["credited"], "中谷凛")
                found = client.get("/v1/people", params={"name": "中谷凛"}).json()["results"]
                self.assertEqual(found[0]["person_id"], "p1")
                self.assertEqual(found[0]["also_known_as"], ["中谷凛"])
                found = client.get("/v1/people", params={"name": "Suzu Honjo"}).json()["results"]
                self.assertEqual(found[0]["person_id"], "p1")

                # her solo release's jacket is offered as a photo
                os.makedirs(cfg.images.dir, exist_ok=True)
                poster = os.path.join(cfg.images.dir, "SSNI-672-poster.jpg")
                if not os.path.exists(poster):
                    open(poster, "wb").write(jpeg(379, 538))
                person = client.get("/v1/people/p1").json()
                lib = [i for i in person["images"] if i["source"].startswith("library/")]
                self.assertEqual(lib[0]["source"], "library/SSNI-672")
                self.assertTrue(lib[0]["proxy_url"].endswith("/images/SSNI-672-poster.jpg"))

                job = client.post("/v1/maintenance", json={"retranslate": True}).json()
                self.assertEqual(job["started"], ["retranslate"])
                self.assertFalse(client.get("/v1/stats").json()["jobs"]["retranslate"]["running"])

                # alias editing: link a bad Jellyfin name to her, refuse names owned by others
                s.db.save_person({"person_id": "p2", "name_ja": "小野坂ゆいか", "name_en": "Yuika Onosaka",
                                  "aliases": [{"name": "小野坂ゆいか", "lang": "ja", "en_llm": "Yuika Onosaka"}]},
                                 ["ja:小野坂ゆいか"])
                r = client.post("/v1/people/p2/aliases", json={"add": ["Is Itchy", "中谷凛"]}).json()
                self.assertIn("Is Itchy", r["also_known_as"])
                self.assertEqual([(c["name"], c["person_id"]) for c in r["conflicts"]], [("中谷凛", "p1")])
                found = client.get("/v1/people", params={"name": "Is Itchy"}).json()["results"]
                self.assertEqual(found[0]["person_id"], "p2")
                self.assertEqual(found[0]["name_en"], "Yuika Onosaka")         # alias, not main name
                hits = client.get("/v1/people", params={"q": "Onosaka Yuika"}).json()["results"]
                self.assertEqual([h["person_id"] for h in hits], ["p2"])
                # removing a name unlinks it and keeps it out of later lookups
                r = client.post("/v1/people/p2/aliases", json={"remove": ["Is Itchy"]}).json()
                self.assertNotIn("Is Itchy", r["also_known_as"])
                self.assertEqual(client.get("/v1/people", params={"name": "Is Itchy"}).json()["results"], [])
                p2 = s.db.get_person("p2")
                s.people._add_alias(p2, "Is Itchy", "en", "javbus")              # a provider offers it again
                self.assertNotIn("is itchy", " ".join(s.people._keys_of(p2)))
                self.assertEqual(client.post("/v1/people/p2/aliases",
                                             json={"remove": ["小野坂ゆいか"]}).status_code, 400)
                page = client.get("/people")
                self.assertEqual(page.status_code, 200)
                self.assertIn("Hana", page.text)


if __name__ == "__main__":
    unittest.main()
