#!/bin/sh
set -eu

PGDATA_DIR="${PGDATA:-/var/lib/postgresql/data}"
PRIMARY_HOST="${PRIMARY_DB_HOST:-postgres}"
PRIMARY_PORT="${PRIMARY_DB_PORT:-5432}"
REPLICATOR_USER="${REPLICATOR_USER:-replicator}"
REPLICATOR_PASSWORD="${REPLICATOR_PASSWORD:-replicator_dev_password}"

if [ ! -s "${PGDATA_DIR}/PG_VERSION" ]; then
  echo "[replica-entrypoint] Waiting for primary ${PRIMARY_HOST}:${PRIMARY_PORT}..."
  until pg_isready -h "${PRIMARY_HOST}" -p "${PRIMARY_PORT}" -U msb_admin -d modular_saas >/dev/null 2>&1; do
    sleep 1
  done

  echo "[replica-entrypoint] Primary is ready; running pg_basebackup into ${PGDATA_DIR}..."
  rm -rf "${PGDATA_DIR:?}"/*
  PGPASSWORD="${REPLICATOR_PASSWORD}" pg_basebackup \
    -h "${PRIMARY_HOST}" \
    -p "${PRIMARY_PORT}" \
    -U "${REPLICATOR_USER}" \
    -D "${PGDATA_DIR}" \
    -Fp \
    -Xs \
    -P \
    -R
fi

chown -R postgres:postgres "${PGDATA_DIR}"
chmod 0700 "${PGDATA_DIR}"

exec docker-entrypoint.sh postgres -c hot_standby=on
