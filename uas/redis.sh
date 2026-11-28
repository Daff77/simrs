#!/bin/sh
set -eu

role_file=/data/.simrs-redis-upstream
valid_upstream() {
    case "$1" in
        *[!A-Za-z0-9_.-]*)
            printf '%s\n' 'Redis upstream must be a DNS name or empty for primary' >&2
            exit 1
            ;;
    esac
}

if [ "${1:-start}" = set-upstream ]; then
    upstream="${2-}"
    valid_upstream "$upstream"
    umask 077
    stage="$(mktemp /data/.simrs-redis-upstream.XXXXXX)"
    printf '%s\n' "$upstream" > "$stage"
    if [ "$(id -u)" = 0 ]; then
        chown redis:redis "$stage"
    fi
    mv "$stage" "$role_file"
    exit
fi

if [ -e /data/.simrs-fenced ]; then
    printf '%s\n' 'Node diisolasi. Jalankan rejoin dari primary aktif sebelum start.' >&2
    exit 1
fi

: "${SIMRS_REDIS_PASSWORD:?SIMRS_REDIS_PASSWORD is required}"
case "$SIMRS_REDIS_PASSWORD" in
    *[!A-Za-z0-9._~-]*)
        printf '%s\n' 'SIMRS_REDIS_PASSWORD must use URL-safe characters' >&2
        exit 1
        ;;
esac

upstream="${REDIS_UPSTREAM:-}"
if [ -f "$role_file" ]; then
    IFS= read -r upstream < "$role_file"
fi
valid_upstream "$upstream"

umask 077
config=/data/.simrs-redis.conf
stage="$(mktemp /data/.simrs-redis-config.XXXXXX)"
cat > "$stage" <<'CONF'
bind 0.0.0.0
protected-mode yes
port 6379
dir /data
appendonly yes
appendfsync everysec
maxmemory 64mb
maxmemory-policy noeviction
CONF
printf 'requirepass %s\nmasterauth %s\n' "$SIMRS_REDIS_PASSWORD" "$SIMRS_REDIS_PASSWORD" >> "$stage"
if [ -n "$upstream" ]; then
    printf 'replicaof %s 6379\n' "$upstream" >> "$stage"
fi
if [ "$(id -u)" = 0 ]; then
    chown redis:redis "$stage"
fi
mv "$stage" "$config"
exec docker-entrypoint.sh redis-server "$config"
