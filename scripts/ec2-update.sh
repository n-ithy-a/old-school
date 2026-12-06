#!/usr/bin/env bash
# Pull the latest code on the EC2 host and restart Echo's app services. Data in Postgres is kept.
#   bash scripts/ec2-update.sh            # backend + frontend
#   bash scripts/ec2-update.sh backend    # backend-only change (faster)
set -euo pipefail
cd "$(dirname "$0")/.."
git pull --ff-only
targets=("${@:-backend frontend}")
# shellcheck disable=SC2068
docker compose build ${targets[@]}
docker compose up -d --no-deps backend frontend github-sync
docker compose exec -T backend alembic upgrade head
for _ in $(seq 1 40); do curl -sf -o /dev/null http://localhost:8000/health && break; sleep 3; done
curl -s http://localhost:8000/health; echo
docker ps --format "{{.Names}}: {{.Status}}"
