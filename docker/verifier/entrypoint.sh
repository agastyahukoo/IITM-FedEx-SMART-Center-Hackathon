#!/bin/bash
set -uo pipefail
run_id="${TRACER_VERIFY_RUN_ID:-local}"
out="/results/${run_id}"
mkdir -p "$out/logs"
exec > >(tee -a "$out/logs/verifier.log") 2>&1

secret() { head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
for role in MIGRATOR APP_API APP_WORKER APP_GATEWAY APP_MODELS; do export "TRACER_PASSWORD_${role}=$(secret)"; done

useradd --system --no-create-home --shell /usr/sbin/nologin tracer-app 2>/dev/null || true
export TRACER_STACK_USER=tracer-app
find /tracer/eval /tracer/tests/data -name 'expected*.json' -exec chmod 600 {} +
find /tracer/eval -name '_identifiers.txt' -exec chmod 600 {} +

pgdata=/var/lib/tracer-verify/pg
mkdir -p "$pgdata" && chown postgres:postgres "$pgdata"
pwfile=$(mktemp) && printf '%s' "$TRACER_PASSWORD_MIGRATOR" > "$pwfile" && chown postgres "$pwfile"
bin=/usr/lib/postgresql/16/bin
setpriv --reuid=postgres --regid=postgres --init-groups "$bin/initdb" -D "$pgdata" -U migrator --pwfile="$pwfile" -A scram-sha-256 >/dev/null
rm -f "$pwfile"
pglog=/var/lib/tracer-verify/postgres.log
touch "$pglog" && chown postgres "$pglog"
if ! setpriv --reuid=postgres --regid=postgres --init-groups "$bin/pg_ctl" -D "$pgdata" -l "$pglog" \
  -o "-c listen_addresses=127.0.0.1 -c unix_socket_directories=/tmp -c max_connections=200" -w start >/dev/null; then
  cp "$pglog" "$out/logs/postgres.log"
  echo "BLOCKED the disposable database inside the verifier did not start; see logs/postgres.log" > "$out/RESULT.txt"
  exit 2
fi
echo "disposable database ready"

if [ "${TRACER_VERIFY_MODE:-verify}" = "demo" ]; then
  cd /tracer && TRACER_STACK_LISTEN=0.0.0.0 python -m eval.lab_live
  exit 0
fi

flags=()
[ "${TRACER_VERIFY_OFFLINE:-0}" = "1" ] && flags+=(--offline)
cd /tracer
python -m eval.verify --output "$out" --repeats "${TRACER_VERIFY_REPEATS:-3}" "${flags[@]}" ${TRACER_VERIFY_SKIP:+--skip $TRACER_VERIFY_SKIP}
code=$?

setpriv --reuid=postgres --regid=postgres --init-groups "$bin/pg_ctl" -D "$pgdata" -m fast stop >/dev/null 2>&1
cp "$pglog" "$out/logs/postgres.log" 2>/dev/null
if [ -n "${HOST_UID:-}" ]; then chown -R "${HOST_UID}:${HOST_GID:-$HOST_UID}" "$out" 2>/dev/null; fi
exit $code
