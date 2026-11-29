#!/bin/sh
set -eu

repo=KamilS25/app-conf-project-LifeFlow
registry=ghcr.io/kamils25/app-conf-project-lifeflow
local_test=false
if [ "${1:-}" = --local ]; then local_test=true; shift; fi
if [ "$#" -ne 4 ]; then
    printf 'Usage: sh deploy.sh [--local] <commit SHA> <app digest> <database digest> <proxy digest>\n' >&2
    exit 2
fi
source_sha=$1
case "$source_sha" in ''|*[!0-9a-f]*) exit 2 ;; esac
test "${#source_sha}" -eq 40 || exit 2
shift

if [ "$local_test" = true ]; then
    for ref in "$@"; do
        case "$ref" in lifeflow-hardening-*:local) ;; *) exit 2 ;; esac
    done
    APP_IMAGE=$1 POSTGRES_IMAGE=$2 CADDY_IMAGE=$3
else
    for digest in "$@"; do
        case "$digest" in sha256:*) hash=${digest#sha256:} ;; *) exit 2 ;; esac
        case "$hash" in ''|*[!0-9a-f]*) exit 2 ;; esac
        test "${#hash}" -eq 64 || exit 2
    done
    APP_IMAGE="$registry@$1" POSTGRES_IMAGE="$registry-postgres@$2" CADDY_IMAGE="$registry-caddy@$3"
    for image in "$APP_IMAGE" "$POSTGRES_IMAGE" "$CADDY_IMAGE"; do
        gh attestation verify "oci://$image" --repo "$repo" \
            --signer-workflow "$repo/.github/workflows/ci.yml" \
            --source-ref refs/heads/main --source-digest "$source_sha" >/dev/null
    done
fi
export APP_IMAGE POSTGRES_IMAGE CADDY_IMAGE

cd "$(dirname "$0")"
compose() { docker compose --env-file .env -f compose.yaml "$@"; }
environment=$(compose config --environment)
domain=$(printf '%s\n' "$environment" | sed -n 's/^DOMAIN=//p')
bind=$(printf '%s\n' "$environment" | sed -n 's/^LIFEFLOW_BIND_IP=//p')
port=$(printf '%s\n' "$environment" | sed -n 's/^LIFEFLOW_HTTPS_PORT=//p')
confirmation=$(printf '%s\n' "$environment" | sed -n 's/^REQUIRE_EMAIL_CONFIRMATION=//p')
smtp=$(printf '%s\n' "$environment" | sed -n 's/^SMTP_HOST=//p')
sender=$(printf '%s\n' "$environment" | sed -n 's/^SMTP_FROM=//p')
unset environment
test -n "$domain" || exit 2
if [ "$local_test" = true ]; then
    if [ "$domain" != localhost ] || [ "$bind" != 127.0.0.1 ]; then
        printf 'Local mode requires DOMAIN=localhost and LIFEFLOW_BIND_IP=127.0.0.1.\n' >&2
        exit 2
    fi
else
    test -f privacy/erased-accounts.log || {
        printf 'Public deployment requires a writable account deletion journal.\n' >&2
        exit 2
    }
    case "${confirmation:-true}" in
        true)
            test -n "$smtp" && test -n "$sender" || {
                printf 'Email confirmation requires SMTP_HOST and SMTP_FROM.\n' >&2
                exit 2
            }
            ;;
        false) ;;
        *)
            printf 'REQUIRE_EMAIL_CONFIRMATION must be true or false.\n' >&2
            exit 2
            ;;
    esac
    compose pull --policy missing
fi
compose up -d --wait --wait-timeout 120

umask 077
release_file=$(mktemp .release.env.XXXXXX)
certificate_file="${release_file}.crt"
health_file="${release_file}.health"
trap 'rm -f "$release_file" "$certificate_file" "$health_file"' EXIT

set --
if [ "$domain" = localhost ]; then
    for attempt in 1 2 3 4 5 6 7 8; do
        if compose cp proxy:/data/caddy/pki/authorities/local/root.crt "$certificate_file" 2>/dev/null; then break; fi
        sleep 1
    done
    test -s "$certificate_file" || exit 1
    set -- --cacert "$certificate_file"
fi
url="https://${domain}:${port:-443}/health"
status=$(curl --fail --silent --show-error --retry 8 --retry-all-errors \
    --retry-delay 2 --connect-timeout 5 --max-time 10 \
    --output "$health_file" --write-out '%{http_code}' "$@" "$url")
if [ "$status" != 200 ]; then printf 'Expected HTTP 200 from %s.\n' "$url" >&2; exit 1; fi

printf 'SOURCE_SHA=%s\nAPP_IMAGE=%s\nPOSTGRES_IMAGE=%s\nCADDY_IMAGE=%s\n' \
    "$source_sha" "$APP_IMAGE" "$POSTGRES_IMAGE" "$CADDY_IMAGE" > "$release_file"
if [ -f .release.env ] && ! cmp -s .release.env "$release_file"; then
    cp .release.env .previous-release.env
fi
mv -f "$release_file" .release.env
printf 'Deployed %s. %s passed.\n' "$source_sha" "$url"
