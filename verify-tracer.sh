#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")"
HERE="$(pwd -P)"
MODE=verify
[ "${1:-}" = "--demo" ] && MODE=demo
RESULTS=""

finish() {
  echo
  echo "  ============================================================"
  echo "   RESULT: $1"
  echo "   $2"
  echo "  ============================================================"
  if [ -n "$RESULTS" ]; then
    echo "   Results folder : $RESULTS"
    [ -f "$RESULTS/index.html" ] && echo "   Dashboard      : $RESULTS/index.html"
    [ -f "$RESULTS/Tracer-final-evidence.zip" ] && echo "   Evidence ZIP   : $RESULTS/Tracer-final-evidence.zip"
  fi
  echo
  exit "$3"
}

echo
echo "  Tracer one-click verification"
echo "  ============================="
echo "  Folder: $HERE"
echo

command -v docker >/dev/null 2>&1 || finish BLOCKED "Docker is not installed. Install Docker Desktop or Docker Engine, start it, then run ./verify-tracer.sh again." 2
docker info >/dev/null 2>&1 || finish BLOCKED "Docker is installed but not running, or this user may not use it. Start Docker and try again." 2
docker compose version >/dev/null 2>&1 || finish BLOCKED "Docker Compose v2 is missing. Install the compose plugin, then try again." 2

export TRACER_VERIFY_DOCKER="$(docker version --format '{{.Server.Version}}' 2>/dev/null)"
export TRACER_VERIFY_COMPOSE="$(docker compose version --short 2>/dev/null)"
MEM_GB=$(( $(docker info --format '{{.MemTotal}}' 2>/dev/null || echo 0) / 1073741824 ))
FREE_GB=$(( $(df -Pk . | awk 'NR==2 {print $4}') / 1048576 ))
echo "  Docker $TRACER_VERIFY_DOCKER, Compose $TRACER_VERIFY_COMPOSE, memory for containers: ${MEM_GB} GB, free disk here: ${FREE_GB} GB"
[ "$MEM_GB" -ge 6 ] || finish BLOCKED "Docker has ${MEM_GB} GB of memory; 8 GB or more is needed." 2
[ "$FREE_GB" -ge 12 ] || finish BLOCKED "Only ${FREE_GB} GB free on this disk; about 15 GB is needed for images and the local model." 2

export TRACER_VERIFY_RUN_ID="$(date +%Y%m%d-%H%M%S)-$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
export TRACER_VERIFY_RESULTS="$HERE/Tracer-results"
export TRACER_VERIFY_LAUNCHER="verify-tracer.sh"
export HOST_UID="$(id -u)" HOST_GID="$(id -g)"
PROJECT="tracer-verify-$TRACER_VERIFY_RUN_ID"
RESULTS="$TRACER_VERIFY_RESULTS/$TRACER_VERIFY_RUN_ID"
mkdir -p "$RESULTS"

echo "  Removing containers left by an earlier interrupted verification, if any ..."
docker ps -aq --filter label=tracer.verify=1 | xargs -r docker rm -f >/dev/null 2>&1
docker network ls -q --filter label=tracer.verify=1 | xargs -r docker network rm >/dev/null 2>&1
docker volume create tracer-verify-models >/dev/null

FILES=(-f compose.verify.yaml)
export TRACER_VERIFY_ACCELERATOR=cpu
if docker run --rm --gpus all --entrypoint nvidia-smi ollama/ollama:0.40.25@sha256:d77166071334b4e4f1047054cbf9492e444b2d34dcd4b4dea571ef3aeeed896d -L >/dev/null 2>&1; then
  FILES+=(-f compose.verify.gpu.yaml)
  TRACER_VERIFY_ACCELERATOR=nvidia-gpu
fi
echo "  Acceleration: $TRACER_VERIFY_ACCELERATOR"
echo "  Run ID: $TRACER_VERIFY_RUN_ID"
echo

cleanup() {
  echo "  Stopping and removing only the containers and network of run $TRACER_VERIFY_RUN_ID (the model cache is kept) ..."
  docker compose -p "$PROJECT" "${FILES[@]}" down -v --remove-orphans >/dev/null 2>&1
}
trap 'cleanup; finish BLOCKED "interrupted before the checks finished; partial results are kept" 2' INT TERM

build() {
  for attempt in 1 2; do
    docker compose -p "$PROJECT" "${FILES[@]}" build >"$RESULTS/build.log" 2>&1 && return 0
    echo "  Build attempt $attempt failed, see $RESULTS/build.log"
  done
  return 1
}

open_file() {
  if command -v open >/dev/null 2>&1; then open "$1" >/dev/null 2>&1 &
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 &
  fi
}

if [ "$MODE" = demo ]; then
  if (command -v lsof >/dev/null && lsof -iTCP:8080 -sTCP:LISTEN >/dev/null 2>&1) || (command -v ss >/dev/null && ss -ltn 2>/dev/null | grep -q ':8080 '); then
    finish BLOCKED "Port 8080 is already in use. Stop the program using it and try the demo again." 2
  fi
  build || finish BLOCKED "The verifier image could not be built; see $RESULTS/build.log" 2
  echo "  Starting the demo at http://127.0.0.1:8080 . Press Ctrl-C to stop it."
  (sleep 25; open_file "http://127.0.0.1:8080") &
  docker compose -p "$PROJECT" "${FILES[@]}" run --rm -p 127.0.0.1:8080:8080 -e TRACER_VERIFY_MODE=demo verifier
  cleanup
  exit 0
fi

echo "  Building the verifier image (first run downloads several GB; later runs reuse it) ..."
if ! build; then
  cleanup
  finish BLOCKED "The verifier image could not be built; see $RESULTS/build.log (network or disk)." 2
fi
echo "  Running every check. On a CPU-only machine this takes about 45-90 minutes; with a GPU about 20-30 minutes."
echo "  Progress is shown below and saved in $RESULTS/logs/verifier.log"
echo
docker compose -p "$PROJECT" "${FILES[@]}" run --rm verifier
cleanup
trap - INT TERM

STATUS=BLOCKED
REASON="the verifier stopped before writing a result; see $RESULTS/logs"
if [ -f "$RESULTS/RESULT.txt" ]; then
  read -r STATUS REASON <"$RESULTS/RESULT.txt"
fi
case "$STATUS" in PASS) CODE=0 ;; FAIL) CODE=1 ;; *) CODE=2 ;; esac
[ -f "$RESULTS/index.html" ] && open_file "$RESULTS/index.html"
finish "$STATUS" "$REASON" "$CODE"
