#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
compose=(docker compose -f docker-compose.prod.yml)

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required. Install Docker Engine and the Compose plugin first." >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "The Docker Compose plugin is required." >&2
  exit 1
fi
if [[ ! -f .env ]]; then
  echo "Create .env with PUBLIC_HOST, POSTGRES_PASSWORD, GROQ_API_KEY, and ECHO_REVIEW_TOKENS." >&2
  exit 1
fi
if [[ ! -s demo/snapshot.sql ]]; then
  echo "demo/snapshot.sql is missing or empty." >&2
  exit 1
fi
if [[ ! -d backend/.cache/llm ]]; then
  echo "Warning: backend/.cache/llm is absent; the database will restore, but live demo answers may call Groq." >&2
else
  cache_files=$(find backend/.cache/llm -type f -name '*.json' | wc -l | tr -d ' ')
  echo "Found ${cache_files} cached model responses alongside the SQL snapshot."
fi

echo "Starting production services and building the frontend for PUBLIC_HOST..."
"${compose[@]}" up -d --build

wait_for_backend() {
  for attempt in $(seq 1 90); do
    if "${compose[@]}" exec -T backend python -c \
      'import urllib.request; urllib.request.urlopen("http://localhost:8000/health", timeout=3)' \
      >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  echo "Backend health check did not pass within 180 seconds." >&2
  "${compose[@]}" ps
  return 1
}

wait_for_backend
"${compose[@]}" exec -T backend python -m alembic upgrade head

workspace_count=$("${compose[@]}" exec -T postgres sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atqc "SELECT count(*) FROM workspaces"' 2>/dev/null || true)
if [[ "${workspace_count//[[:space:]]/}" == "0" ]]; then
  echo "Restoring the demo database snapshot into the empty database..."
  "${compose[@]}" stop backend frontend mongo-sync github-worker github-sync >/dev/null
  "${compose[@]}" exec -T postgres sh -c \
    'dropdb -U "$POSTGRES_USER" --if-exists --force "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
  "${compose[@]}" exec -T postgres sh -c \
    'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1' < demo/snapshot.sql
  "${compose[@]}" up -d backend frontend mongo-sync github-worker github-sync
  wait_for_backend
else
  echo "Demo workspace data already exists; leaving the database intact."
fi

echo "Checking Groq key and configured models (the key value is not displayed)..."
"${compose[@]}" exec -T backend python -m app.llm.check

public_host=$(sed -n 's/^PUBLIC_HOST=//p' .env | tail -n 1 | tr -d '\r"')
if [[ -z "$public_host" ]]; then
  echo "PUBLIC_HOST is missing in .env." >&2
  exit 1
fi
echo "Echo is ready at http://${public_host}:3000"
