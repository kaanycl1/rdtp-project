#!/usr/bin/env bash
# One path versus two paths under the course tc policies, on this Linux host.
# Needs root (or CAP_NET_ADMIN) and replaces the root qdisc on lo and eth0.
# Usage: benchmarks/tc/compare.sh FILE OFFSET... ; results go to $RESULTS.
# REPEATS=N runs each case N times.
set -uo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
server_dir=$PWD/upstream/FileListServer
file=${1:?usage: compare.sh FILE OFFSET...}
shift
(( $# )) || set -- 0 30 60 90 120 150
results=${RESULTS:-benchmarks/results/tc}
mkdir -p "$results"
work=$(mktemp -d)
pids=()

clear_tc() {
    killall -q tc_policy.sh
    sleep 0.2
    tc qdisc del dev lo root 2>/dev/null
    tc qdisc del dev eth0 root 2>/dev/null
}
cleanup() {
    clear_tc
    kill "${pids[@]}" 2>/dev/null
    rm -rf -- "$work"
}
trap cleanup EXIT

if [[ ! -f $server_dir/target/FileListServer-1.0.0.jar ]]; then
    echo 'Build FileListServer first, as described in README.md.' >&2
    exit 1
fi
mkdir "$work/run"
ln -s "$server_dir/conf" "$server_dir/files" "$work/run/"
for port in 5000 5001; do
    (cd "$work/run" && exec java -Djava.net.preferIPv4Stack=true \
        -cp "$server_dir/target/FileListServer-1.0.0.jar:$server_dir/target/lib/*" \
        server.FileListServer "$port") > "$work/server-$port.log" 2>&1 &
    pids+=("$!")
done
for port in 5000 5001; do
    for _ in {1..50}; do
        [[ -n $(ss -Hlun "sport = :$port") ]] && break
        sleep 0.2
    done
done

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
        clear_tc
        (cd "$work/tc-$offset" && exec ./tc_policy.sh > /dev/null 2>&1) &
        sleep 1
        out=$results/$file-$mode-$offset-r$run.json
        python3 -m rdtp ${paths[@]+"${paths[@]}"} "$file" -o "$work/out" \
            --expect-file "$server_dir/files/$file" --json --stall-timeout 60 \
            > "$out" 2> "$work/client.log" \
            || { echo "$mode offset=$offset failed: $(tail -1 "$work/client.log")" >&2; rm -f "$out"; }
        echo "$mode offset=$offset run=$run done"
    done
    done
done
python3 benchmarks/tc/summarize.py "$results" "$file"
