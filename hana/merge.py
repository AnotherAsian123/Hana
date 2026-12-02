"""Merge provider results with per-field provenance.

Scalars: the first provider (in configured priority order) with a non-empty
value wins and is recorded in the provenance map. Lists: genres and people
are unioned by key with later providers filling gaps (e.g. an English genre
name); images are unioned by URL so the image stage can choose the best
quality candidate across *all* providers rather than the first one.
"""
from __future__ import annotations

from typing import Optional

from .models import SCALAR_FIELDS, ProviderResult, RawRecord, has_cjk

_PROV_LABEL = {"title_original": "title", "studio_original": "studio",
               "overview_original": "overview"}


def merge_results(candidates: list[ProviderResult]) -> tuple[Optional[RawRecord], dict]:
    """Merge ``candidates`` (in priority order) into one record + provenance.

    Returns ``(None, {})`` when no candidate has usable metadata.
    """
    valid = [r for r in candidates if r.ok and r.record is not None]
    # a provider that only contributed images (e.g. FANZA outside Japan)
    # cannot carry a release on its own
    meta = [r for r in valid if _has_metadata(r.record)]
    if not meta:
        return None, {}

    prov: dict[str, str] = {}
    merged = RawRecord(provider=meta[0].record.provider,
                       canonical_id=meta[0].record.canonical_id)
    for field in SCALAR_FIELDS:
        for r in meta:
            v = getattr(r.record, field)
            if v not in (None, ""):
                setattr(merged, field, v)
                prov[_PROV_LABEL.get(field, field)] = r.record.provider
                break
    # title_lang must describe the title we actually kept
    if merged.title_original:
        merged.title_lang = "ja" if has_cjk(merged.title_original) else (merged.title_lang or "en")

    merged.genres, prov["genres"] = _merge_list(meta, "genres")
    merged.people, prov["people"] = _merge_list(meta, "people")
    merged.images, prov["images"] = _merge_list(valid, "images")
    merged.raw = {r.record.provider: r.record.raw for r in valid}
    return merged, prov


def _has_metadata(rec: RawRecord) -> bool:
    return bool(rec.title_original or rec.title_en or rec.genres or rec.people)


def _merge_list(cands: list[ProviderResult], attr: str) -> tuple[list, str]:
    out: list = []
    index: dict[str, int] = {}
    first_provider = ""
    for r in cands:
        rec = r.record
        items = getattr(rec, attr, []) or []
        if items and not first_provider:
            first_provider = rec.provider
        for item in items:
            key = _item_key(item, attr)
            if key is None:
                continue
            if key in index:
                existing = out[index[key]]
                for k, v in item.items():
                    if v not in (None, "", []) and existing.get(k) in (None, "", []):
                        existing[k] = v
                continue
            index[key] = len(out)
            out.append(dict(item, _provider=rec.provider))
    return out, first_provider


def _item_key(item, attr: str) -> Optional[str]:
    if not isinstance(item, dict):
        return str(item)
    if attr == "genres":
        k = (item.get("en") if item.get("lang") == "en" else item.get("original")) or item.get("original")
        return (k or "").strip().lower() or None
    if attr == "people":
        name = (item.get("name") or "").strip().lower()
        return f"{item.get('role', 'actor')}:{name}" if name else None
    if attr == "images":
        return (item.get("url") or "").strip() or None
    return str(item)
