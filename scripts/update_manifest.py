#!/usr/bin/env python3
"""Add a plugin version to a Jellyfin repository manifest.json.

    python scripts/update_manifest.py manifest.json \
        --version 0.2.7.0 --url https://.../hana_0.2.7.0.zip \
        --zip hana_0.2.7.0.zip --target-abi 10.11.0.0 --changelog "..."

Creates the manifest if missing, puts the new version first, drops a
version with the same number, and keeps the newest ``--keep`` versions.
Jellyfin verifies the MD5 ``checksum`` of the downloaded zip.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os

GUID = "3c1b7a2e-9d4f-4c6a-8b3e-1f5d2a9c7e01"   # must equal Plugin.Id
REPO = "https://github.com/AnotherAsian123/Hana"
IMAGE = "https://raw.githubusercontent.com/AnotherAsian123/Hana/main/gold_star.png"


def md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def update(manifest: list, *, version: str, url: str, checksum: str, target_abi: str,
           changelog: str, keep: int = 25, timestamp: str | None = None) -> list:
    entry = next((p for p in manifest if p.get("guid") == GUID), None)
    if entry is None:
        entry = {"guid": GUID, "versions": []}
        manifest.append(entry)
    entry.update({
        "name": "Hana",
        "description": "JAV metadata from Hana: English titles, plots, genres, cast "
                       "(stage names grouped), studio, posters and actress photos.",
        "overview": "Metadata and artwork for JAV releases via the Hana service",
        "owner": "AnotherAsian123",
        "category": "Metadata",
        "imageUrl": IMAGE,
    })
    versions = [v for v in entry.get("versions") or [] if v.get("version") != version]
    versions.insert(0, {
        "version": version,
        "changelog": changelog.strip() or f"See {REPO}/commits/main",
        "targetAbi": target_abi,
        "sourceUrl": url,
        "checksum": checksum,
        "timestamp": timestamp or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    })
    versions.sort(key=lambda v: tuple(int(x) for x in v["version"].split(".")), reverse=True)
    entry["versions"] = versions[:keep]
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("manifest")
    ap.add_argument("--version", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--zip", required=True)
    ap.add_argument("--target-abi", default="10.11.0.0")
    ap.add_argument("--changelog", default="")
    ap.add_argument("--keep", type=int, default=25)
    a = ap.parse_args()
    data = []
    if os.path.exists(a.manifest):
        with open(a.manifest, encoding="utf-8") as fh:
            data = json.load(fh)
    data = update(data, version=a.version, url=a.url, checksum=md5(a.zip),
                  target_abi=a.target_abi, changelog=a.changelog, keep=a.keep)
    with open(a.manifest, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    print(f"manifest: {a.version} -> {a.url}")


if __name__ == "__main__":
    main()
