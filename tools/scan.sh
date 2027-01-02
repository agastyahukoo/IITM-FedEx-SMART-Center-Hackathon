#!/bin/bash
set -eu
if [ $# -lt 2 ]; then
  echo "usage: tools/scan.sh OUTPUT_FOLDER IMAGE..." >&2
  exit 2
fi
output=$(mkdir -p "$1" && cd "$1" && pwd)
shift
root=$(cd "$(dirname "$0")/.." && pwd)
image=aquasec/trivy:0.71.0@sha256:016eae51fdcf989332a5404af7e8f625cd5d95d7c0907a221d080a996f556500
scanner() {
  # shellcheck disable=SC2086
  docker run --rm ${SCANNER_OPTIONS:-} -v /var/run/docker.sock:/var/run/docker.sock \
    -v tracer-scanner:/root/.cache/trivy -v "$output:/out" -v "$root:/src:ro" "$image" \
    --quiet "$@"
}
found=0
# The folders of recorded incidents hold evidence, such as an old requirements.txt. Nothing installs it.
skip="--skip-dirs /src/runs --skip-dirs /src/.venv --skip-dirs /src/ui/node_modules --skip-dirs /src/eval/*/folders"
scanner fs $skip --format cyclonedx --output /out/dependencies.cdx.json /src
scanner fs $skip --scanners vuln --include-dev-deps --format json --output /out/dependencies.json /src
scanner convert --format table --severity HIGH,CRITICAL /out/dependencies.json
scanner convert --format json --severity HIGH,CRITICAL --exit-code 1 --output /dev/null /out/dependencies.json || found=1
for name in "$@"; do
  file=$(printf '%s' "$name" | sed 's/@sha256:.*//' | tr '/:' '--')
  scanner image --scanners vuln,license --format json --output "/out/$file.json" "$name"
  scanner convert --format cyclonedx --output "/out/$file.cdx.json" "/out/$file.json"
  scanner image --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 "$name" || found=1
done
if [ "$found" -ne 0 ]; then
  echo "A high or critical vulnerability with a released fix was found; see $output" >&2
fi
exit "$found"
