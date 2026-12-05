# Dataset and workspace contract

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

## Phase 4

After initial extraction, run a monitor scan when new evidence arrives, or pass `--monitor` to the folder import command. The monitor compares later evidence with current records using keyword overlap and vector similarity when vectors exist. It stores a check only when its verdict matches the record type and any quoted text occurs exactly in the new source. Gemini Flash-Lite judges the comparisons and Gemini Flash gives a second opinion on less confident adverse checks.

PostgreSQL recursively finds decisions that depend on a load-bearing premise. Echo retains the cited path through the dependency graph and flags it for review. A later supporting check can clear the flag. An alert only appears to viewers who can read every source in its path. Human review is stored separately from the check.

The monitor also flags decisions explicitly reopened in a discussion, documents cited by a superseded record when a different artifact supplies the replacement, and explicit commitments past an absolute due date with no completion found in monitored evidence. These detectors use the evidence Echo has scanned.

## Phase 5

Analogy search normalizes new reports to the same signature fields as past problems. It combines keyword and vector rankings over records with documented fixes. A local cross encoder reranks the shortlisted incidents using their descriptions and evidence. Gemini then explains and verifies the comparison against exact historical quotes.

The gate starts at 0.74 unless the workspace supplies `analogy_threshold`. The score combines reranker output, signature agreement, and model confidence with a documented-fix requirement. It is a ranking score. Echo stays in calibration until five distinct suggestions receive feedback and then applies a bounded threshold adjustment. Evaluation against a separate development split is scheduled for the next phase.

GitHub delivery is opt in per repository and requires an explicit map of public artifacts to approved evidence URLs. A repository and issue pair get one queue record. The worker checks comments from its own GitHub account for the delivery marker before posting. Workspaces can use the local UI with no GitHub credentials.

## Later checkpoints

- **Evaluation.** Keep the harness optional and make it the only code that reads the answer key or world data. Match cited file paths and normalized quote overlap, or file paths and structured record content. Score only scenarios with revealed evidence. Generate one or two questions per eligible test record, save them to `eval/questions.json`, and support a manual review before scoring.
- **Structured connectors.** Sample records for a proposed YAML mapping, show it to an administrator, and persist only an approved mapping for ingestion. Link workspace creation, sync progress, backfill estimates, glossary review, and identity merge or split to the onboarding flow.
