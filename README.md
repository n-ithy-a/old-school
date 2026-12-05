# Echo

Echo is a prototype organizational memory system. Phase 3 adds source cited answers and historical questions to workspace evidence review.

## Run locally

Start Docker Desktop. If you do not have a `.env` file yet, copy `.env.example` to `.env`. The frontend shell, health endpoint, and tests run without an API key.

```sh
docker compose up --build
```

Visit http://localhost:3000 and http://localhost:8000/health. The health response should be `{"status":"ok","database":"ok"}` after PostgreSQL starts and the migration completes.

## Test without Docker

Use Python 3.12 and Node 22.

```sh
cd backend
python -m pip install -r requirements-dev.txt
python -m pytest -q
cd ../frontend
npm install
npm run lint
npm run build
```

## Import into a workspace

Echo imports any dataset in the format described in [the dataset contract](docs/DATASET_CONTRACT.md). Start the databases with `docker compose up -d postgres mongo`. The Echo MongoDB listens on host port 27018. From the `backend` directory, install the dependencies and apply the migrations. The first embedding run downloads the model weights.

```powershell
python -m pip install -r requirements.txt -r requirements-embeddings.txt
python -m alembic upgrade head
python -m app.ingest validate-dataset ../dataset
python ../infra/seed_mongo.py ../dataset/seeds/mongo
python -m app.ingest create-workspace "Example Company"
python -m app.ingest import ../dataset --workspace WORKSPACE_ID
```

`validate-dataset` checks the layout and manifest without writing anything. `import` reads `artifacts/` and the Mongo records named by `seeds/mongo/README.json`. Use `--mongo-files` to read the seed files directly instead of MongoDB, or `--no-mongo` to skip them. The command reports artifact and span counts, unchanged artifacts, items imported as restricted because the manifest doesn't list them, and warnings.

- `--dry-run` shows what would change without writing.
- `--no-embeddings` checks parsing offline. Run the import again without it to add embeddings.
- `--exclude relative/path` skips another folder or file. Evaluation folders (`answer_key`, `world`, `_work` and similar) are never read.

Running `import` again writes only new or changed artifacts.

Manage workspaces with `list-workspaces`, `reset-workspace --workspace ID` (removes extracted records and the glossary, keeps the evidence) and `delete-workspace --workspace ID` (asks for confirmation unless you pass `--yes`). The `folder` and `mongo` commands import an `artifacts/` folder, a plain evidence folder or a MongoDB instance on their own. Run `python -m app.ingest --help` for the full list.

## Extract and review records

Create a Gemini API key in [Google AI Studio](https://aistudio.google.com/api-keys) and set `GEMINI_API_KEY` in the repository's `.env`. Echo defaults to Gemini 3.8 Flash for extraction and Gemini 3.5 Flash-Lite for record matching. You can override them with `GEMINI_EXTRACTION_MODEL` and `GEMINI_JUDGE_MODEL`. On a free-tier key, set `GEMINI_EXTRACTION_MODEL=gemini-3.5-flash-lite`, which has a larger daily quota. Echo spaces requests to `GEMINI_REQUESTS_PER_MINUTE` (default 10). It waits and retries when Gemini returns 429 and gives a retry delay up to `GEMINI_MAX_RETRY_WAIT` seconds (default 120). A longer wait, such as an exhausted daily quota, stops the run with exit code 3. Run the same command later and extraction resumes where it stopped. Echo sends source text to the Gemini API during extraction.

If you already ran Echo with Docker, rebuild the backend after changing providers:

```powershell
docker compose up -d --build backend
```

From `backend`, run these commands after importing the workspace:

```powershell
python -m alembic upgrade head
python -m app.ingest extract --workspace WORKSPACE_ID
```

Run extraction again after each new import. The CLI reports the number of extracted and unchanged artifacts. An unchanged artifact with the same extraction model and schema has no new model calls. Use `--no-embeddings` on the extraction command to use title similarity for merge candidates on a machine without FastEmbed. To limit cost while trying Echo, extract one dated slice with `--since 2026-01-01 --until 2026-02-01`; undated artifacts are skipped by a slice. If a record's quote is not found verbatim in its source, Echo drops that record, logs it in the `extraction_failures` table and continues. The command reports dropped records by reason. Use `--retry-failed` to re-extract the artifacts that had drops.

Add a review token to `.env`, using a random secret as the JSON key and the imported workspace ID as the scope:

```dotenv
ECHO_REVIEW_TOKENS='{"REPLACE_WITH_RANDOM_SECRET":{"workspace_id":"WORKSPACE_ID","groups":[],"admin":true}}'
```

Restart the API after editing tokens. Open [Evidence review](http://localhost:3000/records) and enter the token. Select a record version to see its original quotes. On the Glossary tab, an admin token can edit and approve terms. Group-restricted records require a token with an allowed group. Use separate tokens for separate workspaces.

## Ask questions

Once your workspace has imported evidence, open [Ask Echo](http://localhost:3000/ask) and enter the same review token. Ask a question, then ask a follow-up in the same conversation. Hover over a citation to read the quote or select it to see the quote highlighted in the source span. The **As of** field limits evidence to the end of the selected UTC day. Undated spans are unavailable for historical questions.

Ask combines text matches, local vector matches when the workspace has embeddings, and one hop of related graph evidence. You can use Ask without graph extraction, and imports made with `--no-embeddings` can still match by text. Gemini drafts individual claims, then a separate model call checks those claims against their exact quotes. Echo omits unsupported claims and abstains when none can be verified.

