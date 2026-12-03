"""Configuration loading.

Config is read from a YAML file (path from ``HANA_CONFIG``, default
``config.yaml``) and may be overridden by individual ``HANA_*`` env vars
for container use. Every key is optional.

Networking note: when the container runs with ``--network container:gluetun``
(Unraid "Network Type: Container -> GluetunVPN") *all* of its traffic already
leaves through the VPN, so ``net.proxy`` should be empty. The HTTP-proxy mode
is only for running Hana on a normal bridge network.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from typing import Any, Optional

try:
    import yaml  # type: ignore
    _HAVE_YAML = True
except Exception:  # pragma: no cover - yaml is expected to be present
    _HAVE_YAML = False


# Short names accepted as aliases; the full HANA_* names win.
_ENV_ALIASES = {
    "HANA_PROXY": ("PROXY",),
    "HANA_LLM_URL": ("SCRAPER_LLM_URL", "LOCALAI_URL"),
    "HANA_LLM_MODEL": ("SCRAPER_LLM_MODEL", "LOCALAI_MODEL"),
    "HANA_TRANSLATE": ("SCRAPER_TRANSLATE",),
    "HANA_DB": ("SCRAPER_DB",),
    "HANA_IMAGE_DIR": ("SCRAPER_IMAGE_DIR",),
    "HANA_API_PORT": ("SCRAPER_API_PORT",),
    "HANA_IMAGES_URL_BASE": ("SCRAPER_IMAGES_URL_BASE",),
    "HANA_TPDB_TOKEN": ("TPDB_TOKEN", "THEPORNDB_TOKEN"),
}


def _env(name: str, default: Optional[str] = None) -> Optional[str]:
    for candidate in (name, *_ENV_ALIASES.get(name, ())):
        value = os.environ.get(candidate)
        if value is not None:
            return value
    return default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class NetConfig:
    # "" = connect directly (correct when sharing Gluetun's network namespace)
    proxy: str = ""
    # per-provider override, e.g. {"javdb": "http://192.168.1.3:8889"} to send
    # one site through a second Gluetun in another country ("" = direct)
    provider_proxies: dict = field(default_factory=dict)
    timeout: float = 30.0
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    # tier 2: retry blocked pages with Chrome's TLS fingerprint (curl_cffi)
    impersonate: bool = True
    # tier 4: FlareSolverr endpoint, e.g. http://127.0.0.1:8191 ("" = off)
    flaresolverr_url: str = ""
    min_interval: float = 1.5   # per-domain spacing (seconds)
    jitter: float = 0.5
    max_retries: int = 2


@dataclass
class BrowserConfig:
    enabled: bool = True
    headless: bool = True
    settle: float = 2.5
    extra_args: list[str] = field(default_factory=list)


@dataclass
class TranslateConfig:
    enabled: bool = True
    # closed-set genre dictionary; relative paths are tried against the
    # config file's folder, the working dir, then the package folder
    genre_dict: str = "genre_dict.json"
    # LocalAI OpenAI-compatible endpoint. Use the LAN IP of the Unraid box
    # (host.docker.internal does not exist inside Gluetun's namespace).
    llm_base_url: str = "http://192.168.1.10:8080/v1"
    llm_api_key: str = "not-needed"
    llm_model: str = "Gemma4-12B-QAT-Uncensored-HauhauCS-Balanced-Q4_K_M"
    # if the exact model name is not loaded, pick the closest one LocalAI
    # reports from /v1/models
    llm_model_autodetect: bool = True
    llm_timeout: float = 120.0
    llm_max_tokens: int = 1024
    llm_temperature: float = 0.1
    # Reasoning ("thinking") models such as Gemma 4 spend tokens on a hidden
    # reasoning pass before answering. Hana asks the chat template to switch
    # thinking off (chat_template_kwargs.enable_thinking=false, dropped
    # automatically if the server rejects it) and, if the model still
    # reasons, adds this many tokens of headroom so the answer is not cut off.
    llm_disable_thinking: bool = True
    llm_reasoning_budget: int = 1024
    # extra JSON merged into every /chat/completions request (advanced)
    llm_extra_body: dict = field(default_factory=dict)
    # a single local GPU serves one request at a time well; >1 just queues
    llm_concurrency: int = 1
    target_lang: str = "en"
    # what to translate
    titles: bool = True
    overviews: bool = True
    genres: bool = True
    names: bool = True          # romanize actress/director names
    studios: bool = True        # studio / label / series names
    # genres (English, case-insensitive) dropped from the final list —
    # storefront noise rather than content
    genre_blocklist: list[str] = field(default_factory=lambda: [
        "Sample Video", "Exclusive Distribution", "DMM Exclusive", "HD", "Hi-Def",
        "High-Definition", "High Definition", "Full HD", "Subtitles"])
    # minutes between background passes that retry missing translations
    # (e.g. LocalAI was down at scrape time). 0 disables.
    backfill_interval: int = 30


@dataclass
class ImagesConfig:
    # folder the poster/fanart files are written to; share it with Jellyfin
    dir: str = "/mnt/user/JAV/posters"
    kinds: tuple[str, ...] = ("poster", "fanart")
    dedupe: bool = True
    # build a portrait poster by cropping the front half of the landscape
    # jacket when no native high-res portrait exists
    crop_poster: bool = True
    # skip portrait candidates smaller than this (provider thumbnails are
    # ~147x200 and look awful on a TV)
    min_poster_height: int = 400
    jpeg_quality: int = 95


@dataclass
class StorageConfig:
    sqlite_path: str = "/mnt/user/appdata/hana/hana.db"
    wal: bool = True


@dataclass
class ProvidersConfig:
    # order = merge priority (first non-empty scalar wins, lists are unioned)
    enabled: list[str] = field(default_factory=lambda: ["fanza", "javbus", "javdb", "theporndb", "javfree"])
    use_browser: bool = True
    # ThePornDB API token (free account -> https://theporndb.net/user/api-tokens)
    tpdb_token: str = ""
    # DMM/FANZA official affiliate API (free, https://affiliate.dmm.com/api/)
    dmm_api_id: str = ""
    dmm_affiliate_id: str = ""


@dataclass
class PeopleConfig:
    enabled: bool = True
    # actress portraits from github.com/gfriends/gfriends (index cached
    # next to the database, refreshed every N days)
    gfriends: bool = True
    gfriends_refresh_days: int = 7
    # your own groupings / main names (YAML list, see README)
    aliases_file: str = "people_aliases.yaml"
    # offer the jacket of every solo-actress release in your library as a
    # photo choice for her (front cover = professional portrait)
    library_covers: bool = True
    library_covers_max: int = 40
    # StashDB (stashdb.org, community performer database: several photos +
    # aliases per performer). Needs your own account's API key.
    stashdb_api_key: str = ""
    stashdb_url: str = "https://stashdb.org/graphql"


@dataclass
class ApiConfig:
    host: str = "0.0.0.0"
    port: int = 8090
    images_url_base: str = ""   # "" = derive from the incoming request


@dataclass
class Config:
    net: NetConfig = field(default_factory=NetConfig)
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    translate: TranslateConfig = field(default_factory=TranslateConfig)
    images: ImagesConfig = field(default_factory=ImagesConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    providers: ProvidersConfig = field(default_factory=ProvidersConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    people: PeopleConfig = field(default_factory=PeopleConfig)
    # folder of the loaded config file (for resolving relative paths)
    base_dir: str = ""


def _apply_env(cfg: Config) -> Config:
    n = cfg.net
    proxy = _env("HANA_PROXY")
    if proxy is not None:
        n.proxy = proxy.strip()
    n.user_agent = _env("HANA_UA", n.user_agent) or n.user_agent
    n.flaresolverr_url = (_env("HANA_FLARESOLVERR_URL", n.flaresolverr_url) or "").rstrip("/")
    # HANA_PROXY_<PROVIDER>=http://... (e.g. HANA_PROXY_JAVDB)
    for key, value in os.environ.items():
        if key.startswith("HANA_PROXY_") and len(key) > len("HANA_PROXY_"):
            n.provider_proxies[key[len("HANA_PROXY_"):].lower()] = value.strip()
    if _env("HANA_TIMEOUT"):
        n.timeout = float(_env("HANA_TIMEOUT") or n.timeout)

    t = cfg.translate
    if _env("HANA_TRANSLATE") is not None:
        t.enabled = _env_bool("HANA_TRANSLATE", t.enabled)
    t.llm_base_url = (_env("HANA_LLM_URL", t.llm_base_url) or t.llm_base_url).rstrip("/")
    t.llm_api_key = _env("HANA_LLM_KEY", t.llm_api_key) or t.llm_api_key
    t.llm_model = _env("HANA_LLM_MODEL", t.llm_model) or t.llm_model
    if _env("HANA_LLM_CONCURRENCY"):
        t.llm_concurrency = int(_env("HANA_LLM_CONCURRENCY") or 1)
    if _env("HANA_LLM_THINKING") is not None:
        t.llm_disable_thinking = not _env_bool("HANA_LLM_THINKING", False)
    if _env("HANA_LLM_TIMEOUT"):
        t.llm_timeout = float(_env("HANA_LLM_TIMEOUT") or t.llm_timeout)

    cfg.images.dir = _env("HANA_IMAGE_DIR", cfg.images.dir) or cfg.images.dir
    cfg.storage.sqlite_path = _env("HANA_DB", cfg.storage.sqlite_path) or cfg.storage.sqlite_path

    p = cfg.providers
    if _env("HANA_PROVIDERS"):
        p.enabled = [x.strip() for x in (_env("HANA_PROVIDERS") or "").split(",") if x.strip()]
    p.tpdb_token = _env("HANA_TPDB_TOKEN", p.tpdb_token) or p.tpdb_token
    p.dmm_api_id = _env("HANA_DMM_API_ID", p.dmm_api_id) or p.dmm_api_id
    p.dmm_affiliate_id = _env("HANA_DMM_AFFILIATE_ID", p.dmm_affiliate_id) or p.dmm_affiliate_id
    if _env("HANA_USE_BROWSER") is not None:
        p.use_browser = _env_bool("HANA_USE_BROWSER", p.use_browser)

    pe = cfg.people
    pe.stashdb_api_key = _env("HANA_STASHDB_API_KEY", pe.stashdb_api_key) or pe.stashdb_api_key

    a = cfg.api
    a.host = _env("HANA_API_HOST", a.host) or a.host
    if _env("HANA_API_PORT"):
        a.port = int(_env("HANA_API_PORT") or a.port)
    a.images_url_base = (_env("HANA_IMAGES_URL_BASE", a.images_url_base) or "").rstrip("/")
    return cfg


def load(path: Optional[str] = None) -> Config:
    """Load configuration from a YAML file plus env overrides."""
    path = path or _env("HANA_CONFIG", "config.yaml")
    cfg = Config()
    data: dict[str, Any] = {}
    if path and os.path.exists(path) and _HAVE_YAML:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        cfg.base_dir = os.path.dirname(os.path.abspath(path))
    cfg = _apply_data(cfg, data)
    cfg = _apply_env(cfg)
    return cfg


def _apply_data(cfg: Config, data: dict) -> Config:
    if not data:
        return cfg
    sections = {
        "net": cfg.net, "browser": cfg.browser, "translate": cfg.translate,
        "images": cfg.images, "storage": cfg.storage,
        "providers": cfg.providers, "api": cfg.api, "people": cfg.people,
    }
    for key, section in sections.items():
        sub = data.get(key) or {}
        if not isinstance(sub, dict):
            continue
        types = {f.name: f.type for f in fields(section)}
        for k, v in sub.items():
            if k not in types:
                continue
            if v is None:
                v = ""
            current = getattr(section, k)
            if isinstance(current, tuple) and isinstance(v, list):
                v = tuple(v)
            setattr(section, k, v)
    return cfg


def resolve_path(cfg: Config, path: str) -> Optional[str]:
    """Resolve a possibly-relative data file path (genre dict etc.)."""
    if not path:
        return None
    if os.path.isabs(path):
        return path if os.path.exists(path) else None
    for base in (cfg.base_dir, os.getcwd(), os.path.dirname(os.path.dirname(__file__)),
                 os.path.dirname(__file__)):
        if base:
            cand = os.path.join(base, path)
            if os.path.exists(cand):
                return cand
    return None
