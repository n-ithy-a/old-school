# Disclosures

Echo is built with Python 3.12, FastAPI, Pydantic Settings, SQLAlchemy, Alembic, psycopg, Uvicorn, pytest, httpx, PostgreSQL 16 with pgvector, MongoDB 7, Next.js 15, React 19, TypeScript, Node.js 22, Docker Compose, and GitHub Actions.

Evidence ingestion uses pgvector-python, python-docx, pypdf, and the Python standard library for email, JSON, CSV and text. FastEmbed runs `BAAI/bge-small-en-v1.5` locally through ONNX Runtime. Model weights may download on first use.

## Live model provider

Groq is the configured live provider. Echo sends the source excerpts needed for extraction, answering, premise checks, evaluation, and analogy suggestions to the selected Groq model. Ask drafts atomic claims and independently checks each claim against its exact cited quote before showing it. API credentials are read from environment variables and are not logged.

The current defaults are `openai/gpt-oss-120b` for extraction, drafting and judging, and `openai/gpt-oss-20b` for query rewrite and claim verification. `LLM_PROVIDER=groq` is the default. Older Gemini and xAI client code remains selectable only by explicitly setting the provider; the supplied Compose configurations pass Groq settings and do not silently switch providers.

Successful model responses are stored in the local disk cache at `backend/.cache/llm`, keyed by provider, answering model, workspace-scoped prompt, and schema. Declines are not cached. The cache contains content derived from evidence and is gitignored. The EC2 package carries this directory separately from the PostgreSQL SQL dump so the pair can replay the demo offline.

## Other external services

PyMongo reads administrator-approved MongoDB collections and change streams. PyYAML parses field mappings. The optional Groq schema proposal sends collection names, field names, and types, but not MongoDB document values. GitHub integration uses the GitHub REST API for issue comments and reactions when configured; the worker stays idle without its token and repository mapping.

GitHub issues (when `GITHUB_REPO` and `GITHUB_TOKEN` are set) are read from that one repository through the GitHub REST API: repository name, visibility and link; each issue's number, title, body, labels, state, author login, dates and link; and each comment's body, author login and date. Pull requests are skipped. Nothing else from GitHub is read, and the sync never writes to GitHub; only `infra/seed_github.py` creates issues, comments and labels, and only when run by hand. Webhook deliveries are accepted only with a valid `GITHUB_WEBHOOK_SECRET` signature. Issue text then goes to Groq for extraction and the Premise Monitor like any other evidence. The token is sent only in the `Authorization` header to `api.github.com` and is never logged or returned by the API.

The frontend shell and health endpoints do not require model calls. API keys, workspace review tokens, and webhook secrets must remain in `.env`; that file and generated datasets, caches, database dumps, and deployment archives are not committed.
