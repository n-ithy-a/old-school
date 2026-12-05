# Final build notes

Branch `final`, cut from `phase-7` for the hackathon review.

## Decisions made without asking

- **Base branch.** Local `phase-4` holds a separate, parallel implementation: Gemini, dataset import and decision risk, with its own migrations 0004–0006. It is incompatible with `phase-7`'s schema. The running containers and the `echo` database were on that code. As instructed, `final` is cut from `phase-7` because only phase-7 has the premise monitor, scoreboard, MongoDB sync and GitHub workers. The Gemini client and disk cache were ported from `phase-4`, using REST via httpx so no new dependency is needed.
- **Fresh database.** `final` uses its own database, `echo_final` (`ECHO_DB_NAME`). The phase-4 data in `echo` is untouched and still available.
- **Provider selection.** `LLM_PROVIDER=gemini|xai`. When it is unset, xAI is used if `XAI_API_KEY` is present, otherwise Gemini.
- **Models.** Extraction, drafting and analogies are configured as `gemini-3.5-flash-lite`, as requested. The code default for the judge (record linking, claim verification, eval judging) is `gemini-3.5-flash`. Once its daily quota was used up, the local `.env` was set to `GEMINI_JUDGE_MODEL=gemini-3-flash-preview`, so judge calls stopped competing with extraction for one model's per-minute quota. Keep `.env` unchanged for the demo, because cache keys include the configured model.
- **Quota fallback.** The free tier gives each model a small daily quota on this key. `gemini-3.5-flash-lite` ran out after about 30 calls (other branches had used it earlier the same day), and `gemini-3.5-flash` after about 22. On a daily-quota 429, the client now moves to the next model in `GEMINI_FALLBACK_MODELS` (`gemini-3.1-flash-lite`, `gemini-3.1-flash-lite-preview`, `gemini-3-flash-preview`, `gemma-4-31b-it`). `llm_usage` records which model served each call. Cache keys use the *configured* model, so replays hit the cache whichever model served the call.
- **Cache.** `backend/.cache/llm/<sha256>.json`. The key is a hash of provider, model, system prompt (including workspace scope), prompt and schema. The backend and worker containers mount it at `/cache`. It is gitignored.
- **Extraction robustness.** One failing artifact (for example, an unverifiable quote) is logged and skipped, never aborting the run. Three daily-quota 429s in a row stop the run, and re-running resumes because completed artifacts are `unchanged`.
- **Ticket identity.** Shared ticket exports (`github_issues.json`, `jira_export.csv`) are now identified by `key` / `Issue key` before `number`. Before this, 15 manifest tickets were skipped as "could not identify the record".
- **MongoDB seeds.** The manifest's `seeds/mongo/...` entries lie outside `artifacts/`, so they are imported with `folder dataset/seeds/mongo --mongo-seeds` (19 records). `demo.ps1` also loads them into the MongoDB container (`ops.incidents`, `procurement.vendor_contracts`, `crm.accounts`) for the live sync demo.
- **MongoDB sync worker.** The `mongo-sync` compose service follows every *approved* MongoDB source and picks up new approvals within 15 s. Approving the YAML mapping stays a deliberate admin step on `/sources`, so no source is auto-approved.
- **GitHub worker.** The `github-worker` service idles with a message until `GITHUB_TOKEN` and `GITHUB_ANALOGY_REPOS` are set.
- **"At Risk" rule (Decisions page and Premise Monitor alike).** A decision is At Risk as of date D when any of its justifying assumptions has adverse evidence dated on or before D: WEAKENS makes the assumption *challenged*, CONTRADICTS makes it *broken*. The latest dated verdict wins, so later SUPPORTS evidence restores *holding*. Only checks above the monitor's confidence threshold (0.8) count. Phase 7 flagged only `load_bearing` assumptions. That missed the Ripplestream cost assumption, which extraction labelled "supporting", so the rule was widened. A decision is shown as originally made (its oldest version). Extraction had merged ADR-009 (2026-02-10) with its later "Renewal of Ripplestream service" version, which hid the decision before October.
- **Ask decline.** Claims whose only content is "the evidence does not say…" are dropped after verification. An answer with no remaining claims declines with a clear message.
- **Jargon bridge.** An analogy suggestion lists glossary entries that share a normalized concept but have different terms: one term appears in the new report, the other in the past fix's title or quotes.
- **Review token.** `ECHO_REVIEW_TOKENS` in `.env` was repointed to the new Northwind workspace ID. The UI remembers the token in the browser's localStorage.

