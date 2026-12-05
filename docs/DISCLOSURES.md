# Disclosures

## Software

Backend: Python 3.12, FastAPI, Pydantic and Pydantic Settings, SQLAlchemy, Alembic, psycopg, the `pgvector`
Python package, Uvicorn, python-docx and pypdf for document parsing, pytest and httpx for tests.

Storage: PostgreSQL 16 with the pgvector extension, and MongoDB 7 for the seed-data connector demo.

Frontend: Next.js 15, React 19, TypeScript, PostCSS, Node.js 22.

Tooling: Docker Compose and GitHub Actions.

## Models and APIs

- **Google Gemini API** through Google's `google-genai` SDK is the default LLM provider.
  - `gemini-3.8-flash` (`GEMINI_EXTRACTION_MODEL`) extracts records and drafts Ask answers.
  - `gemini-3.5-flash-lite` (`GEMINI_JUDGE_MODEL`) judges record links, rewrites follow-up questions and verifies
    claims.
  - Data sent: during extraction, the text of imported spans, artifact titles and approved glossary terms. During
    Ask, the question, earlier user questions in the conversation, and retrieved evidence excerpts with their
    titles, dates and speakers. Echo does not send the answer key or evaluation data.
  - Token usage for every call is recorded in the `llm_usage` table with its workspace. Costs are not estimated.
- **FastEmbed** with ONNX Runtime and the `BAAI/bge-small-en-v1.5` model (384 dimensions) computes embeddings
  locally. The weights are downloaded from Hugging Face on first use; no evidence leaves the machine for
  embedding. Installed from `backend/requirements-embeddings.txt`.
- **Anthropic's Python SDK** remains as an optional adapter in `app/llm/client.py`. Echo does not call it by
  default and sends no data to Anthropic unless a caller supplies an Anthropic client.

No API key is stored in the repository. Additional libraries, models and APIs must be recorded here as they are
introduced.
