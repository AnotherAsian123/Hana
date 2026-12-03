# Hana — JAV metadata service for Jellyfin
# python:3.12-slim + httpx + Pillow + Playwright Chromium (anti-bot tier)
# bookworm pinned: Debian 12 is a Playwright-supported distro for --with-deps
FROM python:3.12-slim-bookworm

LABEL org.opencontainers.image.source="https://github.com/AnotherAsian123/Hana" \
      org.opencontainers.image.description="JAV metadata scraper with LocalAI translation and a REST API for Jellyfin (Unraid-ready)" \
      org.opencontainers.image.licenses="NOASSERTION"

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HANA_CONFIG=/app/config.yaml

WORKDIR /app
COPY requirements.txt .
# libatomic1: required by Playwright's bundled Node driver (missing from slim).
# Playwright pulls the exact Chromium runtime libraries it needs (--with-deps);
# Noto CJK keeps Japanese text renderable in the browser tier.
# apt-get upgrade: pick up Debian security fixes at build time (e.g. libbrotli,
# CVE-2026-111497). No standalone Python brotli package is installed, so
# httpx never asks sites for Brotli; curl_cffi bundles a patched decoder.
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends gosu tzdata fonts-noto-cjk libatomic1 \
    && pip install --no-cache-dir -r requirements.txt \
    && playwright install --with-deps chromium \
    && chmod -R a+rX /opt/ms-playwright \
    && rm -rf /var/lib/apt/lists/* /root/.cache

COPY hana ./hana
COPY config.yaml genre_dict.json people_aliases.yaml ./
COPY entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

EXPOSE 8090
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=4)"

ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "hana.api:app", "--host", "0.0.0.0", "--port", "8090", "--proxy-headers"]
