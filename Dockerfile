# JAV Metadata Scraper — runtime image
# python:3.12-slim + httpx + Playwright (chromium) for the anti-bot browser tier.
FROM python:3.12-slim

LABEL org.opencontainers.image.source="https://github.com/AnotherAsian123/Hana" \
      org.opencontainers.image.description="JAV metadata scraper with REST API for Jellyfin (Unraid-ready)" \
      org.opencontainers.image.licenses="NOASSERTION"

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    JAVSCRAPER_CONFIG=/app/config.yaml

# System deps: gosu (privilege drop), Playwright/Chromium runtime libs,
# Noto CJK fonts so JP text renders in the browser tier.
RUN apt-get update && apt-get install -y --no-install-recommends \
        gosu tzdata \
        libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
        libxkbcommon0 libxcomposite1 libxdamage1 libxrandr2 libgbm1 \
        libasound2 libpango-1.0-0 libcairo2 libxshmfence1 \
        fonts-noto-cjk fonts-noto \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && playwright install chromium \
    && chmod -R a+rX /opt/ms-playwright

COPY javscraper ./javscraper
COPY config.yaml genre_dict.json ./
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh \
    && useradd -m -u 1000 -s /usr/sbin/nologin scraper

EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=4)"

ENTRYPOINT ["/entrypoint.sh"]
CMD ["uvicorn", "javscraper.api:app", "--host", "0.0.0.0", "--port", "8090"]
