"""Merge provider results with per-field provenance.

The merge is a *union* across providers, in priority order: for each scalar
field the first provider (lowest priority number) to supply a non-empty value
wins and is recorded in the provenance map. For list fields (genres, people,
images) items are unioned by key, each item remembering which provider first
provided it.
"""
from __future__ import annotations

from typing import Optional

from .models import ProviderResult, RawRecord


def _first_nonempty(cands: list[ProviderResult], getter) -> tuple[Optional[object], str]:
    """Return ``(value, provider)`` for the first candidate with a non-empty
    value from ``getter(result.record)``."""
    for r in cands:
        if r.record is None:
            continue
        v = getter(r.record)
        if v not in (None, "", []):
            return v, r.record.provider
    return None, ""


def merge_results(candidates: list[ProviderResult]) -> tuple[Optional[RawRecord], dict]:
    """Merge ``candidates`` (in priority order) into one record + provenance.

    Returns ``(None, {})`` when no candidate has data.
    """
    valid = [r for r in candidates if r.ok and r.record is not None]
    if not valid:
        return None, {}

    # ``candidates`` is already passed in priority order (lowest number first);
    # the first valid result supplies the primary record.
    primary = valid[0].record

    prov: dict[str, str] = {}

    def scalar(field: str, label: Optional[str] = None):
        def getter(rec):
            return getattr(rec, field)
        val, provider = _first_nonempty(valid, getter)
        prov[label or field] = provider
        return val

    merged = RawRecord(provider=primary.provider, canonical_id=primary.canonical_id)
    merged.title_original = scalar("title_original", "title")
    merged.title_lang = scalar("title_lang", "title_lang")
    merged.title_en = scalar("title_en", "title_en")
    merged.studio_original = scalar("studio_original", "studio")
    merged.label = scalar("label", "label")
    merged.release_date = scalar("release_date", "release_date")
    merged.overview_original = scalar("overview_original", "overview")
    merged.overview_en = scalar("overview_en", "overview_en")
    merged.director = scalar("director", "director")
    merged.runtime = scalar("runtime", "runtime")

    # list fields: union by key, record per-item provenance
    merged.genres, prov["genres"] = _merge_list(valid, "genres")
    merged.people, prov["people"] = _merge_list(valid, "people")
    merged.images, prov["images"] = _merge_list(valid, "images")
    merged.raw = primary.raw

    return merged, prov


def _merge_list(cands: list[ProviderResult], attr: str) -> tuple[list, str]:
    out: list = []
    seen: set[str] = set()
    index: dict[str, int] = {}
    primary_provider = ""
    for r in cands:
        rec = r.record
        if rec is None:
            continue
        if not primary_provider:
            primary_provider = rec.provider
        items = getattr(rec, attr, []) or []
        for item in items:
            key = _item_key(item, attr)
            if key is None:
                continue
            if key in seen:
                # fill gaps (e.g. an English genre label) from later providers
                if isinstance(item, dict):
                    existing = out[index[key]]
                    for k, v in item.items():
                        if v not in (None, "", []) and existing.get(k) in (None, "", []):
                            existing[k] = v
                continue
            seen.add(key)
            index[key] = len(out)
            if isinstance(item, dict):
                out.append(dict(item, _provider=rec.provider))
            else:
                out.append(item)
    return out, primary_provider


def _item_key(item, attr: str) -> Optional[str]:
    if attr == "genres":
        orig = (item.get("original") if isinstance(item, dict) else str(item)) or ""
        return orig.strip().lower() or None
    if attr == "people":
        name = (item.get("name") or "").strip().lower() if isinstance(item, dict) else ""
        return name or None
    if attr == "images":
        kind = item.get("kind") if isinstance(item, dict) else "poster"
        return (kind or "poster").lower()
    return str(item)
