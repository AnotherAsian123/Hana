#!/bin/sh
# Drop to PUID/PGID after fixing ownership of the mounted volumes.
set -e
PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
usermod -u "$PUID" scraper 2>/dev/null || true
groupmod -g "$PGID" scraper 2>/dev/null || true
# Best-effort ownership fix for the two standard Unraid mounts.
chown -R "$PUID:$PGID" /mnt/user/JAV /mnt/user/appdata/jav-scraper 2>/dev/null || true
exec gosu "scraper" "$@"
