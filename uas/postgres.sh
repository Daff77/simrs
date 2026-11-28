#!/bin/sh
set -eu

export PGDATA="${PGDATA:-/var/lib/postgresql/data}"
export POSTGRES_USER="${POSTGRES_USER:-postgres}"
export POSTGRES_DB="${POSTGRES_DB:-postgres}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is required}"
: "${SIMRS_DB_KEY:?SIMRS_DB_KEY is required}"
: "${SIMRS_REPL_PASSWORD:?SIMRS_REPL_PASSWORD is required}"

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

as_postgres() {
    if [ "$(id -u)" = 0 ]; then
        gosu postgres "$@"
    else
        "$@"
    fi
}

bootstrap_psql() {
    psql --no-psqlrc --set=ON_ERROR_STOP=1 --username="$POSTGRES_USER" --dbname=postgres "$@"
}

init_primary() {
    bootstrap_psql <<'SQL'
\getenv replica_password SIMRS_REPL_PASSWORD
SELECT 'CREATE ROLE replicator'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'replicator')
\gexec
ALTER ROLE replicator WITH LOGIN REPLICATION PASSWORD :'replica_password';
REVOKE CONNECT ON DATABASE postgres, template1 FROM PUBLIC;
SQL

    for domain in pasien dokter jadwal apotek rawatinap billing auth; do
        simrs_database="db_$domain"
        simrs_domain_password="$(printf '%s:%s' "$SIMRS_DB_KEY" "$domain" | sha256sum | cut -d ' ' -f 1)"
        export simrs_domain_password
        bootstrap_psql --set=domain="$domain" --set=app_database="$simrs_database" <<'SQL'
\getenv app_password simrs_domain_password
SELECT format('CREATE ROLE %I', :'domain')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'domain')
\gexec
ALTER ROLE :"domain" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'app_password';
SELECT format('CREATE DATABASE %I OWNER %I', :'app_database', :'domain')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'app_database')
\gexec
ALTER DATABASE :"app_database" OWNER TO :"domain";
REVOKE ALL ON DATABASE :"app_database" FROM PUBLIC;
SQL
    done
    unset simrs_domain_password

    if ! grep -Fqx 'host replication replicator all scram-sha-256' "$PGDATA/pg_hba.conf"; then
        printf '\n%s\n' 'host replication replicator all scram-sha-256' >> "$PGDATA/pg_hba.conf"
    fi
    touch "$PGDATA/.simrs-initialized"
}

write_passfile() {
    case "$SIMRS_REPL_PASSWORD" in
        *'
'*) fail 'SIMRS_REPL_PASSWORD cannot contain a newline' ;;
    esac
    passfile=/var/lib/postgresql/.simrs-pgpass
    escaped_password="$(printf '%s' "$SIMRS_REPL_PASSWORD" | sed 's/[\\:]/\\&/g')"
    (
        umask 077
        printf '*:5432:replication:replicator:%s\n' "$escaped_password" > "$passfile"
    )
    chmod 600 "$passfile"
    if [ "$(id -u)" = 0 ]; then
        chown postgres:postgres "$passfile"
    fi
}

clone_standby() {
    : "${PG_UPSTREAM:?PG_UPSTREAM is required for standby bootstrap}"
    : "${PG_STANDBY_NAME:?PG_STANDBY_NAME is required for standby bootstrap}"
    case "$PG_UPSTREAM:$PG_STANDBY_NAME" in
        *[!A-Za-z0-9_.:-]*) fail 'Replication host and standby name must be DNS-safe names' ;;
    esac

    if [ -d "$PGDATA" ] && [ -n "$(ls -A "$PGDATA")" ]; then
        fail "Refusing to clone standby into nonempty PGDATA without PG_VERSION: $PGDATA"
    fi

    attempt=0
    until pg_isready --host="$PG_UPSTREAM" --port=5432 --username=replicator --timeout=2 --quiet; do
        attempt=$((attempt + 1))
        [ "$attempt" -lt 60 ] || fail "PostgreSQL upstream $PG_UPSTREAM did not become ready"
        sleep 2
    done

    conninfo="host=$PG_UPSTREAM port=5432 user=replicator application_name=$PG_STANDBY_NAME passfile=$passfile connect_timeout=5"
    if [ "$PGDATA" = /var/lib/postgresql/data ]; then
        mkdir -p "$PGDATA"
        if [ "$(id -u)" = 0 ]; then
            chown postgres:postgres "$PGDATA"
        fi
        as_postgres pg_basebackup --dbname="$conninfo" --pgdata="$PGDATA" --write-recovery-conf --wal-method=stream --no-password --checkpoint=fast
        return
    fi

    mkdir -p "${PGDATA%/*}"
    staging="$(mktemp -d "${PGDATA%/*}/.simrs-standby.XXXXXX")"
    trap 'if [ -n "$staging" ] && [ -d "$staging" ]; then rm -rf -- "$staging"; fi' EXIT
    trap 'exit 143' TERM
    trap 'exit 130' INT
    if [ "$(id -u)" = 0 ]; then
        chown postgres:postgres "$staging"
    fi
    as_postgres pg_basebackup --dbname="$conninfo" --pgdata="$staging" --write-recovery-conf --wal-method=stream --no-password --checkpoint=fast
    if [ -d "$PGDATA" ]; then
        rmdir "$PGDATA"
    fi
    mv "$staging" "$PGDATA"
    staging=
    trap - EXIT TERM INT
}

if [ "${1:-start}" = init-primary ]; then
    init_primary
    exit
fi

write_passfile
if [ "${1:-start}" = clone-only ]; then
    clone_standby
    exit
fi
if [ -e /var/lib/postgresql/data/.simrs-fenced ]; then
    fail 'Node diisolasi. Jalankan rejoin dari primary aktif sebelum start.'
fi

case "${PG_ROLE:-primary}" in
    primary)
        if [ -s "$PGDATA/PG_VERSION" ] && [ ! -e "$PGDATA/.simrs-initialized" ]; then
            fail "PGDATA already exists but SIMRS initialization is incomplete: $PGDATA"
        fi
        if [ ! -s "$PGDATA/PG_VERSION" ]; then
            cat > /docker-entrypoint-initdb.d/50-simrs.sh <<'SH'
#!/bin/sh
exec sh /opt/simrs/postgres.sh init-primary
SH
            chmod 755 /docker-entrypoint-initdb.d/50-simrs.sh
        fi
        ;;
    standby)
        if [ ! -s "$PGDATA/PG_VERSION" ]; then
            clone_standby
        fi
        ;;
    *) fail 'PG_ROLE must be primary or standby' ;;
esac

export POSTGRES_HOST_AUTH_METHOD=scram-sha-256
exec docker-entrypoint.sh postgres \
    -c shared_buffers=96MB \
    -c work_mem=2MB \
    -c max_connections=80 \
    -c wal_level=replica \
    -c max_wal_senders=6 \
    -c wal_keep_size=256MB
