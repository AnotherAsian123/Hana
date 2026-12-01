# JAV Metadata Scraper

Collects metadata for JAV releases — title (original + English), genres,
actors/actresses, studio/label, release date, runtime, overview, posters and
banners — across multiple providers, auto-translates Japanese/Chinese text to
English, stores everything in one efficient store, and serves it to Jellyfin
through a thin plugin.

Outbound traffic goes through your Gluetun VPN by default.

---

## Architecture

```
providers (javbus, fanza, javfree, theporndb)
        │  per-provider HTTP fetch, tier escalation on anti-bot walls
        ▼
   merge (union by priority, per-field provenance, raw JSON kept)
        ▼
   translate (genre dictionary → LLM fallback, cached by text hash)
        ▼
   store   SQLite  +  filesystem posters (deduped by content hash)
        ▼
   REST API (stable v1)  ◄──  Jellyfin plugin (C#, thin client)
```

**Identity model.** The canonical ID is the studio number (`SSNI-672`).
Variant suffixes are a separate axis: `SSNI-672U` (uncensored), `SSNI-672LTX`
(AI-enhanced), `SSNI-6724K` (4K) all resolve to the same base record and are
listed in its `variants` table. FC2-style IDs (`FC2-PPV-1234567`) are
supported as mixed studio codes.

**Storage.** SQLite (WAL mode) for metadata; posters as files under
`/mnt/user/JAV/posters/` (a volume you share with Jellyfin). The DB stores
each image's path, content hash and dimensions; identical files are deduped by
hash. Translations are cached by source-text hash, so recurring genre tags are
translated once.

**Anti-bot ladder.** Each provider fetch escalates only when needed, and the
tier outcome is logged per provider so you can see where the wall sits:

1. Plain HTTP + cookies + UA + referer (covers JavBus, likely FANZA)
2. Retry with backoff (soft blocks, transient 429s)
3. Playwright headless Chromium with stealth (JS challenges)
4. FlareSolverr sidecar (hard Cloudflare — configure when needed)

---

## Repository layout

```
javscraper/            the Python package
  providers/           one module per data source
tests/                 stdlib unittest suite (no third-party deps)
jellyfin-plugin/       C# .NET 9 Jellyfin plugin project
config.yaml            all settings (every key optional)
genre_dict.json        JP→EN genre/label dictionary (extend freely)
requirements.txt       Python dependencies
Dockerfile             python:3.12-slim + Playwright Chromium + CJK fonts
.github/workflows/     CI: tests + publish image to ghcr.io on push to main
entrypoint.sh          PUID/PGID + gosu privilege drop
docker-compose.yml     compose alternative to the Unraid template
```

## Running on Unraid

### 1. Gluetun (prerequisite)

In the Gluetun container's UI (Web UI) or extra parameters, expose the proxy
so other containers can use it:

| Variable | Value |
| --- | --- |
| `HTTPPROXY_BIND_ADDRESS` | `0.0.0.0:8892` |
| `SOCKS_PROXY_BIND_ADDRESS` | `0.0.0.0:18812` |
| `WEBUI_BIND_ADDRESS` | `0.0.0.0:8000` |

Reference Gluetun by container name (`http://gluetun:8892`) — both containers
must be on the same Docker network (Unraid's default `bridge` network is
fine). Or reference it by IP: `http://192.168.1.1:8892`.

### 2. Add the container

The image is published to GitHub Container Registry on every push to `main`:

```
ghcr.io/anotherasian123/hana:latest
```

**Unraid template (easiest).** Download the template, then add the container
from *Docker → Add Container → Template* (user templates):

```bash
wget -O /boot/config/plugins/dockerMan/templates-user/my-Hana.xml \
  https://raw.githubusercontent.com/AnotherAsian123/Hana/main/unraid-template.xml
```

**Manually.** Add a container with:

