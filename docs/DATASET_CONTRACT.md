# Dataset and workspace contract

This file is the single source of truth for the dataset format Echo imports. Any company's data in this format imports with no code changes; `backend/tests/fixtures/lumen_dataset` is a second, unrelated company that the test suite imports to prove it. Check a dataset with:

```powershell
python -m app.ingest validate-dataset ../dataset
```

## Layout

All paths are relative to the dataset root.

```text
dataset/
  artifacts/
    _manifest.jsonl              one JSON object per artifact (see Manifest)
    chat/slack_export/           Slack export: users.json, channels.json, <channel>/<YYYY-MM-DD>.json
    email/<thread>/*.eml         one folder per thread; all_mail.mbox is optional
    meetings/                    *.vtt or *.txt transcripts, with optional <same stem>_notes.md
    docs/                        *.md, *.txt, *.rst, *.docx, *.pdf
    tickets/                     github_issues.json and/or jira_export.csv
    hr/org_chart_history.csv     one row per person and effective period
  seeds/
    github/issues.json           demo seed for the GitHub connector; not imported as evidence
    mongo/README.json            {"collections": ["<db>.<collection>", ...]}
    mongo/<db>.<collection>.json Extended JSON array, loaded into MongoDB by infra/seed_mongo.py
  answer_key/  world/  _work/    evaluation material: never read
```

Subfolder names under `artifacts/` are conventions, not requirements: the parser is chosen from the file itself (extension, name and content), so a dataset can organise `artifacts/` differently as long as the manifest points at the right files.

## Never read

Folders named `answer_key`, `answer_keys`, `world`, `_work`, `eval`, `evals` or `evaluation` are skipped wherever they appear. A manifest path inside one, an absolute path, a path containing `..`, a symbolic link or a path resolving outside the dataset is rejected. `validate-dataset` checks that these folders exist only to report them; it never opens them.

## Manifest

`artifacts/_manifest.jsonl` has one JSON object per line. Every field is required.

| Field | Meaning |
| --- | --- |
| `artifact_id` | Unique ID. Becomes the artifact's `native_id` in Echo and is how citations and re-imports identify it. |
| `type` | `document`, `ticket`, `chat_thread`, `email_thread`, `meeting`, `db_record` or `hr_export`. |
| `source_system` | Free text naming the origin, for example `slack`. Mongo records use `mongodb:<db>.<collection>`. |
| `native_id` | The record's key inside a multi-record file: an issue key (`GRID-11`), a Jira `Issue key` or a Mongo `_id`. Empty string for single-item files. |
| `files` | Files relative to the dataset root, for example `artifacts/docs/x.md` or `seeds/mongo/db.coll.json`. Several files combine into one artifact (an email thread, or a transcript and its notes). |
| `created_at` | ISO 8601 date or timestamp. When a parsed timestamp falls on the same day, Echo keeps the precise parsed time. |
| `author` | Email address or name; may be empty. |
| `participants` | List of email addresses or names. |
| `acl` | `{"visibility": "public" \| "internal" \| "restricted", "groups": [...]}` |

### Access control

- ACL groups come only from the manifest. Slack channel privacy, file locations and fields inside records never grant or restrict access.
- A file, Slack thread, ticket row or Mongo document that no manifest entry lists is still imported as evidence, but as `restricted` with no groups: nobody can read it until a manifest entry lists it. Import and validation both name these items.
- Without a manifest at all, every file is imported, documents and messages as `internal` and structured records as `restricted`.

### Matching files to entries

- A single-item file (a document, transcript, `.eml`, `.mbox`) becomes part of every entry that lists it.
- A multi-record file (`github_issues.json`, `jira_export.csv`, a Mongo collection file) is split into records; an entry takes the record whose key equals its `native_id`. If `native_id` is empty, the entry takes every record in the file.
- A Slack day file listed by several entries is split by thread; each entry takes the threads that start on its `created_at` date.

## Sources

| Source | Parsed as |
| --- | --- |
| Slack export | Each thread (root message plus replies) is a candidate. `users.json` gives display names; `channels.json` lists channels. |
| `.eml` | One message. Sender, recipients, date and subject come from the headers. |
| `.mbox` | Every message in the mailbox, as one artifact. |
| `.vtt` | WebVTT with `<v Speaker>` voices. A `NOTE <title> - <ISO start>` line sets the title and start time. |
| `.txt` transcript | Optional `Meeting:`, `Start:` and `Attendees:` header lines, then `[HH:MM:SS] Speaker: text` lines. A `.txt` file that does not look like a transcript is a document. |
| `<stem>_notes.md` | Joined to the transcript with the same stem. |
| Documents | Markdown front matter is removed and emphasis markers are stripped so quotes match the visible text. `.docx` and `.pdf` are text-extracted. |
| `github_issues.json` | A list of issues. The key is `key`, then a key-like label, then `#<number>`. Comments become spans. |
| `jira_export.csv` | Detected by an `Issue key` column. Comments may be one column with `---` separators or several `Comment` columns. |
| HR CSV | Detected by name (`hr`) or by people columns. Each row is a record, and the latest row per person fills the people directory. |
| Other `.json` | Each object is a record. |
| Mongo | Each document is a record with `native_id` `<db>.<collection>#<_id>` before the manifest applies. Extended JSON (`$date`, `$oid`) is normalised. |

