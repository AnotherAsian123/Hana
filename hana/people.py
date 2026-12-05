"""People: one record per real performer, with every stage name grouped.

JAV performers change names when they move agency or studio, so the same
person can be credited as 本庄鈴 on one release and 中谷凛 on another,
romanized as "Suzu Honjo", "Honjo Suzu" or "Rin Nakatani". Hana keeps one
person per human being:

Grouping evidence (any one links two names to the same person):
  * provider credits that carry the alias inline: ``本庄鈴（中谷凛）``,
    ``Suzu Honjo (Rin Nakatani)``, ``旧名: ...``
  * ThePornDB performer records (canonical name + ``aliases`` list)
  * romanizations that differ only in order/long vowels
    (``Honjo Suzu`` == ``Suzu Honjou`` == ``Suzu Honjo``)
  * the user's ``people_aliases.yaml`` (always wins; also pins the main name)

Main ("best-known") name, unless pinned by the user:
  score = 3 x number of gfriends photo sources filed under that name
        + number of releases in your library credited with it
        + 5 if it is ThePornDB's canonical name
  ties -> the name on the most recent release (the current stage name).

Photos (several per person, chosen in Jellyfin "Edit images"):
  * gfriends (github.com/gfriends/gfriends) — ~100k JAV actress portraits
    indexed by Japanese name, often several sources per actress
  * ThePornDB performer images / posters (needs a token)
  * JavBus avatars from the release page
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
import unicodedata
from typing import Any, Iterable, Optional
from urllib.parse import quote

from .config import Config
from .db import Database
from .httpclient import HttpClient
from .models import has_cjk, tidy_name
from .translate import plausible_name

log = logging.getLogger("hana.people")

GFRIENDS_RAW = "https://raw.githubusercontent.com/gfriends/gfriends/master"
TPDB_API = "https://api.theporndb.net"

# preferred gfriends source folders (usually largest / cleanest portraits)
_GF_PREFERRED = ("y-Minnano", "y-AVDC", "z-DMM(骑)", "z-DMM(步)", "9-AVDBS", "9-Javrave")

_PAREN = re.compile(r"\s*[（(\[【]([^）)\]】]+)[）)\]】]\s*")
_ALIAS_SPLIT = re.compile(r"\s*[、,，/／;；]\s*")
_ALIAS_PREFIX = re.compile(r"^(?:旧名|旧芸名|旧|別名|元|a\.?k\.?a\.?|aka|formerly|ex)\s*[:：.\-]?\s*", re.I)


# ---------------------------------------------------------------------------
# name helpers
# ---------------------------------------------------------------------------

def split_aliases(raw: str) -> tuple[str, list[str]]:
    """``本庄鈴（中谷凛）`` -> (``本庄鈴``, [``中谷凛``]).

    Handles full/half-width brackets, several aliases in one bracket
    (``A（B、C）``) and prefixes such as ``旧名:``.
    """
    raw = unicodedata.normalize("NFKC", raw or "").strip()
    aliases: list[str] = []
    for m in _PAREN.finditer(raw):
        for part in _ALIAS_SPLIT.split(m.group(1)):
            part = _ALIAS_PREFIX.sub("", part).strip()
            if part and len(part) <= 40:
                aliases.append(part)
    primary = _PAREN.sub(" ", raw).strip()
    if not primary and aliases:
        primary = aliases.pop(0)
    return primary, [a for a in aliases if a != primary]


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def _romaji_token(t: str) -> str:
    t = re.sub(r"[^a-z]", "", t.lower())
    # long-vowel spellings: Honjou / Honjō / Honjoh / Honjoo -> honjo
    t = re.sub(r"(?<=o)u|(?<=o)h(?![aeiou])|(?<=o)o|(?<=u)u", "", t)
    return t


def name_key(name: str) -> Optional[str]:
    """Script-aware normalized key used to recognise the same name.

    Japanese: NFKC, no spaces/dots. Latin: lower-case, long vowels folded,
    tokens *sorted* so given/family order does not matter.
    """
    if not name or not name.strip():
        return None
    n = unicodedata.normalize("NFKC", name).strip()
    if has_cjk(n):
        return "ja:" + re.sub(r"[\s・･.·]", "", n)
    toks = [_romaji_token(t) for t in re.split(r"[\s\-_.]+", _strip_accents(n)) if t]
    toks = [t for t in toks if t]
    return ("en:" + " ".join(sorted(toks))) if toks else None


def plausible_romanization(en: Optional[str], *checks: Optional[str]) -> bool:
    """Is a provider-supplied English name believable for this person?

    Rejects obviously garbled names: 3+ words that match none of the
    ``checks`` (our own romanization, ThePornDB's name). e.g. JavBus' English
    page renders 本庄鈴 (formerly 中谷凛) as "Honjo Nakatani Rin".
    """
    if not en or has_cjk(en):
        return False
    k = name_key(en)
    if k and any(k == name_key(c or "") for c in checks if c):
        return True
    words = [w for w in re.split(r"[\s\-_.]+", en.strip()) if w]
    return len(words) <= 2


def _new_id(seed: str) -> str:
    return "p" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]


def image_id(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# gfriends index
# ---------------------------------------------------------------------------

class GfriendsIndex:
    """Lazy, disk-cached copy of gfriends' Filetree.json (name -> files)."""

    def __init__(self, http: HttpClient, cache_path: str, refresh_days: int = 7):
        self.http = http
        self.cache_path = cache_path
        self.refresh_days = refresh_days
        self._index: Optional[dict[str, list[tuple[str, str]]]] = None
        self._lock = asyncio.Lock()
        self._failed_at = 0.0

    def _build(self, data: dict) -> dict[str, list[tuple[str, str]]]:
        idx: dict[str, list[tuple[str, str]]] = {}
        for company, files in (data.get("Content") or {}).items():
            for key, real in files.items():
                name = key.rsplit(".", 1)[0]
                k = name_key(name)
                if k:
                    idx.setdefault(k, []).append((company, real.split("?", 1)[0]))
        for k, lst in idx.items():
            lst.sort(key=lambda cf: (_GF_PREFERRED.index(cf[0]) if cf[0] in _GF_PREFERRED else 99))
        return idx

    async def _load(self) -> dict[str, list[tuple[str, str]]]:
        if self._index is not None:
            return self._index
        async with self._lock:
            if self._index is not None:
                return self._index
            fresh = os.path.exists(self.cache_path) and (
                time.time() - os.path.getmtime(self.cache_path) < self.refresh_days * 86400)
            if not fresh and time.time() - self._failed_at > 3600:
                try:
                    body, _ = await self.http.download("gfriends", f"{GFRIENDS_RAW}/Filetree.json")
                    json.loads(body)          # validate before replacing the cache
                    os.makedirs(os.path.dirname(self.cache_path) or ".", exist_ok=True)
                    tmp = self.cache_path + ".part"
                    with open(tmp, "wb") as fh:
                        fh.write(body)
                    os.replace(tmp, self.cache_path)
                except Exception as exc:
                    self._failed_at = time.time()
                    log.warning("gfriends index download failed: %s", exc)
            data: dict = {}
            if os.path.exists(self.cache_path):
                try:
                    with open(self.cache_path, "r", encoding="utf-8") as fh:
                        data = json.load(fh)
                except Exception as exc:  # pragma: no cover
                    log.warning("gfriends cache unreadable: %s", exc)
            self._index = self._build(data)
            log.info("gfriends index: %d names", len(self._index))
            return self._index

    async def lookup(self, name: str) -> list[dict]:
        k = name_key(name)
        if not k or not k.startswith("ja:"):
            return []
        idx = await self._load()
        return [{"url": f"{GFRIENDS_RAW}/Content/{quote(company)}/{quote(fname)}",
                 "source": f"gfriends/{company}"} for company, fname in idx.get(k, [])]

    async def count(self, name: str) -> int:
        k = name_key(name)
        if not k:
            return 0
        return len((await self._load()).get(k, []))


# ---------------------------------------------------------------------------
# people service
# ---------------------------------------------------------------------------

class PeopleService:
    def __init__(self, cfg: Config, db: Database, http: HttpClient, translator=None):
        self.cfg = cfg
        self.db = db
        self.http = http
        self.translator = translator
        pc = cfg.people
        cache = os.path.join(os.path.dirname(cfg.storage.sqlite_path) or ".", "gfriends-filetree.json")
        self.gfriends = GfriendsIndex(http, cache, pc.gfriends_refresh_days) if pc.gfriends else None
        self.overrides = self._load_overrides()
        self._lock = asyncio.Lock()

    # ---- overrides file ----------------------------------------------

    def _load_overrides(self) -> list[dict]:
        from .config import resolve_path
        path = resolve_path(self.cfg, self.cfg.people.aliases_file) if self.cfg.people.aliases_file else None
        if not path:
            return []
        try:
            import yaml
            with open(path, "r", encoding="utf-8") as fh:
                data = yaml.safe_load(fh) or []
        except Exception as exc:
            log.warning("could not read %s: %s", path, exc)
            return []
        groups = []
        for g in data if isinstance(data, list) else []:
            if not isinstance(g, dict) or not g.get("primary"):
                continue
            names = [g["primary"], *(g.get("aliases") or [])]
            if g.get("name_en"):
                names.append(g["name_en"])
            groups.append({"primary": g["primary"], "name_en": g.get("name_en"),
                           "keys": {k for k in (name_key(n) for n in names) if k},
                           "names": names})
        log.info("loaded %d people alias groups from %s", len(groups), path)
        return groups

    def _override_for(self, keys: Iterable[str]) -> Optional[dict]:
        ks = set(keys)
        for g in self.overrides:
            if g["keys"] & ks:
                return g
        return None

    # ---- resolution ---------------------------------------------------

    @staticmethod
    def _names_of(entry: dict) -> tuple[list[str], list[str]]:
        """(japanese names, *authoritative* latin names) of a credit. An
        English name the LLM produced is not authoritative (homophones:
        本庄鈴 and 本条鈴 both romanize to "Suzu Honjo")."""
        ja, en = [], []
        for n in [entry.get("name"), *(entry.get("aliases") or [])]:
            if n:
                (ja if has_cjk(n) else en).append(n)
        provider_en = [] if entry.get("name_en_llm") else [entry.get("name_en")]
        provider_en = [n for n in provider_en if plausible_romanization(
            n, entry.get("romaji_llm"), entry.get("tpdb_name"))]
        provider_en.append(entry.get("tpdb_name"))
        for n in [*provider_en, *(entry.get("aliases_en") or []), *(entry.get("tpdb_aliases") or [])]:
            if n and not has_cjk(n):
                en.append(n)
        for n in entry.get("tpdb_aliases") or []:
            if n and has_cjk(n):
                ja.append(n)
        return ja, en

    @staticmethod
    def _weak_key(entry: dict) -> Optional[str]:
        """LLM romanization: only used to group credits within one release."""
        if entry.get("romaji_llm"):
            return name_key(entry["romaji_llm"])
        return name_key(entry.get("name_en") or "") if entry.get("name_en_llm") else None

    def _group_entries(self, entries: list[dict]) -> list[list[dict]]:
        """Union credits of one release (same role) that share any name,
        including LLM romanizations — safe within a single cast list."""
        groups: list[dict] = []          # {"role", "keys", "entries"}
        for e in entries:
            role = e.get("role") or "actor"
            ja, en = self._names_of(e)
            ks = {k for k in (name_key(n) for n in ja + en) if k}
            wk = self._weak_key(e)
            if wk:
                ks.add(wk)
            hits = [g for g in groups if g["role"] == role and g["keys"] & ks]
            if not hits:
                groups.append({"role": role, "keys": set(ks), "entries": [e]})
                continue
            first = hits[0]
            first["keys"] |= ks
            first["entries"].append(e)
            for g in hits[1:]:
                first["keys"] |= g["keys"]
                first["entries"] += g["entries"]
                groups.remove(g)
        self._pair_latin_credits(groups)
        return [g["entries"] for g in groups]

    @staticmethod
    def _tokens(names: Iterable[Optional[str]]) -> set[str]:
        out = set()
        for n in names:
            if n and not has_cjk(n):
                for t in re.split(r"[\s\-_.]+", _strip_accents(n)):
                    t = _romaji_token(t)
                    if len(t) >= 3:
                        out.add(t)
        return out

    def _pair_latin_credits(self, groups: list[dict]) -> None:
        """Link English-only credits (ThePornDB) to Japanese credits of the
        same release when the romanizations differ — e.g. 鈴 read "Rin" by
        the LLM but "Suzu" by ThePornDB (本庄鈴 = "Suzu Honjo").

        Within one role: a latin credit joins the single Japanese credit that
        shares a name token (usually the family name); failing that, if each
        side has exactly one credit, they are the same person.
        """
        def is_ja(g):
            return any(has_cjk(e.get("name")) for e in g["entries"])

        for role in {g["role"] for g in groups}:
            ja = [g for g in groups if g["role"] == role and is_ja(g)]
            latin = [g for g in groups if g["role"] == role and not is_ja(g)]
            if not ja or not latin:
                continue
            single = len(ja) == 1 and len(latin) == 1
            for lg in latin:
                lt = self._tokens(n for e in lg["entries"] for n in
                                  [e.get("name"), e.get("name_en"), e.get("tpdb_name"),
                                   *(e.get("tpdb_aliases") or [])])
                cands = [jg for jg in ja if lt & self._tokens(
                    n for e in jg["entries"] for n in
                    [e.get("romaji_llm"), e.get("name_en"), *(e.get("aliases_en") or [])])]
                target = cands[0] if len(cands) == 1 else (ja[0] if single and not cands else None)
                if target is None:
                    continue
                for e in lg["entries"]:
                    e["_paired"] = True
                target["keys"] |= lg["keys"]
                target["entries"] += lg["entries"]
                groups.remove(lg)

    @staticmethod
    def _live(person: dict) -> list[dict]:
        """Aliases in use (the user can remove one; it is kept, flagged, so
        no later lookup adds it back)."""
        return [a for a in person.get("aliases") or [] if not a.get("removed")]

    @staticmethod
    def _add_alias(person: dict, name: str, lang: str, source: str, en: Optional[str] = None,
                   en_llm: Optional[str] = None):
        if not name:
            return
        k = name_key(name)
        for a in person.setdefault("aliases", []):
            if name_key(a["name"]) == k:
                if en and not a.get("en"):
                    a["en"] = en
                if en_llm and not a.get("en_llm"):
                    a["en_llm"] = en_llm
                return
        person["aliases"].append({"name": name, "lang": lang, "source": source,
                                  **({"en": en} if en else {}),
                                  **({"en_llm": en_llm} if en_llm else {})})

    @staticmethod
    def _add_images(person: dict, images: Iterable[dict]) -> None:
        have = {i["url"] for i in person.setdefault("images", [])}
        for img in images:
            if img.get("url") and img["url"] not in have:
                person["images"].append({k: v for k, v in img.items() if v is not None})
                have.add(img["url"])

    def _keys_of(self, person: dict) -> set[str]:
        """Global lookup keys: every alias *as credited* (Japanese names and
        provider/user-supplied latin names), never LLM romanizations."""
        out = set()
        for a in self._live(person):
            k = name_key(a.get("name") or "")
            if k:
                out.add(k)
        if person.get("locked"):
            for n in (person.get("name_ja"), person.get("name_en")):
                k = name_key(n or "")
                if k:
                    out.add(k)
        return out

    def _merge_into(self, keep: dict, other: dict) -> None:
        for a in other.get("aliases") or []:
            self._add_alias(keep, a["name"], a.get("lang", "ja"), a.get("source", "merge"), a.get("en"),
                            a.get("en_llm"))
            if a.get("removed"):
                k = name_key(a["name"])
                for b in keep["aliases"]:
                    if name_key(b["name"]) == k and b.get("source") != "user":
                        b["removed"] = True
        self._add_images(keep, other.get("images") or [])
        keep["tpdb_id"] = keep.get("tpdb_id") or other.get("tpdb_id")
        if other.get("locked") and not keep.get("locked"):
            keep.update(locked=True, name_ja=other.get("name_ja"), name_en=other.get("name_en"))
        self.db.merge_people(keep["person_id"], other["person_id"])

    def _find_or_create(self, keys: set[str], seed: str) -> dict:
        pids = sorted({p for p in (self.db.person_by_key(k) for k in keys) if p})
        if not pids:
            return {"person_id": _new_id(seed), "aliases": [], "images": []}
        keep = self.db.get_person(pids[0]) or {"person_id": pids[0], "aliases": [], "images": []}
        for other_id in pids[1:]:
            other = self.db.get_person(other_id)
            if other:
                log.info("people: merging %s into %s (shared name)", other.get("name_ja") or other_id,
                         keep.get("name_ja") or keep["person_id"])
                self._merge_into(keep, other)
        return keep

    async def resolve_release(self, release_id: str, entries: list[dict]) -> list[dict]:
        """Link a release's credited people to global person records.

        ``entries``: [{name, name_en, aliases, aliases_en, role, image,
        image_referer, tpdb_aliases, tpdb_name}] (already alias-split)."""
        async with self._lock:
            credits: list[tuple[str, str, str]] = []
            seen: set[tuple[str, str]] = set()
            touched: dict[str, dict] = {}
            for group in self._group_entries(entries):
                role = group[0].get("role") or "actor"
                ja: list[str] = []
                en: list[str] = []
                for e in group:
                    j, n = self._names_of(e)
                    ja += j
                    en += n
                keys = {k for k in (name_key(n) for n in ja + en) if k}
                if not keys:
                    continue
                ov = self._override_for(keys)
                if ov:
                    keys |= ov["keys"]
                person = self._find_or_create(keys, sorted(keys)[0])
                paired_en = next((x.get("tpdb_name") or x.get("name_en") for x in group
                                  if x.get("_paired") and not has_cjk(x.get("name"))
                                  and not x.get("name_en_llm")), None)
                for e in group:
                    src = e.get("_provider") or "credit"
                    j, n = self._names_of(e)
                    trusted_en = e.get("name_en") if (
                        not e.get("name_en_llm") and plausible_romanization(
                            e.get("name_en"), e.get("romaji_llm"), e.get("tpdb_name"))) else None
                    if paired_en and not trusted_en:
                        trusted_en = paired_en
                    if paired_en and e.get("name") and has_cjk(e["name"]):
                        # human-curated spelling beats any earlier guess
                        k = name_key(e["name"])
                        for a in person.get("aliases") or []:
                            if name_key(a["name"]) == k:
                                a["en"] = paired_en
                    for name in j:
                        self._add_alias(person, name, "ja", src,
                                        en=trusted_en if name == e.get("name") else None,
                                        en_llm=e.get("romaji_llm") if name == e.get("name") else None)
                    for name in n:
                        self._add_alias(person, name, "en", src)
                    if e.get("tpdb_name"):
                        person["tpdb_name"] = e["tpdb_name"]
                    if e.get("image"):
                        self._add_images(person, [{"url": e["image"], "source": src,
                                                   "referer": e.get("image_referer")}])
                if ov:
                    for name in ov["names"]:
                        self._add_alias(person, name, "ja" if has_cjk(name) else "en", "override")
                    person.update(locked=True, name_ja=ov["primary"],
                                  name_en=ov.get("name_en") or person.get("name_en"))
                self.db.save_person(person, self._keys_of(person) | keys)
                touched[person["person_id"]] = person
                credited = next((e.get("name") for e in group if e.get("name")), "") or \
                    (group[0].get("name_en") or "")
                if (person["person_id"], role) not in seen:
                    seen.add((person["person_id"], role))
                    credits.append((person["person_id"], role, credited))
            self.db.set_release_people(release_id, credits)

        for pid in list(touched):
            try:
                await self.enrich(pid, actor=any(c[0] == pid and c[1] == "actor" for c in credits))
            except Exception as exc:  # enrichment must never sink a scrape
                log.warning("people enrichment failed for %s: %s", pid, exc)
        return self.db.release_people(release_id)

    # ---- enrichment ---------------------------------------------------

    async def refresh_all(self, progress: Optional[dict] = None) -> int:
        """Re-run every photo/alias lookup for every person (after adding a
        source such as a StashDB key or ThePornDB token)."""
        ids = self.db.all_person_ids()
        if progress is not None:
            progress.update(total=len(ids), done=0)
        for pid in ids:
            try:
                await self.enrich(pid, force=True)
            except Exception as exc:  # pragma: no cover
                log.warning("refresh failed for %s: %s", pid, exc)
            if progress is not None:
                progress["done"] += 1
        return len(ids)

    async def romanize_missing(self, limit: int = 200) -> int:
        """Retry romanization for people still shown in Japanese (LocalAI was
        down or replied with something unusable when they were scraped)."""
        n = 0
        for pid in self.db.people_without_english(limit):
            person = self.db.get_person(pid)
            if person is None:
                continue
            self._sanitize(person)
            await self._romanize(person)
            await self._choose_primary(person)
            if person.get("name_en") and not has_cjk(person["name_en"]):
                self.db.save_person(person, self._keys_of(person))
                n += 1
        return n

    async def enrich(self, person_id: str, *, actor: bool = True, force: bool = False) -> Optional[dict]:
        person = self.db.get_person(person_id)
        if person is None:
            return None
        stale = force or not person.get("enriched_at")
        if stale and actor:
            if self.cfg.people.stashdb_api_key:
                await self._enrich_stashdb(person)
            if self.cfg.providers.tpdb_token:
                await self._enrich_tpdb(person)
                # TPDB aliases may connect this person to another record
                person = self._absorb_linked(person)
            if self.gfriends is not None:
                for a in self._live(person):
                    if a.get("lang") == "ja":
                        self._add_images(person, await self.gfriends.lookup(a["name"]))
            person["enriched_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        await self._romanize(person)
        self._sanitize(person)
        await self._choose_primary(person)
        self.db.save_person(person, self._keys_of(person))
        return self.db.get_person(person_id) or person

    def _absorb_linked(self, person: dict) -> dict:
        others = {self.db.person_by_key(k) for k in self._keys_of(person)} - {None, person["person_id"]}
        for oid in sorted(others):
            other = self.db.get_person(oid)
            if other:
                log.info("people: ThePornDB aliases link %s and %s", person.get("name_ja"),
                         other.get("name_ja"))
                self._merge_into(person, other)
        return person

    _STASH_FIELDS = "id name disambiguation aliases country deleted images { url width height }"
    _STASH_QUERIES = (
        ("searchPerformer", "query($t: String!) { searchPerformer(term: $t, limit: 10) { %s } }"),
        ("searchPerformers",
         "query($t: String!) { searchPerformers(term: $t, per_page: 10) { performers { %s } } }"),
    )

    async def stashdb_search(self, term: str) -> dict:
        """One StashDB performer search. Returns {status, hits, error}."""
        headers = {"ApiKey": self.cfg.people.stashdb_api_key, "Content-Type": "application/json",
                   "Accept": "application/json"}
        last: dict = {"status": None, "hits": [], "error": None}
        for field, q in self._STASH_QUERIES:
            try:
                r = await self.http.post("stashdb", self.cfg.people.stashdb_url, headers=headers,
                                         json={"query": q % self._STASH_FIELDS, "variables": {"t": term}})
            except Exception as exc:
                return {"status": None, "hits": [], "error": f"{type(exc).__name__}: {exc}"}
            last = {"status": r.status_code, "hits": [], "error": None}
            if r.status_code != 200:
                last["error"] = r.text[:300]
                return last                       # auth / Cloudflare: the other query won't help
            try:
                data = r.json()
            except ValueError:
                last["error"] = "not JSON: " + r.text[:200]
                return last
            if data.get("errors"):
                last["error"] = str(data["errors"][:1])[:300]
                continue                          # schema changed: try the other query
            res = (data.get("data") or {}).get(field)
            if isinstance(res, dict):
                res = res.get("performers")
            last["hits"] = [h for h in res or [] if isinstance(h, dict) and not h.get("deleted")]
            return last
        return last

    def _stash_match(self, person: dict, hit: dict) -> Optional[str]:
        """Why ``hit`` is this person (or None). A shared credited name is
        proof; a shared romanization also needs the hit to be Japanese."""
        names = [c for c in [hit.get("name"), *(hit.get("aliases") or [])] if isinstance(c, str) and c.strip()]
        keys = {name_key(c) for c in names} - {None}
        if keys & self._keys_of(person):
            return "name"
        roman = set()
        for a in self._live(person):
            for n in (a.get("en"), a.get("en_llm"), a["name"] if a.get("lang") == "en" else None):
                k = name_key(n or "")
                if k:
                    roman.add(k)
        for n in (person.get("name_en"), person.get("tpdb_name")):
            k = name_key(n or "")
            if k:
                roman.add(k)
        japanese = (hit.get("country") or "").upper() in ("JP", "JAPAN") or any(has_cjk(c) for c in names) \
            or "jav" in (hit.get("disambiguation") or "").lower()
        if keys & roman and japanese:
            return "romanized"
        return None

    def _stash_terms(self, person: dict) -> list[str]:
        """Japanese names first, then romanizations (StashDB names JAV
        performers in romaji; Japanese only appears as an alias, if at all)."""
        al = self._live(person)
        terms = [person.get("name_ja")] + [a["name"] for a in al if a.get("lang") == "ja"]
        terms += [person.get("name_en"), person.get("tpdb_name")]
        terms += [a.get("en") or a.get("en_llm") for a in al] + [a["name"] for a in al if a.get("lang") == "en"]
        return [t for t in dict.fromkeys(t.strip() for t in terms if t and t.strip())][:6]

    async def _enrich_stashdb(self, person: dict) -> None:
        """StashDB: community performer database — several photos and an
        alias list per performer."""
        for term in self._stash_terms(person):
            res = await self.stashdb_search(term)
            if res["error"] or res["status"] != 200:
                log.warning("StashDB search %r: HTTP %s %s", term, res["status"], res["error"])
                if res["status"] in (401, 403) or res["status"] is None:
                    return
                continue
            for hit in res["hits"]:
                if not self._stash_match(person, hit):
                    continue
                for c in [hit.get("name"), *(hit.get("aliases") or [])]:
                    if isinstance(c, str) and c.strip():
                        self._add_alias(person, c, "ja" if has_cjk(c) else "en", "stashdb")
                imgs = [{"url": i["url"], "source": "stashdb", "width": i.get("width"),
                         "height": i.get("height")}
                        for i in hit.get("images") or [] if isinstance(i, dict) and i.get("url")]
                self._add_images(person, imgs)
                log.info("StashDB: %s -> %s (%d photos)", term, hit.get("name"), len(imgs))
                return
        log.info("StashDB: no match for %s", person.get("name_ja") or person.get("name_en"))

    async def _enrich_tpdb(self, person: dict) -> None:
        names = [a.get("en") or a["name"] for a in self._live(person)]
        names = [n for n in dict.fromkeys(names) if n and not has_cjk(n)]
        if not names:
            return
        mine = self._keys_of(person)
        headers = {"Accept": "application/json",
                   "Authorization": f"Bearer {self.cfg.providers.tpdb_token}"}
        for n in names[:3]:
            try:
                r = await self.http.get("theporndb", f"{TPDB_API}/performers",
                                        headers=headers, params={"q": n, "per_page": 10})
                if r.status_code != 200:
                    continue
                items = r.json().get("data") or []
            except Exception as exc:
                log.info("TPDB performer search failed for %s: %s", n, exc)
                continue
            for it in items if isinstance(items, list) else []:
                cand = [it.get("name"), *(it.get("aliases") or [])]
                parent = it.get("parent") if isinstance(it.get("parent"), dict) else {}
                cand += [parent.get("name"), *(parent.get("aliases") or [])]
                cand = [c for c in cand if isinstance(c, str) and c.strip()]
                if not ({name_key(c) for c in cand} & mine):
                    continue
                canonical = parent.get("name") or it.get("name")
                person["tpdb_id"] = str(it.get("id") or person.get("tpdb_id") or "") or None
                person["tpdb_name"] = canonical
                for c in cand:
                    self._add_alias(person, c, "ja" if has_cjk(c) else "en", "theporndb")
                imgs = []
                for src in (it, parent):
                    for key in ("image", "face", "thumbnail"):
                        if isinstance(src.get(key), str):
                            imgs.append({"url": src[key], "source": "theporndb"})
                    for p in src.get("posters") or []:
                        u = p.get("url") if isinstance(p, dict) else p
                        if isinstance(u, str):
                            imgs.append({"url": u, "source": "theporndb"})
                self._add_images(person, imgs)
                return

    async def _romanize(self, person: dict) -> None:
        """Our own romanization of every Japanese alias (``en_llm``, cached)."""
        if self.translator is None or not self.cfg.translate.names:
            return
        for a in self._live(person):
            if a.get("lang") == "ja" and not a.get("en_llm"):
                en = await self.translator.translate(a["name"], "ja", "name")
                if en:
                    a["en_llm"] = en

    @staticmethod
    def _sanitize(person: dict) -> None:
        """Drop garbled provider romanizations (also heals records stored
        before they were validated)."""
        tpdb = person.get("tpdb_name")
        for a in person.get("aliases") or []:
            if a.get("lang") == "ja" and a.get("en_llm") and not plausible_name(a["name"], a["en_llm"]):
                # the model translated instead of romanizing (ゆいか -> "Is Itchy")
                log.info("people: dropping LLM romanization %r for %s", a["en_llm"], a["name"])
                a.pop("en_llm")
            if a.get("lang") == "ja" and a.get("en") and not plausible_romanization(
                    a["en"], a.get("en_llm"), tpdb):
                log.info("people: dropping implausible romanization %r for %s", a["en"], a["name"])
                a.pop("en")
        checks = [tpdb] + [a.get("en_llm") for a in person.get("aliases") or []]
        keep = []
        for a in person.get("aliases") or []:
            if not a.get("removed") and a.get("lang") == "en" \
                    and a.get("source") not in ("theporndb", "user", "override") \
                    and not plausible_romanization(a["name"], *checks):
                log.info("people: dropping implausible alias %r", a["name"])
                continue
            keep.append(a)
        person["aliases"] = keep

    async def _choose_primary(self, person: dict) -> None:
        if person.get("locked") and person.get("name_ja"):
            latin = {a["name"] for a in self._live(person) if a.get("lang") == "en"}
            en = person.get("name_en")
            if en and (en in latin or plausible_name(person["name_ja"], en)):
                person["name_en"] = tidy_name(en)
                return
            # main name chosen by the user/override; its English form was ours
            k = name_key(person["name_ja"])
            mine = next((a for a in self._live(person) if name_key(a["name"]) == k), {})
            person["name_en"] = tidy_name(mine.get("en") or mine.get("en_llm"))
            return
        ja = [a for a in self._live(person) if a.get("lang") == "ja"]
        releases = self.db.person_releases(person["person_id"])
        tpdb_key = name_key(person.get("tpdb_name") or "")

        async def score(a: dict) -> tuple:
            k = name_key(a["name"])
            gf = await self.gfriends.count(a["name"]) if self.gfriends else 0
            credits = [r for r in releases if name_key(r.get("credited") or "") == k]
            latest = max((r.get("release_date") or "" for r in credits), default="")
            tp = 5 if tpdb_key and tpdb_key in {k, name_key(a.get("en") or ""),
                                                name_key(a.get("en_llm") or "")} else 0
            return (3 * gf + len(credits) + tp, latest)

        if ja:
            scored = [(await score(a), i, a) for i, a in enumerate(ja)]
            scored.sort(key=lambda t: (t[0], -t[1]), reverse=True)
            best = scored[0][2]
            person["name_ja"] = best["name"]
            # romanized name: ThePornDB's canonical spelling when it is this
            # name, else the provider's (validated), else our own
            best_keys = {name_key(best.get("en") or ""), name_key(best.get("en_llm") or "")} - {None}
            if tpdb_key and tpdb_key in best_keys:
                person["name_en"] = person["tpdb_name"]
            else:
                person["name_en"] = best.get("en") or best.get("en_llm") or person.get("tpdb_name")
        else:
            en = [a for a in self._live(person) if a.get("lang") == "en"]
            person["name_ja"] = None
            person["name_en"] = person.get("tpdb_name") or (en[0]["name"] if en else person.get("name_en"))
        if not person.get("name_en") or has_cjk(person.get("name_en")):
            # main name not romanized (yet): any other English form beats
            # showing Japanese — a latin alias, else another stage name's
            # romanization; the next enrichment pass upgrades it
            al = self._live(person)
            en = [a["name"] for a in al if a.get("lang") == "en" and not has_cjk(a["name"])]
            en += [a.get("en") or a.get("en_llm") for a in al if a.get("lang") == "ja"
                   and (a.get("en") or a.get("en_llm"))]
            person["name_en"] = en[0] if en else None
        person["name_en"] = tidy_name(person.get("name_en"))

    # ---- user actions ---------------------------------------------------

    def set_primary(self, person_id: str, name_ja: Optional[str], name_en: Optional[str]) -> Optional[dict]:
        person = self.db.get_person(person_id)
        if person is None:
            return None
        if name_ja:
            self._add_alias(person, name_ja, "ja" if has_cjk(name_ja) else "en", "user", en=name_en)
            person["name_ja"] = name_ja
        if name_en:
            name_en = tidy_name(name_en)
            self._add_alias(person, name_en, "en", "user")
            person["name_en"] = name_en
        person["locked"] = True
        self.db.save_person(person, self._keys_of(person))
        return self.db.get_person(person_id)

    async def edit_aliases(self, person_id: str, add: Iterable[str] = (),
                           remove: Iterable[str] = ()) -> tuple[Optional[dict], list[dict]]:
        """Add / remove names for a person by hand. A name that already
        belongs to someone else is not moved: it is returned as a conflict
        (merge the two people instead)."""
        person = self.db.get_person(person_id)
        if person is None:
            return None, []
        conflicts: list[dict] = []
        for raw in add:
            name = (raw or "").strip()
            k = name_key(name)
            if not k:
                continue
            owner = self.db.person_by_key(k)
            if owner and owner != person_id:
                other = self.db.get_person(owner) or {}
                conflicts.append({"name": name, "person_id": owner,
                                  "name_en": other.get("name_en"), "name_ja": other.get("name_ja")})
                continue
            existing = next((a for a in person.get("aliases") or [] if name_key(a["name"]) == k), None)
            if existing:
                existing.pop("removed", None)
                existing["source"] = "user"
            else:
                person.setdefault("aliases", []).append(
                    {"name": name, "lang": "ja" if has_cjk(name) else "en", "source": "user"})
        dropped = []
        for raw in remove:
            k = name_key((raw or "").strip())
            for a in person.get("aliases") or []:
                if k and name_key(a["name"]) == k:
                    a["removed"] = True
                    dropped.append(k)
        if not self._live(person):
            return person, [{"error": "a person needs at least one name"}]
        for k in dropped:
            self.db.delete_person_key(k, person_id)
        live = {name_key(a["name"]) for a in self._live(person)}
        if person.get("locked") and name_key(person.get("name_ja") or "") not in live:
            person["locked"] = False          # the chosen main name was removed
        await self._romanize(person)
        await self._choose_primary(person)
        self.db.save_person(person, self._keys_of(person))
        return self.db.get_person(person_id), conflicts

    def merge(self, person_ids: list[str], primary: Optional[str] = None) -> Optional[dict]:
        ids = [p for p in dict.fromkeys(person_ids) if self.db.get_person(p)]
        if len(ids) < 2:
            return self.db.get_person(ids[0]) if ids else None
        keep_id = primary if primary in ids else ids[0]
        keep = self.db.get_person(keep_id)
        for oid in ids:
            if oid != keep_id:
                other = self.db.get_person(oid)
                if other:
                    self._merge_into(keep, other)
        self.db.save_person(keep, self._keys_of(keep))
        return self.db.get_person(keep_id)
