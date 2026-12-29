#!/bin/sh
set -eu
install -m 0600 /run/secrets/database_key /run/tls/server.key
install -m 0644 /run/secrets/database_certificate /run/tls/server.crt
exec docker-entrypoint.sh "$@"
