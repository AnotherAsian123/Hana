# Hana — JAV metadata for Jellyfin

Hana collects metadata for JAV releases from **FANZA, JavBus, JavDB,
ThePornDB and JavFree**, translates everything to English with **your own LocalAI model**,
caches high-quality **posters and fanart** on disk, and serves it all to
Jellyfin through a thin plugin. It replaces MetaTube.

What a scraped release contains: English + original title, English plot,
English genres, romanized cast and director, studio / label / series (English
where one exists), release date, runtime, a poster cropped from the full-size
jacket, the full jacket as fanart, and every file variant you own (4K, LTX,
uncensored, Chinese-subbed) linked to one record.

---

## How it works

```
 file name  ──►  id parser ─────────────►  SSNI-672  + suffixes [LTX, 4K]
 "hhd800.com@SSNI-672-LTX-4K.mp4"                        │
                                                         ▼
 providers (parallel, through the VPN)   fanza · javbus · javdb · theporndb · javfree
        tier ladder: HTTP → backoff → headless Chromium; geo-blocks detected
                                                         ▼
 merge     first non-empty field by priority, lists unioned, provenance kept
                                                         ▼
 images    every jacket candidate downloaded, largest wins →
           {ID}-fanart.jpg (full jacket) + {ID}-poster.jpg (front-cover crop)
                                                         ▼
 translate provider English (JavBus /en/, ThePornDB) → genre_dict.json →
           cache → LocalAI (batched genres, titles, plots, names, studios)
                                                         ▼
 SQLite + /posters  ◄── REST API v1 ◄── Jellyfin plugin "Hana"
```

### File-name handling

All of these resolve to **SSNI-672** (the suffix is remembered as a variant
and, optionally, added to Jellyfin as a tag):

| File name | Suffixes |
| --- | --- |
| `SSNI-672.mp4`, `ssni672.mkv`, `SSNI_672`, `ssni00672` | – |
| `SSNI-672-4K.mp4`, `SSNI-6724K`, `SSNI-672 4K`, `SSNI-672_4K` | 4K |
| `SSNI-672-U`, `SSNI-672U`, `SSNI-672-uncensored-leak` | U (+LEAK) |
| `SSNI-672-LTX`, `SSNI-672LTX` | LTX |
| `SSNI-672-C`, `SSNI-672-UC` | C / UC |
| `SSNI-672-LTX-4K`, `SSNI-672U4K` | stacked |
| `hhd800.com@SSNI-672-U.mp4`, `[Thz.la]ssni-672.mp4`, `SSNI-672 1080p x265.mkv` | site/codec noise ignored |
| `SSNI-672/movie.mp4` | id taken from the folder |
| `SSNI-672-cd2.mp4` | part 2 |

Also: `FC2-PPV-1234567` (any spelling), `HEYZO-1234`, `123456-789`
(Caribbeancom), `123456_789` (1pondo), `300MIUM-123`.
Test any name with `GET /v1/ids?raw=...` or `python -m hana parse "..."`.

---

## Setup on Unraid (with GluetunVPN + LocalAI)

### 1. GluetunVPN container

Hana shares Gluetun's network namespace, so Gluetun owns Hana's networking:

| Setting on **GluetunVPN** | Value | Why |
| --- | --- | --- |
| Port mapping | `8090` → `8090` (TCP) | Hana's API is reached *through* Gluetun |
| `FIREWALL_OUTBOUND_SUBNETS` | your LAN, e.g. `192.168.1.0/24` | lets Hana reach LocalAI; Gluetun blocks the LAN otherwise |
| `SERVER_COUNTRIES` | `Japan` (recommended) | FANZA detail pages refuse non-Japanese IPs |

FANZA notes: outside Japan, Hana still gets FANZA's jackets (image hosts
are worldwide) and JavBus/ThePornDB fill the metadata. The optional official
DMM API (step 3) works from any country.

If Gluetun restarts or updates, restart Hana afterwards — a container on
`container:` networking loses its network when the namespace it joined goes
away.

### 2. LocalAI

Make sure the model is loaded and note the name LocalAI reports:

```bash
curl http://192.168.1.10:8080/v1/models
```

Use that exact id for `HANA_LLM_MODEL` (default
`Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M`). If it differs
slightly (e.g. a `.gguf` suffix) Hana picks the closest match and logs it.
Use the **LAN IP** of the server — `host.docker.internal` and container names
do not resolve inside Gluetun's namespace.

### 3. Hana container

```bash
wget -O /boot/config/plugins/dockerMan/templates-user/my-Hana.xml \
  https://raw.githubusercontent.com/AnotherAsian123/Hana/main/unraid-template.xml
```

