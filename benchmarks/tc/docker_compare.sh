#!/usr/bin/env bash
# Run compare.sh inside a Linux container, for hosts without tc such as macOS.
# Needs Docker. Usage: benchmarks/tc/docker_compare.sh FILE [OFFSET...]
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
mkdir -p benchmarks/results/tc
docker build -q -t rdtp-tc benchmarks/tc > /dev/null
docker run --rm --cap-add NET_ADMIN \
    -v "$PWD":/work:ro -v "$PWD/benchmarks/results/tc":/results \
    -e RESULTS=/results -e REPEATS="${REPEATS:-1}" -e PYTHONDONTWRITEBYTECODE=1 \
    rdtp-tc benchmarks/tc/compare.sh "$@"
