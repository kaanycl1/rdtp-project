#!/usr/bin/env bash
# Start the course test bed for a demo, as upstream/FileListServer/docker_start.sh
# does: the unchanged tc_policy.sh with the course policies is the container's
# main process, and FileListServer listens on UDP 5000 and 5001. The tc log
# ("setting rate on eth0 4 ...") is printed here until Ctrl-C, which removes
# the container. Run the client from another terminal once "ready" appears.
# FILES_DIR=DIR serves DIR as /app/files instead of the fixtures.
# Usage: benchmarks/course_docker/serve.sh
set -uo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
image=rdtp-course-server
name=rdtp-course
policies=upstream/FileListServer/tc

docker build --platform linux/amd64 -q -t "$image" benchmarks/course_docker > /dev/null || exit 1
docker rm -f "$name" > /dev/null 2>&1
trap 'docker rm -f "$name" > /dev/null 2>&1' EXIT

docker run -d --rm --platform linux/amd64 -w /app/tc \
    -p 5000:5000/udp -p 5001:5001/udp --name "$name" \
    -v "$(pwd)/$policies/policy1:/app/tc/policy1" \
    -v "$(pwd)/$policies/policy2:/app/tc/policy2" \
    ${FILES_DIR:+-v "$(cd "$FILES_DIR" && pwd):/app/files"} \
    --cap-add=NET_ADMIN "$image" /bin/bash ./tc_policy.sh > /dev/null || exit 1
for port in 5000 5001; do
    docker exec -d -w /app "$name" java -classpath './FileListServer-1.0.0.jar:./lib/*' \
        server.FileListServer "$port"
done

# A datagram that reaches a published UDP port before the server binds it
# breaks Docker Desktop's forwarding for that port until the container is
# recreated, so say "ready" only once both servers listen.
for _ in {1..120}; do
    if docker exec "$name" sh -c 'netstat -lun | grep -q ":5000 " && netstat -lun | grep -q ":5001 "'; then
        echo "ready: FileListServer listens on UDP 5000 and 5001; tc log follows (Ctrl-C stops)"
        docker logs --follow "$name"
        exit 0
    fi
    sleep 0.5
done
echo "servers did not start" >&2
exit 1
