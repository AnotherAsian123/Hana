#!/bin/sh
# Drop to PUID/PGID after fixing ownership of the mounted volumes.
set -e
PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
usermod -u "$PUID" scraper 2>/dev/null || true
groupmod -g "$PGID" scraper 2>/dev/null || true

# Honour TZ (Unraid passes it) for log timestamps.
if [ -n "$TZ" ] && [ -f "/usr/share/zoneinfo/$TZ" ]; then
    ln -snf "/usr/share/zoneinfo/$TZ" /etc/localtime
    echo "$TZ" > /etc/timezone
fi

# Make sure the standard mounts exist and are writable by the app user.
mkdir -p /mnt/user/JAV/posters /mnt/user/appdata/jav-scraper
chown -R "$PUID:$PGID" /mnt/user/JAV/posters /mnt/user/appdata/jav-scraper 2>/dev/null || true
exec gosu scraper "$@"
