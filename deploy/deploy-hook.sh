#!/bin/sh
set -efu

# Install this file as a root-owned SSH forced command on the deployment host.
IFS=' '
# The caller sends a fixed vector of ASCII release identifiers. Globbing is disabled.
set -- ${SSH_ORIGINAL_COMMAND:-}
if [ "$#" -ne 5 ] || [ "$1" != release ]; then
    printf 'Expected a release command with an exact source SHA and three image digests.\n' >&2
    exit 2
fi
case "$2" in ''|*[!0-9a-f]*) exit 2 ;; esac
test "${#2}" -eq 40 || exit 2
cd /srv/lifeflow
git fetch --no-tags origin refs/heads/main
if [ "$(git rev-parse FETCH_HEAD)" != "$2" ]; then
    printf 'This release is no longer the current main revision.\n' >&2
    exit 1
fi
git checkout --detach "$2"
exec sh deploy/deploy.sh "$2" "$3" "$4" "$5"
