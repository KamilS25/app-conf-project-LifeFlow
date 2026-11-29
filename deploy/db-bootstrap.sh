#!/bin/sh
set -eu

export PGPASSWORD="$(cat /run/secrets/db_admin)"
export MIGRATION_PASSWORD="$(cat /run/secrets/db_migrator)"
export RUNTIME_PASSWORD="$(cat /run/secrets/db_runtime)"
export BACKUP_PASSWORD="$(cat /run/secrets/db_backup)"
if [ -z "$PGPASSWORD" ] || [ -z "$MIGRATION_PASSWORD" ] || [ -z "$RUNTIME_PASSWORD" ] || [ -z "$BACKUP_PASSWORD" ]; then
    printf 'The database secret files must be nonempty.\n' >&2
    exit 2
fi
exec psql -X --no-password --quiet --set=ON_ERROR_STOP=1 --file=/bootstrap/db-roles.sql
