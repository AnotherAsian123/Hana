"""Configuration loading.

Everything is optional and has sane defaults; the only thing you need to run
is a working Gluetun proxy and, for translation, a LocalAI endpoint. Config is
read from a YAML file (path from the ``JAVSCRAPER_CONFIG`` env var, defaulting
to ``config.yaml``) and may be overridden by individual ``JAVSCRAPER_*`` env
vars for container use.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Optional

try:
    import yaml  # type: ignore
    _HAVE_YAML = True
except Exception:  # pragma: no cover - yaml is expected to be present
    _HAVE_YAML = False


def _env(name: str, default: Optional[str] = None) -> Optional[str]:
    """Look up ``name`` (then any short alias used by the Unraid template)."""
    for candidate in (name, *_ENV_ALIASES.get(name, ())):
        value = os.environ.get(candidate)
        if value is not None:
            return value
    return default


# Short names the Unraid template passes (it maps ConfigName entries to env
# vars of the same name); the full JAVSCRAPER_* names always take precedence.
_ENV_ALIASES = {
    "JAVSCRAPER_PROXY": ("PROXY",),
    "JAVSCRAPER_LLM_URL": ("SCRAPER_LLM_URL",),
    "JAVSCRAPER_LLM_MODEL": ("SCRAPER_LLM_MODEL",),
    "JAVSCRAPER_TRANSLATE": ("SCRAPER_TRANSLATE",),
    "JAVSCRAPER_DB": ("SCRAPER_DB",),
    "JAVSCRAPER_IMAGE_DIR": ("SCRAPER_IMAGE_DIR",),
    "JAVSCRAPER_API_PORT": ("SCRAPER_API_PORT",),
    "JAVSCRAPER_IMAGES_URL_BASE": ("SCRAPER_IMAGES_URL_BASE",),
}


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class NetConfig:
    proxy: str = "http://gluetun:8892"
    timeout: float = 30.0
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    )
    # per-domain spacing and jitter for courtesy rate limiting
    min_interval: float = 1.5
    jitter: float = 0.5
    max_retries: int = 2


@dataclass
class BrowserConfig:
    enabled: bool = True
    headless: bool = True
    # seconds to wait for a page to settle before reading
    settle: float = 2.5
    extra_args: list[str] = field(default_factory=list)


@dataclass
class TranslateConfig:
    enabled: bool = True
    # closed-set genre dictionary path (relative to package or absolute)
    genre_dict: str = "genre_dict.json"
    # LocalAI OpenAI-compatible endpoint
    llm_base_url: str = "http://localhost:8080/v1"
    llm_api_key: str = "not-needed"
    llm_model: str = "qwen2.5"
    llm_timeout: float = 60.0
    target_lang: str = "en"


@dataclass
class ImagesConfig:
    # directory the poster/banner files are written to; ideally a volume shared
    # with Jellyfin so the plugin can hand over a local path
    dir: str = "/mnt/user/JAV/posters"
    kinds: tuple[str, ...] = ("poster", "banner")
    # skip re-download if a file with the same content hash already exists
    dedupe: bool = True


@dataclass
class StorageConfig:
    sqlite_path: str = "/mnt/user/appdata/jav-scraper/javscraper.db"
    wal: bool = True


@dataclass
class ProvidersConfig:
    # order matters: first match wins for a field, union is kept overall
    enabled: list[str] = field(default_factory=lambda: ["javbus", "fanza", "javfree", "theporndb"])
    # tier ladder: http (1) -> backoff (2) -> browser (3)
    use_browser: bool = True


@dataclass
class ApiConfig:
    host: str = "0.0.0.0"
    port: int = 8090
    # mount the images dir for direct serving at /images/...
    images_url_base: str = "http://192.168.1.1:8090/images"


@dataclass
class Config:
    net: NetConfig = field(default_factory=NetConfig)
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    translate: TranslateConfig = field(default_factory=TranslateConfig)
    images: ImagesConfig = field(default_factory=ImagesConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    providers: ProvidersConfig = field(default_factory=ProvidersConfig)
    api: ApiConfig = field(default_factory=ApiConfig)


def _apply_env(cfg: Config) -> Config:
    n = cfg.net
    n.proxy = _env("JAVSCRAPER_PROXY", n.proxy) or n.proxy
    n.user_agent = _env("JAVSCRAPER_UA", n.user_agent) or n.user_agent
    if _env("JAVSCRAPER_TIMEOUT"):
        n.timeout = float(_env("JAVSCRAPER_TIMEOUT") or n.timeout)

    t = cfg.translate
    if _env("JAVSCRAPER_TRANSLATE") is not None:
        t.enabled = _env_bool("JAVSCRAPER_TRANSLATE", t.enabled)
    t.llm_base_url = _env("JAVSCRAPER_LLM_URL", t.llm_base_url) or t.llm_base_url
    t.llm_api_key = _env("JAVSCRAPER_LLM_KEY", t.llm_api_key) or t.llm_api_key
    t.llm_model = _env("JAVSCRAPER_LLM_MODEL", t.llm_model) or t.llm_model

    cfg.images.dir = _env("JAVSCRAPER_IMAGE_DIR", cfg.images.dir) or cfg.images.dir
    cfg.storage.sqlite_path = _env("JAVSCRAPER_DB", cfg.storage.sqlite_path) or cfg.storage.sqlite_path

    a = cfg.api
    a.host = _env("JAVSCRAPER_API_HOST", a.host) or a.host
    if _env("JAVSCRAPER_API_PORT"):
        a.port = int(_env("JAVSCRAPER_API_PORT") or a.port)
    a.images_url_base = _env("JAVSCRAPER_IMAGES_URL_BASE", a.images_url_base) or a.images_url_base
    return cfg


def load(path: Optional[str] = None) -> Config:
    """Load configuration from a YAML file plus env overrides."""
    path = path or _env("JAVSCRAPER_CONFIG", "config.yaml")
    cfg = Config()
    data: dict[str, Any] = {}
    if path and os.path.exists(path) and _HAVE_YAML:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    cfg = _apply_data(cfg, data)
    cfg = _apply_env(cfg)
    return cfg


def _apply_data(cfg: Config, data: dict) -> Config:
    if not data:
        return cfg
    sections = {
        "net": cfg.net, "browser": cfg.browser, "translate": cfg.translate,
        "images": cfg.images, "storage": cfg.storage,
        "providers": cfg.providers, "api": cfg.api,
    }
    for key, section in sections.items():
        sub = data.get(key) or {}
        if not isinstance(sub, dict):
            continue
        for k, v in sub.items():
            if hasattr(section, k):
                setattr(section, k, v)
    return cfg