Docker → Add Container → template **Hana**. Check:

- **Network Type**: `Container` → `GluetunVPN` (preset by the template)
- **LocalAI URL** / **LocalAI model**
- **Posters**: `/mnt/user/JAV/posters` (where artwork is cached)
- **ThePornDB API token** (free, optional but recommended — English source)
- **DMM API ID / Affiliate ID** (advanced, optional — official FANZA data)
- **Proxy**: leave empty

> First publish of the image: GitHub creates Actions-pushed packages as
> private. Open Repo → Packages → `hana` → Package settings → make it Public.

Check it from any machine on the LAN:

```bash
curl http://192.168.1.10:8090/health
curl http://192.168.1.10:8090/v1/translate/health     # LocalAI reachable? model? sample translation
curl "http://192.168.1.10:8090/v1/ids?raw=SSNI-672-LTX-4K.mp4"
curl -X POST http://192.168.1.10:8090/v1/scrape -H 'content-type: application/json' -d '{"id":"SSNI-672"}'
curl http://192.168.1.10:8090/v1/debug/javbus/SSNI-672  # one provider, raw parse result
```

`/v1/debug/{provider}/{id}` is the first thing to run after changing VPN
server, or if a site changes its layout: it shows the verdict
(`success` / `geo_block` / `challenge` / `not_found`), the tier used and
exactly what was parsed.

### 4. Jellyfin plugin (from Hana's plugin repository)

Every change to the plugin is built by GitHub Actions, published as a release
and added to a Jellyfin plugin repository, so Jellyfin updates it like any
other plugin.

1. Dashboard → Plugins → **Repositories** → **+**
   - Name: `Hana`
   - URL: `https://raw.githubusercontent.com/AnotherAsian123/Hana/manifest/manifest.json`
2. Plugins → **Catalog** (*Available* in some versions) → **Hana** → **Install**.
3. Restart Jellyfin.
4. Plugins → **Hana**: set the API URL (`http://<unraid-ip>:<port>`), keep
   the timeout at 180 s, **Save**.

Updates then appear in Jellyfin like any other plugin update (enable
*Dashboard → Scheduled Tasks → Update Plugins* to install them automatically);
restart Jellyfin to load a new version. Versions are numbered `0.2.<build>.0`.

If you installed the DLL by hand before, delete that folder first (e.g.
`plugins/Hana_0.2.0.0`) and restart Jellyfin, then install from the catalog —
two copies of the same plugin conflict.

Requires Jellyfin **10.11**.

### 5. Replace MetaTube

1. **Pre-scrape** (optional but makes the switch fast): map your library
   read-only into Hana as `/library` and run
   `curl -X POST http://<ip>:8090/v1/scan -H 'content-type: application/json' -d '{"dir":"/library"}'`.
   Progress: `GET /v1/stats`.
2. Dashboard → Libraries → your JAV library → **Metadata downloaders**
   (Movies): tick **Hana**, untick **MetaTube**, move Hana to the top. Same
   for **Image fetchers**.
3. Dashboard → Plugins: disable/uninstall MetaTube; restart Jellyfin.
4. Library → ⋮ → **Refresh metadata** → *Replace all metadata* and tick
   *Replace existing images*.

Items MetaTube already matched have no Hana id yet; the plugin resolves them
from the file name, so the full refresh above is all that is needed.

---

## Configuration

`config.yaml` and `genre_dict.json` are copied to the appdata folder on first
start; edit them there and restart. Environment variables override the file:

| Variable | Default | Meaning |
| --- | --- | --- |
| `HANA_LLM_URL` | `http://192.168.1.10:8080/v1` | LocalAI endpoint |
| `HANA_LLM_MODEL` | `Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M` | model id |
| `HANA_LLM_CONCURRENCY` | `1` | parallel LLM requests (one GPU → 1) |
| `HANA_LLM_TIMEOUT` | `120` | seconds per LLM call |
| `HANA_LLM_THINKING` | `0` | `1` lets reasoning models (Gemma 4) think before answering; `0` asks them not to (faster). Cut-off replies are retried with `llm_reasoning_budget` extra tokens either way |
| `HANA_TRANSLATE` | `1` | `0` disables LLM translation (dictionary/provider English still used) |
| `HANA_PROVIDERS` | `fanza,javbus,javdb,theporndb,javfree` | enabled providers, priority order |
| `HANA_PROXY_<PROVIDER>` | – | per-provider proxy override, e.g. `HANA_PROXY_JAVDB` |
| `HANA_TPDB_TOKEN` | – | ThePornDB API token |
| `HANA_DMM_API_ID` / `HANA_DMM_AFFILIATE_ID` | – | official FANZA API |
| `HANA_PROXY` | – | only for bridge-network mode (Gluetun HTTP proxy) |
| `HANA_IMAGE_DIR` | `/mnt/user/JAV/posters` | artwork folder |
| `HANA_DB` | `/mnt/user/appdata/hana/hana.db` | SQLite file |
| `HANA_IMAGES_URL_BASE` | derived from request | override image URLs |
| `HANA_LOG_LEVEL` | `INFO` | `DEBUG` for parser detail |

