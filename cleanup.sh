#!/usr/bin/env bash
# Stop and remove the demo environment.
#
# Default: stop auto mode, remove the container and the image.
#          Keeps the dq-data volume (simulated history) and local files.
#
# Options:
#   --volume   also delete the dq-data volume. DESTROYS the simulated billing history.
#   --local    also delete .venv, __pycache__ and data/ in this project.
#   -y         skip the confirmation prompts for --volume and --local.
#   -h         show this help.
set -uo pipefail
cd "$(dirname "$0")"

NAME=dq-agent
IMAGE=dq-agent
VOLUME=dq-data

REMOVE_VOLUME=0
REMOVE_LOCAL=0
ASSUME_YES=0
for arg in "$@"; do
  case "$arg" in
    --volume) REMOVE_VOLUME=1 ;;
    --local)  REMOVE_LOCAL=1 ;;
    -y)       ASSUME_YES=1 ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "[cleanup] Unknown option: $arg (use -h for help)" >&2; exit 2 ;;
  esac
done

confirm() {  # $1 = question; returns 0 on yes
  [[ $ASSUME_YES -eq 1 ]] && return 0
  local reply
  read -r -p "$1 [y/N] " reply
  [[ "$reply" =~ ^[Yy]$ ]]
}

echo "[cleanup] Stopping auto mode (if the API is up)..."
# The stop call can wait for an in-flight tick, so allow up to 130 s.
if curl -fsS -m 130 -X POST http://localhost:8000/demo/auto/stop >/dev/null 2>&1; then
  echo "  auto mode stopped"
else
  echo "  API not reachable, skipping"
fi

echo "[cleanup] Removing container $NAME..."
if podman rm -f "$NAME" >/dev/null 2>&1; then
  echo "  removed"
else
  echo "  not found"
fi

echo "[cleanup] Removing image $IMAGE..."
if podman rmi "$IMAGE" >/dev/null 2>&1; then
  echo "  removed"
else
  echo "  not found"
fi

if [[ $REMOVE_VOLUME -eq 1 ]]; then
  if confirm "[cleanup] Delete volume $VOLUME? This destroys the simulated billing history."; then
    if podman volume rm "$VOLUME" >/dev/null 2>&1; then
      echo "  volume $VOLUME removed"
    else
      echo "  volume $VOLUME not found"
    fi
  else
    echo "  volume $VOLUME kept"
  fi
else
  echo "[cleanup] Volume $VOLUME kept (use --volume to delete it)."
fi

if [[ $REMOVE_LOCAL -eq 1 ]]; then
  if confirm "[cleanup] Delete local .venv, __pycache__ and data/ in $(pwd)?"; then
    rm -rf .venv __pycache__ src/__pycache__ data/
    echo "  local artifacts removed"
  else
    echo "  local artifacts kept"
  fi
fi

echo "[cleanup] Done. .env was not touched."
