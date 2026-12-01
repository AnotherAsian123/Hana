"""Core data models shared across the scraper.

These are deliberately plain dataclasses with no external dependencies so the
rest of the package can reason about them without importing a provider.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class Verdict(Enum):
    """Outcome classification of a fetch, used to drive the anti-bot ladder."""

    SUCCESS = "success"        # 200 with usable content
    SOFT_BLOCK = "soft_block"  # 429 / rate limit / temporary block -> back off
    CHALLENGE = "challenge"    # JS challenge / 302 to verify -> escalate tier
    NOT_FOUND = "not_found"    # clean 404, no data for this ID
    ERROR = "error"            # unexpected failure


@dataclass(frozen=True)
class CanonicalId:
    """A JAV release identifier split into its base number and variant suffixes.

    ``SSNI-672U4K`` -> ``base_id="SSNI-672"``, ``suffixes=("U", "4K")``.
    The base id is the work's canonical identity; suffixes are a variant axis
    (uncensored / AI-enhanced / 4K, ...) that keeps every version of the same
    title linked to one record.
    """

    base_id: str
    suffixes: tuple[str, ...] = ()

    @property
    def value(self) -> str:
        """The base id, the canonical key used everywhere."""
        return self.base_id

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
    title_en: Optional[str] = None  # reference English title (e.g. JavBus /en/ page)
    studio_original: Optional[str] = None
    label: Optional[str] = None
    release_date: Optional[str] = None  # ISO-ish date string as found
    overview_original: Optional[str] = None
    overview_en: Optional[str] = None
    director: Optional[str] = None
    runtime: Optional[str] = None
    # dicts: {original, lang, en} — en is filled in at scrape time and stored
    genres: list[dict[str, str]] = field(default_factory=list)
    # dicts: {name, name_lang, role}
    people: list[dict[str, str]] = field(default_factory=list)
    # dicts: {kind, url, width, height}
    images: list[dict[str, Any]] = field(default_factory=list)
    # the provider's raw response, kept for later re-merging
    raw: Optional[dict[str, Any]] = None

    def merged(self, other: "RawRecord") -> "RawRecord":
        """Merge ``other`` into a copy of ``self``.

        ``self`` has higher priority: any field ``self`` already has is kept,
        missing fields are filled from ``other``. Lists are unioned by key.
        Provenance is tracked by the merger, not here.
        """
        out = RawRecord(provider=self.provider, canonical_id=self.canonical_id)
        for f in (
            "title_original", "title_lang", "title_en", "studio_original", "label",
            "release_date", "overview_original", "overview_en", "director", "runtime",
        ):
            a = getattr(self, f)
            b = getattr(other, f)
            setattr(out, f, a if a not in (None, "") else b)
        out.genres = _merge_genres(self.genres, other.genres)
        out.people = _merge_people(self.people, other.people)
        out.images = _merge_images(self.images, other.images)
        out.raw = self.raw
        return out


def _merge_genres(a: list[dict[str, str]], b: list[dict[str, str]]) -> list[dict[str, str]]:
    """Union genre dicts by original term, preferring non-empty lang/en."""
    order: list[str] = []
    seen: dict[str, dict[str, str]] = {}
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


def _merge_images(a: list[dict], b: list[dict]) -> list[dict]:
    by_kind: dict[str, dict] = {}
    for img in list(a) + list(b):
        kind = img.get("kind", "poster")
        if kind not in by_kind:
            by_kind[kind] = img
    return list(by_kind.values())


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
