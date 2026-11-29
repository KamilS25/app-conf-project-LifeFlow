#!/bin/sh
set -eu
umask 077

archive=${1:?Supply the encrypted backup file}
recipient=${LIFEFLOW_BACKUP_RECIPIENT:?Set the path to the backup certificate}
key=${LIFEFLOW_BACKUP_PRIVATE_KEY:?Set the path to the private recovery key}
verifier=${LIFEFLOW_BACKUP_VERIFY_KEY:?Set the path to the trusted backup signing public key}
journal=${LIFEFLOW_DELETION_JOURNAL:?Set the path to the current account deletion journal}
test -r "$journal" || exit 2
case "${PGDATABASE:-}" in lifeflow_restore_?*) ;; *) printf 'Select a dedicated lifeflow_restore_* database.\n' >&2; exit 2 ;; esac
test -n "${PGHOST:-}" && test -n "${PGUSER:-}" || exit 2
existing=$(psql -X --no-password -Atqc "SELECT count(*) FROM pg_tables WHERE schemaname='public'")
if [ "$existing" != 0 ]; then printf 'The recovery database must be empty.\n' >&2; exit 2; fi

work=$(mktemp -d)
script_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
producer=''
cleanup() {
    if [ -n "$producer" ]; then kill "$producer" 2>/dev/null || :; wait "$producer" 2>/dev/null || :; fi
    rm -f "$work/backup.cms" "$work/backup.sig" "$work/dump" "$work/erased-accounts.log"
    rmdir "$work"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

cp "$archive" "$work/backup.cms"
cp "$archive.sig" "$work/backup.sig"
openssl dgst -sha256 -verify "$verifier" -signature "$work/backup.sig" "$work/backup.cms"
cp "$journal" "$work/erased-accounts.log"
if LC_ALL=C grep -Eqv '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' "$work/erased-accounts.log"; then
    printf 'The account deletion journal is invalid.\n' >&2
    exit 2
fi
decrypt() {
    openssl cms -decrypt -binary -inform DER -in "$work/backup.cms" -recip "$recipient" -inkey "$key"
}
# Authenticate the exact private copy before allowing PostgreSQL to read the dump.
decrypt > /dev/null
mkfifo "$work/dump"
decrypt > "$work/dump" &
producer=$!
pg_restore --no-password --single-transaction --exit-on-error --no-owner --no-acl --dbname="$PGDATABASE" < "$work/dump"
wait "$producer"
producer=''
psql -X --no-password --set=ON_ERROR_STOP=1 --file="$script_dir/replay-deletions.sql" < "$work/erased-accounts.log"
printf 'Backup restored to isolated database %s.\n' "$PGDATABASE"
