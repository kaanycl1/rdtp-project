#!/usr/bin/env bash
# One path versus two paths against the course's Docker setup, with the client
# on this host. Mirrors upstream/FileListServer/docker_start.sh: ports 5000 and
# 5001 are published, policy1 and policy2 are mounted into /app/tc, and the
# unchanged tc_policy.sh shapes the container's eth0. Each run uses a fresh
# container and phase-shifted policies, so it starts OFFSET seconds into the cycle.
# Needs Docker and a free UDP 5000 and 5001. REPEATS=N runs each case N times.
# FILES_DIR=DIR serves DIR as /app/files instead of the fixtures, as docker_start.sh does.
# Usage: benchmarks/course_docker/compare.sh FILE [OFFSET...]
set -uo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
file=${1:?usage: compare.sh FILE [OFFSET...]}
shift
(( $# )) || set -- 0 30 60 90 120 150
results=${RESULTS:-benchmarks/results/course_docker}
image=rdtp-course-server
name=rdtp-course
server_dir=upstream/FileListServer
files_dir=${FILES_DIR:-$server_dir/files}
mkdir -p "$results"
work=$(mktemp -d)
trap 'docker rm -f "$name" > /dev/null 2>&1; rm -rf -- "$work"' EXIT

docker build --platform linux/amd64 -q -t "$image" benchmarks/course_docker > /dev/null || exit 1

repeats=${REPEATS:-1}
for offset in "$@"; do
    python3 benchmarks/tc/shift_policy.py "$server_dir/tc" "$work/tc-$offset" "$offset"
    for run in $(seq "$repeats"); do
    for mode in A B AB; do
        case $mode in
            A) paths=(--path A=127.0.0.1:5000) ;;
            B) paths=(--path B=127.0.0.1:5001) ;;
            AB) paths=() ;;
        esac
        docker rm -f "$name" > /dev/null 2>&1
        docker run -d --rm --platform linux/amd64 -w /app/tc \
            -p 5000:5000/udp -p 5001:5001/udp --name "$name" \
            -v "$work/tc-$offset/policy1:/app/tc/policy1" \
            -v "$work/tc-$offset/policy2:/app/tc/policy2" \
            ${FILES_DIR:+-v "$(cd "$FILES_DIR" && pwd):/app/files"} \
            --cap-add=NET_ADMIN "$image" sleep infinity > /dev/null || exit 1
        for port in 5000 5001; do
            docker exec -d -w /app "$name" java -classpath './FileListServer-1.0.0.jar:./lib/*' \
                server.FileListServer "$port"
        done
        # A datagram that reaches a published UDP port before the server binds it
        # breaks Docker Desktop's forwarding for that port until the container is
        # recreated, so wait inside the container before sending from the host.
        ready=
        for _ in {1..120}; do
            if docker exec "$name" sh -c 'netstat -lun | grep -q ":5000 " && netstat -lun | grep -q ":5001 "'; then
                ready=1
                break
            fi
            sleep 0.5
        done
        [[ -n $ready ]] || { echo "servers did not start" >&2; exit 1; }
        docker exec -d -w /app/tc "$name" /bin/bash ./tc_policy.sh
        sleep 1
        out=$results/$file-$mode-$offset-r$run.json
        python3 -m rdtp ${paths[@]+"${paths[@]}"} "$file" -o "$work/out" \
            --expect-file "$files_dir/$file" --json --stall-timeout 60 \
            > "$out" 2> "$work/client.log" \
            || { echo "$mode offset=$offset failed: $(tail -1 "$work/client.log")" >&2; rm -f "$out"; }
        echo "$mode offset=$offset run=$run done"
    done
    done
done
python3 benchmarks/tc/summarize.py "$results" "$file"
