# Final project notes

Branch `final` contains the Groq provider, source-grounded Ask, premise monitoring, MongoDB ingestion, incident analogies, review UI, and EC2 deployment setup. Groq is the sole configured live provider in the project env and Compose files; there is no automatic provider or key switching.

## Current run state

- The configured Groq key passed `python -m app.llm.check`. The configured main model `openai/gpt-oss-120b` and fast model `openai/gpt-oss-20b` were both present in Groq's model listing and accepted small structured-output probes.
- `echo_final` has Northwind (162 artifacts) and Brightwater Clinics (9 artifacts). Both workspaces have extraction applied to all artifacts. The extractor skips an artifact already applied under an earlier model; use `python -m app.ingest repair --workspace WORKSPACE_ID --force` for a deliberate model refresh.
- The latest full premise-monitor pass scanned 50 batches: 69 checks added, 31 discarded by validation, and 27 active alerts. A subsequent bounded five-batch repeat added no duplicate checks. The scan can be resumed by invoking the monitor command again.
- `backend/.cache/llm/` holds successful responses for offline replay. The cache is keyed by provider/model and prompt/schema, and declines are not cached.
- The production Compose file exposes ports 3000 and 8000 only. PostgreSQL and MongoDB have no host port; `PUBLIC_HOST` sets the frontend API URL at build time and the API origin.
- The EC2 demo host has no GPU and runs the prepared snapshot without live corpus extraction.

## Evaluation and demo limits

The stored evaluation report predates the Groq-only run. It is historical and should not be presented as a Groq-scored result. SCN-22 is present in `dataset/eval/questions.json`; its exact Ask wording was re-asked live and declined. A shorter paraphrase verified that Daniel planned to document the carrier-partitioning rationale but the cited evidence does not show a completed note. Ask did not surface the rationale itself or raise a dedicated knowledge-at-risk alert. The Pune Ask question returned the planned mid-August launch but did not include the later pause.

The in-app browser was unavailable in this environment. HTTP and API checks can verify that pages and citations respond, but a visual walkthrough, browser console inspection, and clicking citations in the rendered UI remain manual verification steps. Do not describe those as completed until a browser is available.

## Resume commands

From `backend`:

```powershell
python -m app.llm.check
python -m app.ingest extract --workspace 5e14a0ca-c9ee-4094-ad8b-5db9172ce7a2 --artifact ART-01-008 --artifact ART-02-010 --artifact ART-05-005 --artifact ART-06-006 --artifact ART-07-009
python -m app.ingest extract --workspace b80ddfb2-e2c9-4788-bd9f-37273ca78a96 --artifact BW-004 --artifact BW-005 --artifact BW-006
python -m app.ingest monitor --workspace 5e14a0ca-c9ee-4094-ad8b-5db9172ce7a2 --max-batches 50
```

To run the demo pipeline from a fresh PowerShell session, use `powershell -ExecutionPolicy Bypass -File .\demo.ps1`. For EC2 commands and recovery, see [DEPLOY.md](DEPLOY.md). For exact verified page inputs, expected answers, and the remaining visual checks, see [DEMO.md](DEMO.md).