- **Repository:** `ghcr.io/anotherasian123/hana:latest`
- **Ports:** `8090:8090` (API)
- **Env:** `PUID=99`, `PGID=100`, `TZ=UTC`,
  `JAVSCRAPER_PROXY=http://gluetun:8892`,
  `JAVSCRAPER_LLM_URL=http://host.docker.internal:8080/v1`,
  `JAVSCRAPER_LLM_MODEL=qwen2.5`,
  `JAVSCRAPER_IMAGES_URL_BASE=http://<unraid-ip>:8090/images`
- **Volumes:**
  - `/mnt/user/JAV` -> `/mnt/user/JAV` (posters, shared with Jellyfin)
  - `/mnt/user/appdata/jav-scraper` -> `/mnt/user/appdata/jav-scraper` (DB)
- **Extra parameters:** `--add-host=host.docker.internal:host-gateway` (only if
  the LLM runs on the Unraid host and you use that hostname)

> **First publish:** GitHub creates Actions-pushed packages as *private*. Open
> the package (Repo -> Packages -> `hana` -> Package settings) and set
> visibility to **Public**, or Unraid cannot pull it without logging in.

To build locally instead: `docker build -t hana:latest .`

### 4. Smoke test

```bash
curl http://192.168.1.1:8090/health
# {"status":"ok","count":0}

curl "http://192.168.1.1:8090/v1/ids?raw=SSNI-672U4K"
# {"canonical_id":"SSNI-672","suffixes":["U","4K"],"known":false,...}

curl -X POST http://192.168.1.1:8090/v1/scrape -H 'content-type: application/json' \
     -d '{"id": "SSNI-672"}'
curl http://192.168.1.1:8090/v1/releases/SSNI-672
```

---

## API reference (v1)

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Liveness + release count |
| GET | `/v1/ids?raw=...` | Resolve a raw id (or filename text) to canonical id + suffixes + known variants |
| GET | `/v1/releases/{id}` | Full stored record (title, genres, people, provenance, images, variants) |
| GET | `/v1/releases/{id}/images` | Image list for a release (paths → served URLs) |
| GET | `/v1/search?q=...&limit=50` | Search stored releases by id/title/studio |
| POST | `/v1/scrape` | `{"id": "SSNI-672"}` — on-demand scrape (optionally `{"providers": ["javbus"]}`) |
| GET | `/images/{filename}` | Served poster/banner file |

Release record shape (what the plugin consumes):

```json
{
  "id": "SSNI-672",
  "title_orig": "…", "title_lang": "ja", "title_en": "…",
  "studio_orig": "…", "studio_label": "…",
  "release_date": "2024-05-01",
  "overview_orig": "…", "overview_en": "…",
  "director": "…", "runtime": "…",
  "genres": [{"original": "ドラマ", "lang": "ja", "en": "Drama"}],
  "people": [{"name": "…", "role": "actor"}],
  "merged": {"title": "javbus", "genres": "javbus", "...": "..."},
  "images": [{"kind": "poster", "path": "/mnt/user/JAV/posters/SSNI-672_poster.jpg",
               "url": "http://192.168.1.1:8090/images/SSNI-672_poster.jpg",
               "width": 300, "height": 450}],
  "variants": [{"suffix": "U", "label": "Uncensored", "source_id": "SSNI-672U"}]
}
```

## Jellyfin plugin

Build (requires the .NET 9 SDK):

```bash
cd jellyfin-plugin/Jellyfin.Plugin.JavScraper
dotnet publish -c Release -o publish
```

Install — copy the `publish/` contents into Jellyfin's plugin folder:

```bash
mkdir -p /mnt/user/appdata/jellyfin/plugins/Jellyfin.Plugin.JavScraper
cp -r publish/* /mnt/user/appdata/jellyfin/plugins/Jellyfin.Plugin.JavScraper/
```

