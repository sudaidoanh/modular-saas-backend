#!/bin/sh
set -eu

HBA_FILE="${PGDATA}/pg_hba.conf"
RULE="host replication replicator all scram-sha-256"

if [ -f "${HBA_FILE}" ] && ! grep -Fq "${RULE}" "${HBA_FILE}"; then
  printf '\n%s\n' "${RULE}" >> "${HBA_FILE}"
fi
