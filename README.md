# Echo

Echo is a prototype organizational memory system. This repository currently contains **Phase 0 only**: a FastAPI health endpoint, a Next.js shell, a PostgreSQL usage ledger, an Anthropic structured-output adapter, and local services. Evidence ingestion and product features are planned for later phases.

## Run locally

Prerequisites: Docker Desktop with its engine running. Copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY` when using LLM features. Phase 0 health and tests do not need an API key.

```sh
docker compose up --build
```

Visit http://localhost:3000 and http://localhost:8000/health. The health response should be `{"status":"ok","database":"ok"}` after PostgreSQL starts and the migration completes.

## Test without Docker

Use Python 3.12 and Node 22:

```sh
cd backend
python -m pip install -r requirements-dev.txt
python -m pytest -q
cd ../frontend
npm install
npm run lint
npm run build
```

## Scope

The attached build prompt defines Phases 1–8. This checkpoint intentionally stops after Phase 0 for review. No dataset, cloud deployment, or live connector is included yet.

