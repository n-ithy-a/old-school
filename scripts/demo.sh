#!/usr/bin/env sh
# Echo demo (macOS/Linux/Git Bash): same steps as demo.ps1.
set -eu
cd "$(dirname "$0")/.."
DB="${ECHO_DB_NAME:-echo_final}"
[ -f .env ] || { echo "Copy .env.example to .env first"; exit 1; }
docker compose up -d --wait postgres mongo
[ "$(docker compose exec -T postgres psql -U echo -d postgres -tAc "select 1 from pg_database where datname='$DB'")" = "1" ] || \
  docker compose exec -T postgres psql -U echo -d postgres -c "create database $DB"
docker compose up -d --build backend frontend mongo-sync github-worker github-sync
for i in $(seq 60); do curl -fs http://localhost:8000/health >/dev/null && break || sleep 2; done
docker compose exec -T backend alembic upgrade head
WS=$(docker compose exec -T backend python -m app.ingest ensure-workspace Northwind | sed 's/.*"workspace_id": "\([^"]*\)".*/\1/')
COUNT=$(docker compose exec -T postgres psql -U echo -d "$DB" -tAc "select count(*) from artifacts where workspace_id='$WS'")
if [ "$COUNT" = "0" ]; then
  docker compose exec -T backend python -m app.ingest folder /dataset/artifacts --workspace "$WS"
  docker compose exec -T backend python -m app.ingest folder /dataset/seeds/mongo --mongo-seeds --workspace "$WS"
fi
for f in dataset/seeds/mongo/*.json; do
  name=$(basename "$f" .json); [ "$name" = "README" ] && continue
  docker compose exec -T mongo mongoimport --quiet --uri "mongodb://localhost:27017/?directConnection=true" \
    --db "${name%%.*}" --collection "${name#*.}" --jsonArray --drop < "$f"
done
docker compose exec -T backend python -m app.ingest extract --workspace "$WS"
docker compose exec -T backend python -m app.ingest monitor --workspace "$WS"
[ "${SKIP_EVAL:-0}" = "1" ] || docker compose exec -T backend python -m app.eval run --dataset /dataset --workspace "$WS" \
  --split dev --allow-model-calls gemini --label Northwind --group platform --group product-eng --group cs-team --group leads --group proj-kestrel --group incidents --group random --group announcements
echo "Dashboard http://localhost:3000 | Decisions /decisions | Ask /ask | Scoreboard /scoreboard | API http://localhost:8000/docs"
echo "Review token: ECHO_REVIEW_TOKENS in .env (workspace $WS)"
