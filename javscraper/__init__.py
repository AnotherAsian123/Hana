"""JAV metadata scraper.

Collects JAV release metadata (title, genres, people, studio, dates, images),
merges across providers with per-field provenance, translates JP/CN to EN,
and serves it to a Jellyfin plugin over a stable REST API.
"""

__version__ = "0.1.0"
