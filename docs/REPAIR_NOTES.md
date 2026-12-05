# Phase 1 repair notes

The `phase-3` branch referenced a Phase 1 ingest layer that was never committed. This file lists each missing
name, its callers, and the shape those callers expect. The existing callers and tests define the interface; the
rebuilt modules are written to fit them.

## `app.db.models`

| Name | Used by | Expected shape |
| --- | --- | --- |
| `Workspace` | `extract/extractor.py`, `tests/test_ask.py`, `tests/test_extraction.py` | ORM model with `id` and `name`. `Workspace(id="a", name="A")`. Selected `with_for_update(key_share=True)` and loaded with `session.get(Workspace, id)`. Every workspace-scoped table has a foreign key to `workspaces.id`. |
| `LLMUsage.workspace_id` | `llm/client.py` callers pass `workspace_id=` | Nullable column so `tests/test_llm.py`, which calls without a workspace, still records usage. |

## `app.db.evidence`

| Name | Used by | Expected shape |
| --- | --- | --- |
| `WorkspaceRow` | `db/graph.py` | Mixin providing `workspace_id` (FK to `workspaces.id`) and `id` as a composite primary key in that order, plus `created_at`. `id` defaults to a UUID string and `created_at` to the current UTC time because tests construct rows without them. Matches `tenant_columns()` in migration `0003`. |
| `Artifact` | `api/extraction.py`, `extract/extractor.py`, `retrieval/hybrid.py` | `id`, `workspace_id`, `content_hash`, and `metadata_json` (JSON) with `title`, `type`, `author`, `created_at` (ISO string or null) and `acl` (an `Acl` dict). `session.get(Artifact, (workspace_id, artifact_id))`. Retrieval casts `metadata_json["acl"]` to JSONB and reads `acl["groups"]` and `acl["visibility"]`. |
| `Span` | same | `id`, `workspace_id`, `artifact_id`, `file`, `locator`, `text`, `ts` (timezone-aware, nullable), `speaker`, `tsv` (PostgreSQL tsvector used with `@@` and `ts_rank_cd`) and `embedding` (`Vector(384)` on PostgreSQL, JSON elsewhere). The `spans` table is the FK target of `node_sources.span_id`. |

## `app.connectors.base`

| Name | Used by | Expected shape |
| --- | --- | --- |
| `Acl` | `api/extraction.py`, `retrieval/hybrid.py`, tests | Pydantic model: `visibility` in public, internal, restricted; `groups` list. `Acl.model_validate(dict).allows(groups=set, member=bool)`. Its decision must agree with the SQL filter in `WorkspaceRetrieval._sql_filters`: public or internal with no groups is visible to members; any visibility is visible when the viewer shares a group. A missing ACL is restricted. |
| `CanonicalArtifact` | tests | Keyword fields `native_id`, `native_location` (list of paths), `source_system`, `title`, `type`, `created_at` (aware datetime or null), `acl`, `spans`. |
| `CanonicalSpan` | tests | Keyword fields `locator`, `text`, `file`, optional `ts`. |

## `app.ingest`

| Name | Used by | Expected shape |
| --- | --- | --- |
| `ingest.embeddings.Embedder` | extractor, retrieval, answer engine | Protocol with `embed(texts: list[str]) -> list[list[float]]`, 384 dimensions. |
| `ingest.embeddings.FastEmbedder` | `api/ask.py` | Constructed with no arguments inside an `lru_cache` dependency, so construction must not download weights or require FastEmbed to be installed. |
| `ingest.parse.timestamp` | extractor, retrieval | Accepts an ISO string, datetime or `None`; returns an aware datetime or `None`. SQLite returns naive datetimes, so naive values are treated as UTC. |
| `ingest.service.WorkspaceEvidence` | tests | `WorkspaceEvidence(session, workspace_id).write(location=, artifacts=[CanonicalArtifact], embedder=, directory=[])`. Writing an artifact whose `native_id` exists with different content replaces its spans and removes graph nodes, edges, glossary entries and extraction runs derived from it (`test_uncited_output_rolls_back_and_corrections_remove_stale_nodes`). |
| `python -m app.ingest` | README | `create-workspace NAME`, `folder PATH --workspace ID [--exclude REL]... [--mongo-seeds [DIR]] [--no-embeddings]`, `extract --workspace ID [--no-embeddings]`. |