**Translation.** Genres resolve from provider English → `genre_dict.json` →
cache → one batched LocalAI call per release. Every LLM genre translation
is logged (`genre via LLM: X -> Y`); copy good ones into `genre_dict.json`
to pin them. Genres in `translate.genre_blocklist` (storefront noise like
"Sample Video") are dropped. If LocalAI is down during a scrape the release
is stored with `pending: true` and re-translated automatically every
`backfill_interval` minutes (or `POST /v1/releases/{id}/retranslate`,
`python -m hana retranslate`).

**JavDB.** Community-maintained credits: it names the performer on
"amateur"-style labels (GESY, SIRO, 300MIUM…) where FANZA and JavBus credit
nobody, supplies English tags and scene shots, and its actor pages list every
other stage name an actress has used (fed into the people grouping).

JavDB **blocks Japan** ("access to this site is prohibited in the country…",
reported as `geo_block`), while FANZA needs a Japanese exit. Give JavDB its
own exit through a second Gluetun:

1. Add a second Gluetun container (e.g. `GluetunVPN-JavDB`) with its own
   WireGuard key and `SERVER_COUNTRIES` outside Japan (e.g. `Singapore`).
2. On it set `HTTPPROXY=on` and publish container port `8888` on a free host
   port, e.g. `8890`. Nothing needs to join its network.
3. On Hana add `HANA_PROXY_JAVDB=http://<unraid-ip>:8890`.

All of JavDB (pages, actor pages, images, the browser tier) then uses that
exit; everything else stays on Japan.

**Artwork.** All jacket candidates are measured and the largest wins. The
poster is the front-cover half of that jacket (≈379×538 from an 800×538
FANZA jacket) unless a provider has a larger native portrait. Files:
`{ID}-poster.jpg`, `{ID}-fanart.jpg`.

**Choosing artwork (Plex-style).** Every poster and backdrop option from
every provider is kept: each jacket as a backdrop *and* as a front-cover
poster crop, native portraits, provider thumbnails, and the JavBus / FANZA
scene screenshots. In Jellyfin open a film → ⋯ → **Edit images** → the
search icon on Primary / Backdrop / Thumb: all options are listed with their
resolution and source, the current default first. Picking one in Jellyfin
keeps it until you run a refresh with *Replace existing images*; to make a
choice Hana's own default as well (so it survives that), use
`POST /v1/releases/{id}/images/select {"candidate_id": N}` — the ids are in
`GET /v1/releases/{id}/candidates`.

**Search again.** In that search dialog, set **Source** to
**Hana: search again** (films and actresses): Hana re-queries every source
(and, for actresses, every photo database) and shows the fresh results. It
can take up to a minute. With Source = *All* it stays idle, so opening the
dialog stays fast.

**Actresses: one person, every stage name.** Performers who changed agency
appear under several names (e.g. 本庄鈴 / 中谷凛). Hana keeps one person per
human and shows her best-known name everywhere:

- credits written as `本庄鈴（中谷凛）` are split into name + former name;
- ThePornDB performer aliases are merged in (with a token);
- romanizations are matched regardless of order/long vowels
  (`Honjo Suzu` = `Suzu Honjou`); Hana's own LLM romanizations only group
  names within one release, so homophones (本庄鈴 / 本条鈴) stay separate;
