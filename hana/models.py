"""Core data models shared across the scraper.

Plain dataclasses with no external dependencies so the rest of the package
can reason about them without importing a provider.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class Verdict(Enum):
    """Outcome classification of a fetch, used to drive the anti-bot ladder."""

    SUCCESS = "success"        # 200 with usable content
    SOFT_BLOCK = "soft_block"  # 429 / rate limit / temporary block -> back off
    CHALLENGE = "challenge"    # JS challenge / redirect to verify -> escalate tier
    NOT_FOUND = "not_found"    # clean 404, no data for this ID
    GEO_BLOCK = "geo_block"    # provider refuses this country (VPN exit wrong)
    ERROR = "error"            # unexpected failure


@dataclass(frozen=True)
class CanonicalId:
    """A release identifier split into its base number and variant suffixes.

    ``SSNI-672U4K`` -> ``base_id="SSNI-672"``, ``suffixes=("U", "4K")``.
    The base id is the work's identity; suffixes are a variant axis
    (uncensored / AI-enhanced / 4K, ...) that keeps every version of a title
    linked to one record. ``part`` is a multi-file marker (``-cd2``).
    """

    base_id: str
    suffixes: tuple[str, ...] = ()
    part: Optional[str] = None

    @property
    def value(self) -> str:
        """The base id, the canonical key used everywhere."""
        return self.base_id

    @property
    def studio(self) -> str:
        return self.base_id.rsplit("-", 1)[0] if "-" in self.base_id else self.base_id

    @property
    def number(self) -> str:
        m = re.search(r"(\d+)$", self.base_id)
        return m.group(1) if m else ""

    def full(self) -> str:
        return self.base_id + "".join(self.suffixes)

    @staticmethod
    def parse(raw: str) -> "CanonicalId":
        from .versions import normalize  # local import to avoid a cycle
        return normalize(raw)


@dataclass
class RawRecord:
    """Normalized, provider-agnostic metadata for one fetch."""

    provider: str
    canonical_id: str  # base_id
    title_original: Optional[str] = None
    title_lang: Optional[str] = None
    title_en: Optional[str] = None  # provider-supplied English title, if any
    studio_original: Optional[str] = None
    label: Optional[str] = None
    series: Optional[str] = None
    release_date: Optional[str] = None  # ISO date (YYYY-MM-DD) where possible
    overview_original: Optional[str] = None
    overview_en: Optional[str] = None
    director: Optional[str] = None
    runtime: Optional[str] = None      # minutes, as a string
    # dicts: {original, lang, en} — ``en`` may come from the provider (JavBus
    # /en/, ThePornDB) or is filled in by the translator
    genres: list[dict[str, Any]] = field(default_factory=list)
    # dicts: {name, name_lang, name_en, role}
    people: list[dict[str, Any]] = field(default_factory=list)
    # dicts: {kind, url, width?, height?, referer?}
    #   kind: "cover" (full landscape jacket), "poster" (portrait front),
    #         "thumb" (small portrait), "banner"/"fanart"
    images: list[dict[str, Any]] = field(default_factory=list)
    # the provider's raw response, kept for later re-merging / debugging
    raw: Optional[dict[str, Any]] = None

    def merged(self, other: "RawRecord") -> "RawRecord":
        """Merge ``other`` into a copy of ``self`` (``self`` wins scalars)."""
        out = RawRecord(provider=self.provider, canonical_id=self.canonical_id)
        for f in SCALAR_FIELDS:
            a = getattr(self, f)
            b = getattr(other, f)
            setattr(out, f, a if a not in (None, "") else b)
        out.genres = _merge_genres(self.genres, other.genres)
        out.people = _merge_people(self.people, other.people)
        out.images = list(self.images) + [i for i in other.images
                                          if i.get("url") not in {x.get("url") for x in self.images}]
        out.raw = self.raw
        return out


SCALAR_FIELDS = (
    "title_original", "title_lang", "title_en", "studio_original", "label",
    "series", "release_date", "overview_original", "overview_en", "director",
    "runtime",
)


def _merge_genres(a: list[dict], b: list[dict]) -> list[dict]:
    """Union genre dicts by original term, preferring non-empty lang/en."""
    order: list[str] = []
    seen: dict[str, dict] = {}
    for src in (a, b):
        for g in src:
            key = (g.get("original") or "").strip().lower()
            if not key:
                continue
            if key not in seen:
                seen[key] = dict(g)
                order.append(key)
            else:
                for f in ("lang", "en"):
                    if not seen[key].get(f) and g.get(f):
                        seen[key][f] = g[f]
    return [seen[k] for k in order]


def _merge_people(a: list[dict], b: list[dict]) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for person in list(a) + list(b):
        name = (person.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(person)
    return out


_CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿豈-﫿ｦ-ﾟ]")


def has_cjk(text: Optional[str]) -> bool:
    """True when ``text`` contains Japanese/Chinese characters."""
    return bool(text and _CJK.search(text))


def text_hash(text: str, lang: str) -> str:
    """Stable cache key for a translation lookup."""
    return hashlib.sha256(f"{lang}\x00{text}".encode("utf-8")).hexdigest()


@dataclass
class ProviderResult:
    """The result of one provider fetch at a given anti-bot tier."""

    verdict: Verdict
    canonical_id: str
    record: Optional[RawRecord] = None
    error: Optional[str] = None
    tier: int = 1

    @property
    def ok(self) -> bool:
        return self.verdict is Verdict.SUCCESS and self.record is not None


def tidy_name(name: Optional[str]) -> Optional[str]:
    """Capitalize all-lowercase words of a latin name ("Miyagi rie" ->
    "Miyagi Rie", "miru" -> "Miru"). Styled capitals (AIKA, McKenzie) and
    Japanese names are left alone."""
    if not name or has_cjk(name):
        return name
    return " ".join("-".join(p[:1].upper() + p[1:] if p.islower() else p for p in w.split("-"))
                    for w in name.split())

