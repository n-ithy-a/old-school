# Disclosures

The foundation uses Python 3.12, FastAPI, Pydantic Settings, SQLAlchemy, Alembic, psycopg, Uvicorn, pytest, httpx, PostgreSQL 16 with pgvector, MongoDB 7, Next.js 15, React 19, TypeScript, PostCSS, Node.js 22, Docker Compose, and GitHub Actions.

## Phase 1 additions

Evidence ingestion uses pgvector-python, python-docx (with lxml), pypdf, and Python's standard library for parsing email, JSON, CSV, and text. FastEmbed runs the BAAI/bge-small-en-v1.5 model locally through ONNX Runtime. Model weights can be downloaded on first use.

## Model provider

Phase 5 adds the `jinaai/jina-reranker-v1-tiny-en` model through FastEmbed and optionally uses the GitHub REST API for issue comments and reaction reads.

The backend calls the xAI Responses API for structured extraction and record matching. It defaults to `grok-4.3` and sends source excerpts to xAI during model calls. Requests set `store` to `false`. The frontend shell and health endpoint require no model calls. API credentials are read from the environment.

## Phase 7 additions

PyMongo reads approved MongoDB collections and change streams. PyYAML parses field mappings. The default mapping proposal uses locally sampled field names and types. The optional Grok proposal sends the schema summary to xAI without MongoDB document values.

## Final: Google Gemini provider

The backend can call the Google Gemini API (`generateContent` with a JSON response schema) instead of xAI. `LLM_PROVIDER` selects `gemini` or `xai`; when unset, xAI is used if `XAI_API_KEY` is present, otherwise Gemini. The default Gemini model for extraction, drafting, judging and analogies is `gemini-3.5-flash-lite`. Model calls send source excerpts to the selected provider. Gemini free-tier requests are paced per model and 429 responses are retried after the delay the API requests.

Every model response is cached on disk (`backend/.cache/llm`, keyed by a SHA-256 of provider, model, system prompt, prompt and schema), so re-runs and the live demo make no API calls. The cache holds model outputs derived from workspace evidence and is excluded from git. API keys are read only from the environment and never logged.
