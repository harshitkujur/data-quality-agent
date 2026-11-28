#!/usr/bin/env bash
# Build the image and start the agent with auto mode on.
#
# Usage:
#   ./startup.sh                  normal days only (no defects)
#   ./startup.sh --defects        inject defects on 20% of ticks
#   ./startup.sh --defects=0.5    inject defects on 50% of ticks
#
# Environment overrides: AUTO_INGEST_SECONDS (default 30), AUTO_DEFECT_PROB
# (default 0.0; --defects sets it to 0.2 unless a value is given).
set -euo pipefail
cd "$(dirname "$0")"

IMAGE=dq-agent
NAME=dq-agent
TICK_SECONDS="${AUTO_INGEST_SECONDS:-30}"   # one simulated day per tick
DEFECT_PROB="${AUTO_DEFECT_PROB:-0.0}"      # 0 = normal data only

for arg in "$@"; do
  case "$arg" in
    --defects)   DEFECT_PROB="0.2" ;;
    --defects=*) DEFECT_PROB="${arg#--defects=}" ;;
    -h|--help)   sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "[startup] Unknown option: $arg (use -h for help)" >&2; exit 2 ;;
  esac
done

if [[ ! "$DEFECT_PROB" =~ ^(0(\.[0-9]+)?|1(\.0+)?|\.[0-9]+)$ ]]; then
  echo "[startup] Defect probability must be between 0 and 1, got: $DEFECT_PROB" >&2
  exit 2
fi

if [[ ! -f .env ]]; then
  echo "[startup] .env not found. Run: cp .env.example .env, then fill in your values." >&2
  exit 1
fi

echo "[startup] Building image $IMAGE..."
podman build -t "$IMAGE" -f Containerfile .

echo "[startup] Starting $NAME (AUTO_INGEST_SECONDS=$TICK_SECONDS, AUTO_DEFECT_PROB=$DEFECT_PROB)..."
podman run -d --replace --name "$NAME" -p 8000:8000 \
  --env-file .env \
  -e AUTO_INGEST_SECONDS="$TICK_SECONDS" \
  -e AUTO_DEFECT_PROB="$DEFECT_PROB" \
  -v dq-data:/data "$IMAGE" >/dev/null

# First start takes 1-2 minutes (heavy imports), so poll instead of guessing.
echo "[startup] Waiting for the API on http://localhost:8000 ..."
ready=0
for _ in $(seq 1 60); do
  if curl -fsS -m 3 http://localhost:8000/demo/stats >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 5
done

if [[ $ready -ne 1 ]]; then
  echo "[startup] API did not respond within 5 minutes. Check: podman logs $NAME" >&2
  exit 1
fi

echo "[startup] API is up."
curl -fsS http://localhost:8000/demo/auto/status
echo
echo "[startup] Follow the agent logs with: podman logs -f $NAME"
echo "[startup] Stop with: ./cleanup.sh"