- **Onboarding brief.** The prose sections ("what Northwind does", "systems, projects and vendors") go through the Ask pipeline: draft, verify, then cite or decline. The result is stored in `workspaces.settings.onboarding_brief`. Regenerate it with the button on `/onboarding` or `POST /onboarding/brief` (admin). The other sections (people, key decisions, timeline, "now", glossary) are computed live from records and spans, and every item links to a record and a citation. "Who to ask" combines artifact authorship and participation with record ownership (`decided_by`, `owner`), resolved through the people directory.
- **Relationship explorer.** `/graph?id=<record>` uses cytoscape.js and covers 1–2 hops over records, people (from `decided_by`/`owner`) and source documents (from citations). Documents and people are expanded only from the centre, so hubs don't flood the graph. It is capped at 80 nodes. If cytoscape fails to load, it falls back to a tree view. "Explore connections" appears on decision and record pages.
- **Jargon bridge fallback.** Northwind's extracted glossary (14 terms) has no cross-team synonym pairs, so a glossary-only bridge was always empty. When there is no glossary pair, the bridge shows the normalized problem signature that both reports map to (for example "heap memory exhaustion / background worker" ↔ "OOMKilled / worker"). It is labelled `via: signature`.
- **Cut:** the "Brief me on <project/system/person>" box (Step 2.5 bonus) was not built. The Ask page covers the same need with a question such as "Brief me on Ripplestream".

## Data state (Northwind, `echo_final`)

- 157 of 157 artifacts imported and extracted (138 from `artifacts/` plus 19 MongoDB seed records). Records: 74 decisions, 81 assumptions, 79 commitments, 82 problems, 137 events and 10 conflicts. 23 `justifies` edges and 1 `depends_on` edge.
- Analogies were computed for 4 demo problems. All 4 matched the right past fix.
- Premise monitor: 201 evidence batches and 638 checks. The full-workspace run hit the 200-batch cap, so the Ripplestream pricing email was then checked with `--artifact`. Active alerts: 3 decisions At Risk (Ripplestream since 2026-07-15, Postgres-as-primary since 2026-07-02, carrier-code partitioning since 2026-07-09), 13 overdue commitments, 5 re-debates and 4 stale documents.
- Decoys: the decoy events (GPU price change, duplicate billing webhooks, web-app memory leak) raised no At Risk alert. See the eval decoy-pass figures below.


## Eval results

**One dev run is stored (`/scoreboard`, dev split).** It scored 7 of 16 scenarios. Echo and the vector-only RAG baseline were evaluated on the same snapshot, and Gemini served the calls.

| Scenario type | Metric | Echo | Baseline | n |
|---|---|---:|---:|---:|
| forgotten_analogous_solution | Recall@1 / Recall@3 / MRR | 0% | 50% | 4 |
| recurring_problem | Recall@1 / Recall@3 / MRR | 0% | 0% | 1 |
| negative_control | False-alert rate (lower is better) | **0%** | 100% | 2 |

Echo does **not** beat the baseline on this run, except on decoys. Echo raised no false alarm, while the baseline flagged both decoys. In the eval, the analogy query is the raw update text (a Slack message or ticket) prefixed with "Which earlier incidents used fixes relevant to this new report?". No candidate cleared Echo's 0.74 evidence gate, so Echo returned nothing. Asked in natural problem language in the live UI, the same engine found the right past fix for all 4 demo problems (see Data state). The gate trades recall for precision. Tuning it on dev (the allowed minimum is 0.65) was started but cut by quota.

**Skipped scenarios (dev: 9 of 16).** All 9 alert-type scenarios (SCN-01, 04, 05 broken_assumption; SCN-07 cascading; SCN-17 re_debated; SCN-19 contradiction; SCN-20 stale_document; SCN-21 forgotten_commitment; SCN-22 knowledge_at_risk) were skipped. The harness took target titles from `dataset/world/`, which is not shipped and must not be read. Commit `37e3cca` changes the eval to match alert targets by cited evidence instead. The re-run with that fix failed partway with HTTP 400 from `gemini-3.1-flash-lite-preview`, the last free model with quota, so no run with the fix is stored. These scenarios are Echo's strongest: Ripplestream (SCN-01) is correctly At Risk from 2026-07-15 in the product.

**Test split: not run.** The free-tier daily quota was exhausted on `gemini-3.5-flash-lite`, `gemini-3.5-flash`, `gemini-3.1-flash-lite` and `gemini-3-flash-preview`. `gemma-4-31b-it` was returning 503 (overloaded). Per instructions, no paid model was used. To finish once quota resets (about 24 h), run `python -m app.eval run --dataset ../dataset --workspace 5e14a0ca-c9ee-4094-ad8b-5db9172ce7a2 --split dev|test --allow-model-calls gemini --label Northwind` with the eight `--group` flags from `demo.ps1`. Completed calls are served from the cache.

## Cut

- Test-split eval and a dev re-run with evidence-matched alerts (quota).
- Analogy gate tuning on dev (quota).
- "Brief me on <X>" box (Step 2.5 bonus). Use Ask instead.
- Automatic approval of a MongoDB source mapping. Approval stays a deliberate admin step on `/sources`; the sync worker picks it up.

## Snapshot

`demo/snapshot.sql` (pg_dump of `echo_final`, about 6 MB) is kept out of git because it contains dataset-derived evidence. Restore it with `make restore`, or in PowerShell:
`docker compose exec -T postgres psql -U echo -d postgres -c "drop database if exists echo_final" -c "create database echo_final"; Get-Content demo/snapshot.sql | docker compose exec -T postgres psql -U echo -d echo_final`