- the main name is the one with the most gfriends photo sources and library
  credits (ThePornDB's canonical name gets a bonus); ties go to the most
  recent credit;
- a film that credited her under another name shows **"as 中谷凛"** under her
  main name in the cast list, and her person page lists *Also known as*.

Photos, all offered in the person's **Edit images** (best sources first):

- [gfriends](https://github.com/gfriends/gfriends): ~100k JAV portraits,
  looked up under *every* stage name she has used;
- [StashDB](https://stashdb.org) (optional, `HANA_STASHDB_API_KEY`):
  community performer database, several photos + aliases per performer;
- ThePornDB performer photos/posters (with a token);
- JavDB and JavBus avatars;
- **your own library**: the front cover of every film where she is the only
  credited actress (professional portraits, full resolution, no extra
  downloads) — `people.library_covers`.

After adding a key/token, `POST /v1/maintenance {"refresh_people": true}`
re-runs the lookups for everyone. Photo choices also appear in the person's
**Edit images**. In Jellyfin, tick **Hana** wherever your version lists the
metadata downloaders / image fetchers for **People** (Dashboard → Libraries,
or the server-wide Metadata settings), and move it to the top.

**Managing names.** Open `http://<unraid-ip>:8091/people` (or **Manage
actress names** in the plugin settings): search any spelling, then add or
remove her names, set the main name, or merge two records that are the same
actress. Adding a name Jellyfin shows (an old or wrong spelling) links that
Jellyfin person to her; a removed name is never added back by later lookups.
Refresh her films in Jellyfin afterwards.

The same can be done in `people_aliases.yaml` (appdata), then restart Hana:

```yaml
- primary: 本庄鈴
  name_en: Suzu Honjo
  aliases: [中谷凛, Rin Nakatani]
```

…or via the API: `GET /v1/people?name=中谷凛`,
`POST /v1/people/{id}/primary {"name_ja": "...", "name_en": "..."}`,
`POST /v1/people/merge {"ids": ["p…", "p…"], "primary": "p…"}`,
`POST /v1/people/{id}/aliases {"add": ["..."], "remove": ["..."]}`.

---

## API (v1)

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | liveness, version, release count |
| GET | `/v1/ids?raw=...` | file name → canonical id, suffixes, part |
| GET | `/v1/releases/{id}[?scrape=true]` | stored record (scrape first if unknown) |
| GET | `/v1/releases/{id}/images` | images with URLs |
| POST | `/v1/releases/{id}/retranslate` | redo translation from stored data |
| GET | `/v1/search?q=...` | search id / title / studio / cast |
| GET | `/v1/releases/{id}/candidates` | every poster / fanart / scene-shot option |
| GET | `/v1/candidates/{n}.jpg` | one option (front-cover crop applied, via the VPN) |
| POST | `/v1/releases/{id}/images/select` | `{"candidate_id": n}` make it the default |
| GET | `/v1/people?name=` / `?q=` | person by any stage name / search |
| GET | `/v1/people/{pid}` | person: main names, aliases, photos, releases |
| POST | `/v1/people/{pid}/primary` | pin the main name |
| POST | `/v1/people/merge` | group people manually |
| POST | `/v1/people/{pid}/refresh` | redo photo / alias lookups for one person |
| POST | `/v1/maintenance` | `{"retranslate": true}` re-apply translations + genre renames to every release; `{"refresh_people": true}` redo every person's lookups; `{"romanize_names": true}` retry English names for anyone still shown in Japanese, or whose English name isn't a reading of the Japanese one (also runs automatically with the translation backfill) |
| POST | `/v1/scrape` | `{"id": "SSNI-672-4K", "force": false, "providers": ["javbus"]}` |
| POST | `/v1/scan` | `{"dir": "/library"}` — background bulk scrape |
| GET | `/v1/translate/health` | LocalAI status + sample translation |
| GET | `/v1/translate/name?text=瀧本雫葉` | romanize one name and show the model's raw reply |
| GET | `/v1/debug/stashdb?name=Yui Tenma` | StashDB search results for a person's names, and whether each hit is accepted |
| GET | `/v1/debug/{provider}/{id}` | run one provider, show parsed record |
| GET | `/v1/stats` | anti-bot tier counters, translation stats, scan jobs |
| GET | `/images/{file}` | poster / fanart |

Interactive docs at `http://<ip>:8090/docs`.

## CLI

```bash
python -m hana parse "hhd800.com@SSNI-672-U.mp4"
python -m hana scrape SSNI-672 --force
python -m hana scan /library --dry-run
python -m hana retranslate            # all pending
python -m hana translate-test         # LocalAI check
python -m hana serve --port 8090
```

## Tests

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

Provider parsers are tested against HTML/JSON fixtures, LocalAI against a
mock server, artwork with generated images — no network needed.

## Known limitations

- Provider HTML changes over time. Parsers use multiple selectors and reject
  pages whose id does not match, but verify with `/v1/debug/{provider}/{id}`
  after updates. FANZA's newer `video.dmm.co.jp` front end is a JavaScript
  app; the HTML path relies on the classic detail page or the browser tier,
  so the official DMM API is the most robust FANZA option.
- JavFree is only queried for FC2, HEYZO and numeric uncensored ids (the
  content it adds over FANZA/JavBus).
- The plugin targets Jellyfin 10.11 (`net9.0`).