Restart Jellyfin. In **Dashboard → Plugins → Community Plugins → JAV Scraper**,
set the scraper URL (e.g. `http://192.168.1.1:8090`), timeout, and whether to
scrape on demand. The metadata provider activates on any item whose name/path
contains a parseable release id; the image provider serves posters from the
shared volume (local file path preferred — no HTTP hop).

## Configuration

Everything lives in `config.yaml` (see the comments in the file). The most
useful env overrides for containers:

| Variable | Default | Meaning |
| --- | --- | --- |
| `JAVSCRAPER_CONFIG` | `config.yaml` | Path to the YAML config |
| `JAVSCRAPER_PROXY` | `http://gluetun:8892` | Outbound proxy (Gluetun) |
| `JAVSCRAPER_LLM_URL` | `http://localhost:8080/v1` | LocalAI/OpenAI-compatible endpoint |
| `JAVSCRAPER_LLM_MODEL` | `qwen2.5` | Translation model name |
| `JAVSCRAPER_TRANSLATE` | `1` | `0` disables LLM translation (genres still use the dict) |
| `JAVSCRAPER_IMAGE_DIR` | `/mnt/user/JAV/posters` | Poster output directory |
| `JAVSCRAPER_DB` | `/mnt/user/appdata/jav-scraper/javscraper.db` | SQLite path |
| `JAVSCRAPER_API_PORT` | `8090` | API port |
| `JAVSCRAPER_IMAGES_URL_BASE` | `http://192.168.1.1:8090/images` | Base URL the Jellyfin plugin uses to fetch posters |
| `PUID` / `PGID` | `1000` | Host uid/gid for writing to the volumes |

To add a translation to the genre dictionary, edit `genre_dict.json`:

```json
"OL": "Office Lady"
```

Restart (or re-run) — dictionary lookups are checked before any LLM call, and
each hit is cached in the DB by text hash afterwards.

## CLI

```bash
# scrape one id (interactive, prints the merged record as JSON)
python -m javscraper scrape SSNI-672

# batch: one id per line
python -m javscraper batch ids.txt --concurrency 4

# serve the API
python -m javscraper serve --port 8090
```

## Tests

Standard library only — no dependencies beyond the Python standard library:

```bash
python3 -m unittest discover -s tests -v
```

The API test self-skips when FastAPI/Pydantic are not installed.

## Operations

**Upgrade.** In Unraid, *Docker -> Check for updates -> Apply update* (or
`docker pull ghcr.io/anotherasian123/hana:latest` and recreate the container). The SQLite DB and posters are on volumes and are
untouched. If the schema ever changes, `db.py`'s `SCHEMA` is applied with
`CREATE TABLE IF NOT EXISTS`; a structural migration means editing the schema
and deleting (or renaming) the old `.db` — raw provider JSON is kept in the
DB, so a re-scrape of known ids restores merged data cheaply.

**Backup.** Back up `/mnt/user/appdata/jav-scraper` (the DB) and
`/mnt/user/JAV` (posters). Restoring both restores the whole service.

**Re-merge without re-scraping.** Every provider's raw response is stored in
`raw_provider`; the merge is a pure function over those records, so changing
provider priorities or merge rules and re-running the merge does not cost
network requests.

**Rate-limiting etiquette.** `min_interval` (1.5 s) + `jitter` (0.5 s) per
domain is the default. A full-library batch of N ids touches each provider at
roughly N / 1.5 s — for a 5,000-id library that is ~1.5 hours per provider,
spread out and concurrent-across-providers by design.

## Known limitations / TODO

- Provider selectors are written from the 2026-11-24 verification notes;
  JavBus/FANZA page layouts should be re-verified against live HTML before a
  large batch run (a quick `python -m javscraper scrape SSNI-672` does it).
- FlareSolverr (tier 4) is a config concept — wire it in when a provider
  proves to need it.
- The C# plugin targets Jellyfin 10.11.x (`net9.0`); re-check the
  `IExternalMetadataProvider` / `IExternalImageProvider` signatures against
  the exact Jellyfin release you run when building.
