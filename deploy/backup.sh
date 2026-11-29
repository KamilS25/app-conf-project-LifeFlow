#!/usr/bin/env bash
set -euo pipefail
umask 077

backup_dir=${LIFEFLOW_BACKUP_DIR:?Set LIFEFLOW_BACKUP_DIR}
offsite_dir=${LIFEFLOW_BACKUP_OFFSITE_DIR:?Mount the offsite destination and set LIFEFLOW_BACKUP_OFFSITE_DIR}
recipient=${LIFEFLOW_BACKUP_RECIPIENT:?Set the path to the public backup certificate}
signer=${LIFEFLOW_BACKUP_SIGNING_KEY:?Set the path to the backup signing private key}
retention=${LIFEFLOW_BACKUP_RETENTION_DAYS:?Set the approved number of retention days}
case "$retention" in ''|0|*[!0-9]*) exit 2 ;; esac
test -d "$backup_dir" && test -d "$offsite_dir" && test -f "$recipient" && test -r "$signer" || exit 2
backup_dir=$(cd "$backup_dir" && pwd -P)
offsite_dir=$(cd "$offsite_dir" && pwd -P)
if [ "$backup_dir" = / ] || [ "$offsite_dir" = / ] || [ "$backup_dir" = "$offsite_dir" ]; then
    printf 'Use separate dedicated backup directories.\n' >&2
    exit 2
fi

work=$(mktemp -d "$backup_dir/.lifeflow-backup.XXXXXXXX")
offsite_tmp=''
offsite_signature=''
cleanup() {
    rm -f "$work/backup.cms" "$work/backup.sig"
    rmdir "$work"
    if [ -n "$offsite_tmp" ]; then rm -f "$offsite_tmp"; fi
    if [ -n "$offsite_signature" ]; then rm -f "$offsite_signature"; fi
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

cd "$(dirname "$0")"
docker compose --env-file .env --env-file .release.env run --rm --no-deps -T database-client -ec '
    export PGPASSWORD="$(cat /run/secrets/db_backup)"
    exec pg_dump --no-password --format=custom --no-owner --no-acl
' | openssl cms -encrypt -stream -binary -aes-256-gcm -outform DER "$recipient" > "$work/backup.cms"
openssl dgst -sha256 -sign "$signer" < "$work/backup.cms" > "$work/backup.sig"

name="lifeflow-$(date -u +%Y%m%dT%H%M%SZ)-${work##*.}.pgdump.cms"
offsite_tmp=$(mktemp "$offsite_dir/.lifeflow-copy.XXXXXXXX")
offsite_signature=$(mktemp "$offsite_dir/.lifeflow-signature.XXXXXXXX")
cp "$work/backup.cms" "$offsite_tmp"
cp "$work/backup.sig" "$offsite_signature"
cmp -s "$work/backup.cms" "$offsite_tmp"
cmp -s "$work/backup.sig" "$offsite_signature"
mv "$offsite_signature" "$offsite_dir/$name.sig"
offsite_signature=''
mv "$offsite_tmp" "$offsite_dir/$name"
offsite_tmp=''
mv "$work/backup.sig" "$backup_dir/$name.sig"
mv "$work/backup.cms" "$backup_dir/$name"

for directory in "$backup_dir" "$offsite_dir"; do
    find "$directory" -maxdepth 1 -type f \( -name 'lifeflow-????????T??????Z-????????.pgdump.cms' \
        -o -name 'lifeflow-????????T??????Z-????????.pgdump.cms.sig' \) -mtime "+$retention" -delete
done
printf 'Encrypted backup saved to both destinations: %s\n' "$name"
