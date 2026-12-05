# Disclosures

The foundation uses Python 3.12, FastAPI, Pydantic Settings, SQLAlchemy, Alembic, psycopg, Uvicorn, pytest, httpx, PostgreSQL 16 with pgvector, MongoDB 7, Next.js 15, React 19, TypeScript, PostCSS, Node.js 22, Docker Compose, and GitHub Actions.

## Phase 1 additions

Evidence ingestion uses pgvector-python, python-docx (with lxml), pypdf, and Python's standard library for parsing email, JSON, CSV, and text. FastEmbed runs the BAAI/bge-small-en-v1.5 model locally through ONNX Runtime. Model weights can be downloaded on first use.

## Model provider

Phase 5 adds the `jinaai/jina-reranker-v1-tiny-en` model through FastEmbed and optionally uses the GitHub REST API for issue comments and reaction reads.

The backend calls Google's Gemini generateContent API for structured extraction and record matching. It defaults to `gemini-3.5-flash` for extraction and `gemini-3.5-flash-lite` for judging and analogies. Source excerpts are sent to Google during model calls. A second API key can be configured for authentication, billing, or quota failures. The frontend shell and health endpoint require no model calls. API credentials are read from the environment.

## Phase 7 additions

PyMongo reads approved MongoDB collections and change streams. PyYAML parses field mappings. The default mapping proposal uses locally sampled field names and types. The optional Gemini proposal sends the schema summary to Gemini without MongoDB document values.
