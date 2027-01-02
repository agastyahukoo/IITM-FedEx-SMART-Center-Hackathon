#!/bin/sh
# Adds the domains in ALLOWED_DOMAINS to the allowlist, then starts the proxy.
# An entry is an exact host (gpu.example.com) or everything below one (*.example.com).
set -eu
list=/tmp/allowlist.txt
cp /etc/tinyproxy/allowlist.txt "$list"
set -f
for entry in $(printf '%s' "${ALLOWED_DOMAINS:-}" | tr ',' ' ' | tr 'A-Z' 'a-z'); do
  host=${entry#\*.}
  case "$host" in
    *[!a-z0-9.-]* | .* | -* | *. | *..*) echo "not a domain: $entry" >&2; exit 1 ;;
    *.*) ;;
    *) echo "not a domain: $entry" >&2; exit 1 ;;
  esac
  pattern=$(printf '%s' "$host" | sed 's/\./\\./g')
  if [ "$host" = "$entry" ]; then
    printf '^%s$\n' "$pattern" >> "$list"
  else
    printf '^([a-z0-9-]+\\.)+%s$\n' "$pattern" >> "$list"
  fi
done
exec "${TINYPROXY:-tinyproxy}" -d -c /etc/tinyproxy/tinyproxy.conf
