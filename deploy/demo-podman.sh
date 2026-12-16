#!/usr/bin/env bash
# Deploy the PMS stack onto the lab container host with podman, mirroring the
# Kubernetes topology in deploy/k8s/:
#
#   nginx (LB, published on :7001)  ->  3 stateless app replicas (least_conn)
#                                       sharing one data volume (SQLite+uploads)
#
# Usage: ./deploy/demo-podman.sh   (PUBLISH_PORT=7002 ./deploy/demo-podman.sh to change port)
set -euo pipefail
cd "$(dirname "$0")/.."

APP_IMAGE=localhost/pms-app:latest
NGINX_IMAGE=localhost/pms-nginx:latest
POD=pms
VOLUME=pms-data
PUBLISH_PORT=${PUBLISH_PORT:-7001}

echo "==> Building images (this can take a few minutes the first time)…"
podman build -q -t "$APP_IMAGE" -f deploy/Containerfile.app .
podman build -q -t "$NGINX_IMAGE" -f deploy/Containerfile.nginx .

echo "==> Resetting previous deployment…"
podman rm -f "${POD}-app1" "${POD}-app2" "${POD}-app3" "${POD}-nginx" "${POD}-volinit" >/dev/null 2>&1 || true
podman pod rm -f "$POD" >/dev/null 2>&1 || true
podman volume rm "$VOLUME" >/dev/null 2>&1 || true

podman volume create "$VOLUME" >/dev/null
echo "==> Initialising shared volume ownership (uid 10001, as in the k8s manifests)…"
podman run --rm -v "${VOLUME}":/data docker.io/library/alpine:latest chown -R 10001:10001 /data

podman pod create --name "$POD" -p "${PUBLISH_PORT}":80 >/dev/null

if [ -n "${MODEL_API_KEY:-}" ]; then
  echo "==> MODEL_API_KEY present: Care Assist (staff + patient chat) will use the live LLM, with the offline fallback if unreachable."
else
  echo "==> No MODEL_API_KEY in this shell: Care Assist will use the offline fallback engine."
fi

echo "==> Starting 3 app replicas on the shared volume…"
for i in 1 2 3; do
  port=$((8000 + i))
  # -e MODEL_API_KEY (no value) forwards the key from this shell's environment
  # into the container without putting the secret on the command line.
  podman run -d --pod "$POD" --name "${POD}-app${i}" \
    -e PMS_DATA_DIR=/data \
    ${MODEL_API_KEY:+-e MODEL_API_KEY} \
    -v "${VOLUME}:/data" \
    "$APP_IMAGE" \
    uvicorn app.main:app --host 0.0.0.0 --port "$port" >/dev/null
done

echo "==> Starting nginx load balancer (least_conn over :8001-:8003)…"
podman run -d --pod "$POD" --name "${POD}-nginx" \
  -e APP_UPSTREAM_SERVERS="server 127.0.0.1:8001; server 127.0.0.1:8002; server 127.0.0.1:8003;" \
  "$NGINX_IMAGE" >/dev/null

echo "==> Waiting for the full chain (nginx -> app -> database)…"
ok=0
for _ in $(seq 1 90); do
  if podman exec "${POD}-nginx" wget -q -O /dev/null http://127.0.0.1/api/readyz 2>/dev/null; then
    ok=1
    break
  fi
  sleep 2
done
if [ "$ok" != "1" ]; then
  echo "Stack did not become ready; recent logs:" >&2
  podman logs --tail 20 "${POD}-app1" >&2 || true
  exit 1
fi

echo
podman pod ps --filter "name=${POD}" --format table
echo
echo "PMS stack is up behind nginx on port ${PUBLISH_PORT}."
echo "Logins: admin/admin123 · drchen/clin123 · recep/rec123"
echo "LB proof: podman logs ${POD}-nginx | grep upstream=   (watch it rotate across :8001-8003)"