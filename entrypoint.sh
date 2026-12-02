#!/bin/sh
# Hana container entrypoint: seed editable config into appdata, fix volume
# ownership, then drop to PUID:PGID.
set -e
PUID="${PUID:-99}"
PGID="${PGID:-100}"
APPDATA="${HANA_APPDATA:-/mnt/user/appdata/jav-scraper}"
POSTERS="${JAVSCRAPER_IMAGE_DIR:-/mnt/user/JAV/posters}"

if [ -n "$TZ" ] && [ -f "/usr/share/zoneinfo/$TZ" ]; then
    ln -snf "/usr/share/zoneinfo/$TZ" /etc/localtime
    echo "$TZ" > /etc/timezone
fi

mkdir -p "$POSTERS" "$APPDATA"

# First start: copy the default config + genre dictionary into appdata so
# they can be edited from Unraid and survive image updates.
for f in config.yaml genre_dict.json; do
    [ -f "$APPDATA/$f" ] || cp "/app/$f" "$APPDATA/$f"
done
export JAVSCRAPER_CONFIG="${JAVSCRAPER_CONFIG_OVERRIDE:-$APPDATA/config.yaml}"

# Only walk the trees when ownership is actually wrong (large poster dirs).
for d in "$APPDATA" "$POSTERS"; do
    if [ "$(stat -c %u:%g "$d")" != "$PUID:$PGID" ]; then
        chown -R "$PUID:$PGID" "$d" 2>/dev/null || true
    fi
done

export HOME=/tmp
exec gosu "$PUID:$PGID" "$@"