## Migrations

`0003` declares `down_revision = "0002"` and foreign keys to `workspaces`, `artifacts` and `spans`. Migration
`0002` must create those tables and add `workspace_id` to `llm_usage`.

## `app.config.Settings`

| Field | Used by |
| --- | --- |
| `gemini_api_key` | `api/ask.py` (503 when missing) |
| `gemini_extraction_model` | `extract/extractor.py` (cache key and default model) |
| `gemini_judge_model` | extractor record linking, answer rewrite and verification |
| `echo_review_tokens` | `api/extraction.py`: mapping of secret token to `{workspace_id, groups, admin}` |
| `echo_review_origin` | `main.py` CORS origin |

## `app.llm.client.LLMClient`

Callers use `structured(workspace_id=..., task=..., system=..., prompt=..., schema=..., model=..., max_tokens=...)`
and read `client.settings.gemini_*`. A missing key must surface as `RuntimeError` (Ask maps it to 503), and
`google.genai.errors.APIError` must propagate (Ask maps it to 502).

Gemini is the only provider. `tests/test_llm.py` covers structured output, usage logging per workspace, rate-limit
backoff and error handling against a stubbed Gemini SDK, and the offline `FakeLLMClient` used by other tests.

## Dependencies

`google-genai` (imported by `api/ask.py`) and `pgvector` (imported by `db/graph.py`) were missing from
`requirements.txt`. `requirements-embeddings.txt`, referenced by the README, did not exist.

## Decisions made while rebuilding

These were not recoverable from the callers and were inferred from the dataset or the contract.

- **Manifest.** `_manifest.jsonl` in the evidence folder. Each entry becomes one artifact with the entry's
  `artifact_id`, type (`email_thread`, `chat_thread` and `hr_export` become `email`, `chat` and `hr`), source
  system, date, author and ACL. Paths are relative to the manifest folder or its parent. Files holding many records
  (`github_issues.json`, the Jira CSV, Mongo seed files) are matched to entries by `native_id`; a shared Slack day
  file is matched by the thread's start date. Paths into evaluation folders are rejected with a warning.
- **Unlisted files.** When a manifest exists, files it does not list (for example `email/all_mail.mbox` and
  `crm.accounts.json`) are imported as restricted, because they may duplicate restricted evidence. Without a
  manifest, documents and messages are `internal` and structured records without an inline ACL are restricted.
- **Span text.** Newlines are normalized and markdown bold and inline-code markers are removed, so model quotes
  match what readers see. Offsets index this extracted text, not the raw file.
- **Meetings.** A `.vtt` or speaker-labelled `.txt` transcript and its `<stem>_notes.md` form one artifact. Turn
  times are offsets from the `Start:` header or VTT `NOTE` time. Times without a zone are treated as UTC.
- **Embeddings.** FastEmbed `BAAI/bge-small-en-v1.5` (384 dimensions), loaded on first use.
- **Mongo.** `import` reads Mongo records from MongoDB (`infra/seed_mongo.py` loads them into the container on host
  port 27018). `--mongo-files` and `folder ARTIFACTS --mongo-seeds DIR` read the seed files offline and produce
  identical artifacts. Fields inside documents never set ACLs; unlisted documents are restricted.
- **Dataset format.** Specified in `docs/DATASET_CONTRACT.md`. ACL groups come only from the manifest, files the
  manifest does not list are imported as restricted, and `tests/test_datasets.py` imports a second company's
  dataset (`tests/fixtures/lumen_dataset`) with no code changes.

## Known limitations

- Resolved: extraction no longer stops at an inexact quote. The record is dropped and logged to
  `extraction_failures` (artifact, quote, reason) and the rest of the artifact applies. The quote check is unchanged.
  The rollback test was replaced by `test_uncited_records_are_dropped_and_logged_and_corrections_remove_stale_nodes`.
- Resolved: Ask treats a claim that only says the evidence lacks something as unsupported, so it can never be the
  sole basis of an answer (`test_claims_that_only_report_missing_evidence_are_declined`).
- When an artifact is replaced, records that another artifact's extraction linked to as `same` are removed with
  it, and that other artifact is not re-extracted automatically.
