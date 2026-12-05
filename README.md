# Echo

**Echo remembers *why* your organization decided things, and tells you when that reason stops being true.** It reads chat, email, meetings, docs, tickets and MongoDB records, extracts each decision together with the assumptions it rests on, and keeps watching. When new evidence breaks an assumption, the decision is flagged **At Risk**, with the quote that broke it. Echo finds forgotten fixes in other teams even when they use different jargon. It answers questions only with verified citations, and declines when the evidence is silent. Any question can be asked "as of" an earlier date. A hidden answer key scores Echo against a plain vector-RAG baseline.

```mermaid
flowchart LR
  subgraph Sources
    F[Folder export<br/>chat, email, docs, tickets]
    M[(MongoDB<br/>change streams)]
    G[GitHub issues<br/>webhook]
  end
  F & M --> I[Ingest<br/>spans + provenance + ACL]
  I --> E[Extract<br/>decisions, assumptions,<br/>commitments, problems]
  E --> KG[(PostgreSQL + pgvector<br/>versioned graph)]
  KG --> PM[Premise Monitor<br/>At Risk alerts]
  KG --> A[Ask<br/>draft → verify → cite or decline]
  KG --> AN[Analogies<br/>glossary jargon bridge]
  G --> AN
  PM & A & AN --> UI[Next.js UI<br/>Dashboard, Decisions, Ask, Scoreboard]
  KG --> EV[Eval harness<br/>Echo vs RAG baseline] --> UI
  LLM[[Gemini or xAI<br/>disk-cached]] -.-> E & PM & A & AN & EV
```

### Quick start (3 commands)

```powershell
copy .env.example .env      # set GEMINI_API_KEY and ECHO_REVIEW_TOKENS
# put the Northwind dataset in .\dataset (artifacts/, seeds/, answer_key/)
powershell -ExecutionPolicy Bypass -File .\demo.ps1     # or: make demo
```

Open http://localhost:3000 and paste a token key from `ECHO_REVIEW_TOKENS`. Re-runs are answered from the LLM disk cache (`backend/.cache/llm`), so they make no API calls. If anything fails live, restore the snapshot with `make restore` (see [docs/DEMO.md](docs/DEMO.md)).

### Current limitations

- Access uses workspace review tokens (`ECHO_REVIEW_TOKENS`), not a full login.
- Only evidence Echo has scanned or synced is known. Nothing is fetched live at question time.
- Comments Echo posts on external GitHub issues are copies. Later edits there do not flow back.
- On the Gemini free tier, each model has a small daily quota. Echo falls back across models and caches every response. A cold first run of the full dataset can still need more than one day's quota.

See [docs/FINAL_NOTES.md](docs/FINAL_NOTES.md) for decisions and cut scope, and [docs/DEMO.md](docs/DEMO.md) for the 5-minute demo script.

---

Echo is a prototype organizational memory system. Phase 5 adds cited suggestions for similar incidents and optional GitHub issue delivery.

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

Start PostgreSQL with `docker compose up -d postgres`. From the `backend` directory, install the dependencies and apply the migrations. The first embedding run downloads model weights.

```powershell
python -m pip install -r requirements.txt -r requirements-embeddings.txt
python -m alembic upgrade head
python -m app.ingest create-workspace "Example Company"
python -m app.ingest folder ../dataset/artifacts --workspace WORKSPACE_ID
```

Use the ID returned by the workspace command. You can pass an ordinary evidence folder or a Slack export folder in place of `../dataset/artifacts`. Use `--exclude relative/path` for each folder or file to skip. The CLI reports artifact and span counts, unchanged artifacts, and warnings. Use `--no-embeddings` when checking parsing offline. Run the same import without that option to add embeddings.

An Extended JSON MongoDB seed directory can be imported as raw evidence with `folder ../dataset/seeds/mongo --mongo-seeds --workspace WORKSPACE_ID`. To load an individual seed file into a MongoDB collection for the later connector demo, use `mongoimport --uri mongodb://localhost:27018/echo?directConnection=true --collection COLLECTION --file PATH_TO_JSON --jsonArray`.

See [the dataset and workspace contract](docs/DATASET_CONTRACT.md) for import behavior and the remaining review checkpoints.

## Extract and review records

