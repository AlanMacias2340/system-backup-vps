#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required. Install Docker with the Compose plugin, then try again." >&2
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose is not available. Install the Docker Compose plugin, then try again." >&2
  exit 1
fi

if [[ ! -f .env ]]; then
  echo "Missing .env. Copy .env.example to .env and configure the required secrets first." >&2
  exit 1
fi

if [[ "${1:-}" == "backend" ]]; then
  echo "Rebuilding and restarting the backend..."
  docker compose build --pull --no-cache backend
  docker compose up -d --no-deps backend
  echo "Backend restarted. Open Storage in the app to trigger the Google Drive check, then inspect diagnostics with:"
  echo "docker compose logs -f backend"
  exit 0
fi

echo "Updating dependencies and rebuilding the application images..."
docker compose build --pull --no-cache

echo "Running backend tests..."
docker compose run --rm --no-deps \
  -v "$ROOT_DIR/backend/tests:/tmp/backend-tests:ro" \
  backend python -m unittest discover -s /tmp/backend-tests -v

echo "Starting the system..."
docker compose up -d --remove-orphans

WEB_PORT="${WEB_PORT:-$(awk -F= '$1 == "WEB_PORT" { print $2; exit }' .env)}"
WEB_PORT="${WEB_PORT:-8080}"
echo "System is running at http://127.0.0.1:${WEB_PORT}"
