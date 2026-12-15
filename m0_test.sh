#!/usr/bin/env bash
# Run from a fresh namespace created by: unshare -Urn bash m0_test.sh
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [[ $(readlink /proc/self/ns/net) == "$(readlink /proc/1/ns/net)" ]]; then
    echo 'Run with: unshare -Urn bash m0_test.sh' >&2
    exit 1
fi

ip link set lo up
run_dir=$(mktemp -d)
pids=()
cleanup() {
    local result=$?
    for pid in "${pids[@]}"; do
        kill "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    done
    if (( result != 0 )); then
        for log in "$run_dir"/server-*.log; do
            if [[ -f "$log" ]]; then
                cat "$log" >&2
            fi
        done
    fi
    rm -rf -- "$run_dir"
}
trap cleanup EXIT

server_dir=$PWD/upstream/FileListServer
if [[ ! -f "$server_dir/target/FileListServer-1.0.0.jar" ]]; then
    echo 'Initialize the submodule and build FileListServer as described in README.md.' >&2
    exit 1
fi
ln -s "$server_dir/conf" "$server_dir/files" "$run_dir/"
for port in 5000 5001; do
    (
        cd "$run_dir"
        exec java -Djava.net.preferIPv4Stack=true \
            -cp "$server_dir/target/FileListServer-1.0.0.jar:$server_dir/target/lib/*" \
            server.FileListServer "$port"
    ) > "$run_dir/server-$port.log" 2>&1 &
    pids+=("$!")
done

for port in 5000 5001; do
    for attempt in {1..50}; do
        if [[ -n $(ss -Hlun "sport = :$port") ]]; then
            break
        fi
        sleep 0.1
    done
    if [[ -z $(ss -Hlun "sport = :$port") ]]; then
        echo "Server did not bind UDP $port" >&2
        exit 1
    fi
done
ss -Hlun '( sport = :5000 or sport = :5001 )'
python3 m0_smoke.py

# All unclassified traffic uses the first band. Only selected UDP replies use netem.
tc qdisc add dev lo root handle 1: prio bands 3 priomap 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
tc qdisc add dev lo parent 1:2 handle 20: netem delay 120ms
for port in 5000 5001; do
    tc filter add dev lo parent 1: protocol ip prio 1 u32 \
        match ip protocol 17 0xff match ip sport "$port" 0xffff flowid 1:2
    python3 m0_smoke.py --shaped-port "$port"
    tc filter del dev lo parent 1: protocol ip prio 1
done
tc qdisc del dev lo root