Create an xAI API key in the [xAI console](https://console.x.ai/) and set `XAI_API_KEY` in the repository's `.env`. Echo defaults to `grok-4.3` for extraction, record matching, Ask, premise checks, and analogies. You can override the models with `XAI_EXTRACTION_MODEL`, `XAI_JUDGE_MODEL`, and `XAI_ANALOGY_MODEL`. Echo sends source text to the xAI API during model calls.

If you already ran Echo with Docker, rebuild the backend after changing providers:

```powershell
docker compose up -d --build backend
```

From `backend`, run these commands after importing the workspace:

```powershell
python -m alembic upgrade head
python -m app.ingest extract --workspace WORKSPACE_ID
```

Run extraction again after each new import. The CLI reports the number of extracted and unchanged artifacts. An unchanged artifact with the same extraction model and schema has no new model calls. Use `--no-embeddings` on the extraction command to use title similarity for merge candidates on a machine without FastEmbed.

Add a review token to `.env`, using a random secret as the JSON key and the imported workspace ID as the scope:

```dotenv
ECHO_REVIEW_TOKENS='{"REPLACE_WITH_RANDOM_SECRET":{"workspace_id":"WORKSPACE_ID","groups":[],"admin":true}}'
```

Restart the API after editing tokens. Open [Evidence review](http://localhost:3000/records) and enter the token. Select a record version to see its original quotes. On the Glossary tab, an admin token can edit and approve terms. Group-restricted records require a token with an allowed group. Use separate tokens for separate workspaces.

## Ask questions

Once your workspace has imported evidence, open [Ask Echo](http://localhost:3000/ask) and enter the same review token. Ask a question, then ask a follow-up in the same conversation. Hover over a citation to read the quote or select it to see the quote highlighted in the source span. The **As of** field limits evidence to the end of the selected UTC day. Undated spans are unavailable for historical questions.

Ask combines text matches, local vector matches when the workspace has embeddings, and one hop of related graph evidence. You can use Ask without graph extraction, and imports made with `--no-embeddings` can still match by text. Grok drafts individual claims, then a separate model call checks those claims against their exact quotes. Echo omits unsupported claims and abstains when none can be verified.

## Test the Premise Monitor

Rebuild Echo with `docker compose up -d --build backend frontend`. Run the following from the repository root. Replace `WORKSPACE_ID` with the ID returned by the first command.

```powershell
docker compose exec -T backend python -m app.ingest create-workspace "Premise Monitor Demo"
docker compose cp demo/premise backend:/tmp/premise-demo
docker compose exec -T backend python -m app.ingest folder /tmp/premise-demo/baseline --workspace WORKSPACE_ID --no-embeddings
docker compose exec -T backend python -m app.ingest extract --workspace WORKSPACE_ID --no-embeddings
docker compose exec -T backend python -m app.ingest folder /tmp/premise-demo/update --workspace WORKSPACE_ID --no-embeddings --monitor
```

Open [Premise Monitor](http://localhost:3000/monitor) with a review token for the demo workspace. The price notice challenges the rollout budget assumptions. Expand **Sources** to compare the original decision, its premises, and the new price notice. Admin tokens can acknowledge, dismiss, or reopen an alert.

To scan already imported evidence, run `docker compose exec -T backend python -m app.ingest monitor --workspace WORKSPACE_ID --artifact nimbus-price-increase`. Leave out `--artifact` to scan across the workspace. `--max-batches` limits the number of evidence batches sent to Grok on a run. Existing checks are reused when their source evidence is unchanged.

## Test similar incidents

Open [Similar incidents](http://localhost:3000/analogies) with a workspace review token. Describe a new problem. A verified match displays its past fix, why it might apply, and the source quotes. The test pair in `demo/analogy` describes the same queue failure in billing and shipping.

```powershell
docker compose up -d --build backend frontend
docker compose exec -T backend python -m app.ingest create-workspace "Analogy Demo"
docker compose cp demo/analogy backend:/tmp/analogy-demo
docker compose exec -T backend python -m app.ingest folder /tmp/analogy-demo/history --workspace WORKSPACE_ID --no-embeddings
docker compose exec -T backend python -m app.ingest extract --workspace WORKSPACE_ID --no-embeddings
```

Use the returned workspace ID and add a review token for it as described above. Paste the contents of `demo/analogy/new-report.txt` into the form. Try a different problem, such as an emailed PDF opening blank, to exercise abstention. FastEmbed downloads the local embedding and reranking models on first use.

Analogy explanations use `grok-4.3` by default. Set `XAI_ANALOGY_MODEL` to choose a different model for this workflow. Echo independently checks the explanation against its cited spans before showing it.

## Enable optional GitHub delivery

Use a repository you control and a GitHub fine-grained personal access token with issue write permission for that repository. In `.env`, set `GITHUB_TOKEN`, choose a random `GITHUB_WEBHOOK_SECRET`, and set `GITHUB_ANALOGY_REPOS` to the repository policy. The numeric repository ID pins delivery to that repository. Map the imported artifact's native ID to the URL of the actual public historical issue that contains the fix.

```dotenv
GITHUB_ANALOGY_REPOS='{"your-org/your-demo-repo":{"workspace_id":"WORKSPACE_ID","repository_id":12345,"delivery_enabled":true,"source_links":{"billing-event-duplicate":"https://github.com/your-org/your-demo-repo/issues/1"}}}'
```

Point the GitHub webhook at a reachable HTTPS deployment of `/webhooks/github`, configure the same secret, and subscribe to issue events. Start the worker in a terminal after recreating the backend:

```powershell
docker compose up -d --no-build --force-recreate backend
docker compose exec -T backend python -m app.jobs.github_analogy
```

The receiver queues signed issue openings. The worker sends one comment when a verified match clears the gate and its sources are public with approved links. To collect thumbs-up and thumbs-down reactions, run `docker compose exec -T backend python -m app.jobs.github_analogy --feedback`. Leave delivery disabled for workspaces that only need the local UI.


## Evaluate Echo against a vector-only RAG baseline

Use a benchmark workspace with embedded evidence, extracted records, and a completed monitor scan. Prepare a representative snapshot for each split. Import only the evidence under `artifacts/`. The benchmark root contains `answer_key/scenarios.json`, `answer_key/revealed_in.json`, and optional target titles under `world/`.

From `backend`, apply the migration and generate test question drafts. The explicit `--allow-model-calls xai` option permits sending benchmark questions and relevant evidence excerpts to xAI for that invocation.

```powershell
python -m alembic upgrade head
python -m app.eval questions --dataset ../dataset --workspace TEST_WORKSPACE_ID --split test --questions eval/questions.json --allow-model-calls xai
```

Review `backend/eval/questions.json` and set `"reviewed": true` on the drafts to include. To add an unanswerable control, add a question with `"split": "test"`, `"abstain": true`, and `"reviewed": true`. Generate a separate file if you also want development questions.

```powershell
python -m app.eval run --dataset ../dataset --workspace DEV_WORKSPACE_ID --split dev --allow-model-calls xai
python -m app.eval run --dataset ../dataset --workspace TEST_WORKSPACE_ID --split test --questions eval/questions.json --allow-model-calls xai
```

Choose the workspace's `analogy_threshold` using the development split and freeze it for the test run. Open [Scoreboard](http://localhost:3000/scoreboard), enter the workspace admin token, and select the split for raw counts and percentages.

The Enterprise RAG import samples have no benchmark key. Use `--dataset ../demo/evaluation --questions ../demo/evaluation/reviewed-questions.json` for the small synthetic fixture after importing its `artifacts/` directory. See the [evaluation contract](docs/DATASET_CONTRACT.md#phase-6) for label formats and coverage.

## Connect MongoDB and inspect the deletion cascade

Start the local single-node replica set. The published port defaults to 27018. The backend container connects to `mongo:27017`.

```powershell
docker compose up -d --wait mongo postgres
docker compose exec -T mongo mongosh --quiet --eval 'db.getSiblingDB("echo_demo").incidents.insertOne({summary:"Duplicate delivery", resolution:{notes:"Save the message ID with the update."}})'
```

Set `ECHO_MONGO_URIS` in `.env`, keyed by the workspace ID. Use MongoDB credentials restricted to the approved databases in that workspace. For the local Docker fixture use:

```dotenv
ECHO_MONGO_URIS='{"WORKSPACE_ID":"mongodb://mongo:27017/?replicaSet=rs0"}'
```

Recreate the backend so it reads the setting. Open [Sources](http://localhost:3000/sources) with a workspace admin token. Sample `echo_demo.incidents`, edit the YAML, set `acl: {visibility: internal}` for this synthetic collection, and approve. Fields mapped to the body become the cited source text. The optional Grok proposal sends field names and types to xAI.

```powershell
docker compose up -d --build backend frontend
docker compose exec backend python -m app.jobs.mongo_sync --workspace WORKSPACE_ID --source SOURCE_ID --follow
```

Copy the source ID shown on the Sources page. The worker backfills once, then follows the collection. Add `--no-embeddings` for a keyword-only demo. In another terminal, insert or update a synthetic record and reload Sources. Deleting a document in MongoDB removes it from Echo and shows the counts under **Last MongoDB deletion**. **Preview deletion** shows the impact of deleting from Echo directly. A local deletion suppresses future reimports for the same source record.

To rebuild graph records and reevaluate premises after a deletion or correction, run `docker compose exec -T backend python -m app.ingest repair --workspace WORKSPACE_ID`. This uses the configured model provider. If a change-stream checkpoint is older than MongoDB's oplog history, start the worker with `--reconcile --follow` after checking the approved mapping.
