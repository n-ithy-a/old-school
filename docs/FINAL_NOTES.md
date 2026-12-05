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
- **"At Risk" rule on /decisions.** A decision is At Risk as of date D when one of its justifying assumptions has adverse evidence dated on or before D: WEAKENS makes it *challenged*, CONTRADICTS makes it *broken*. This applies to load-bearing assumptions, or to any broken assumption. The latest dated verdict wins, so later SUPPORTS evidence restores *holding*. It uses the same confidence threshold as the premise monitor. Undated decisions are always shown. Cascade alerts through dependent assumptions also mark a decision At Risk (current view only).
- **Ask decline.** Claims whose only content is "the evidence does not say…" are dropped after verification. An answer with no remaining claims declines with a clear message.
- **Jargon bridge.** An analogy suggestion lists glossary entries that share a normalized concept but have different terms: one term appears in the new report, the other in the past fix's title or quotes.
- **Review token.** `ECHO_REVIEW_TOKENS` in `.env` was repointed to the new Northwind workspace ID. The UI remembers the token in the browser's localStorage.

## Data state (Northwind, `echo_final`)

See the end of this file for the final counts, and for the eval runs and any skipped scenarios.