## MongoDB

`infra/seed_mongo.py` loads every collection that `seeds/mongo/README.json` lists into the MongoDB container (host port `27018`, so it cannot collide with a local MongoDB on `27017`). It drops and re-creates each listed collection and prints the server it connected to.

```powershell
python infra/seed_mongo.py dataset/seeds/mongo
```

`import` reads Mongo records from MongoDB (`MONGO_URL` or `--mongo-uri`), only from the collections `README.json` lists, because one server may hold several datasets. `--mongo-files` reads the same seed files directly and produces identical artifacts, for offline use. `--no-mongo` skips them.

## Re-import and workspace commands

- **Import** writes only new or changed artifacts, identified by `artifact_id` and a content hash. Running it again is safe. `--dry-run` reports the changes without writing anything.
- **Changed artifact.** Its spans are replaced, and every record, glossary entry, extraction failure and extraction run derived from it is removed, so the next `extract` rebuilds it.
- **`list-workspaces`** shows the artifact, span, people and record counts for each workspace.
- **`reset-workspace`** removes extracted records, glossary terms, extraction runs and failures and keeps the evidence.
- **`delete-workspace`** removes the workspace and everything it owns. It asks you to type the workspace name, and it refuses without a terminal unless you pass `--yes`.

## Extraction failures

A record whose quote is not found verbatim in its cited span is dropped. So is a record whose quote cites a span outside its batch, and a glossary term missing from its own quote. The rest of the artifact is still applied. Each drop is stored in `extraction_failures` with the artifact, quote and reason. `extract --retry-failed` re-runs only the artifacts that have failures.

# Workspace behaviour by phase

## Phase 1

The import command takes an explicit evidence folder. For the synthetic dataset, use the `artifacts` directory. The connector rejects evaluation directories and linked file paths, including paths supplied by the manifest. Missing evidence files produce warnings and the import continues. Echo can import a standalone folder with no manifest, evaluation directory, or answer key.

The manifest maps `email_thread`, `chat_thread`, and `hr_export` to `email`, `chat`, and `hr`. The remaining supported types keep their canonical names. Shared Slack day files are matched by thread timestamp. If a shared file cannot be mapped to the expected thread or record, the importer emits a warning and skips that file for that artifact. Unknown text files and structured records are kept as readable evidence. Records without a declared ACL are restricted by default.

Artifacts store source system, native ID, source file paths, and ACL metadata. Each span has a file, a locator, and offsets relative to its extracted text. Workspace IDs scope all evidence, identity, and usage records. The CLI operates with database administrator access. A user facing onboarding flow will need to validate membership before selecting a workspace.

## Phase 2

The extractor processes imported artifacts in source date order and splits unusually large inputs into batches. A workspace can review decisions, assumptions, problems, commitments, conflicts, and events with quotes verified against the supplied spans. New records are compared with similar records in the same workspace and ACL. A judged update creates a new version. Replacing an artifact invalidates graph records and glossary entries derived from it, so a later extraction can rebuild from corrected evidence.

Glossary proposals are extracted with examples. Administrators review and edit terms through the Evidence review page. Approved terms can inform future extraction and problem signature normalization for evidence with the same ACL. Query expansion and measured effects on cross-team matches arrive with retrieval and analogy.

The review UI uses workspace scoped demo tokens in the API environment. These tokens give the specified workspace membership and groups. Store tokens as secrets and use a separate token for each persona. Source spans remain the authority for record visibility.

## Phase 3

Ask uses workspace token permissions when retrieving evidence and opening source spans. PostgreSQL uses indexed full text search to shortlist passages, BM25 to rank that shortlist, and pgvector cosine distance for semantic matches. Rank fusion combines those results with one hop of graph evidence. Current queries can expand approved glossary terms when their cited examples are readable. Historical queries use source dates and choose the latest visible record version whose citations predate the cutoff.

The API accepts an optional timezone aware `as_of` timestamp. An artifact date and any span date must both fall within the cutoff when present. Undated evidence is excluded from historical answers. Earlier model answers are excluded from follow-up query rewriting. Draft claims need exact quotes from the retrieved text and a separate positive entailment verdict. The API confidence is the fraction of draft claims verified.

## Later checkpoints

- **Analogy and feedback.** Store judge cutoffs and delivery thresholds per workspace. Show calibration status until there is enough feedback. Add the GitHub demo seed script alongside the webhook.
- **Evaluation.** Keep the harness optional and make it the only code that reads the answer key or world data. Match cited file paths and normalized quote overlap, or file paths and structured record content. Score only scenarios with revealed evidence. Generate one or two questions per eligible test record, save them to `eval/questions.json`, and support a manual review before scoring.
- **Structured connectors.** Sample records for a proposed YAML mapping, show it to an administrator, and persist only an approved mapping for ingestion. Link workspace creation, sync progress, backfill estimates, glossary review, and identity merge or split to the onboarding flow.
