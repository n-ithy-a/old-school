"""Run paired evaluations and store aggregate counts, keeping labels local."""
from app.api.extraction import Viewer
from app.api.monitor import _read as read_monitor
from app.db.evaluation import EvalRun
from app.db.evidence import Span
from app.engines.analogy import AnalogyEngine, gate
from app.engines.answer import VERIFY, Verification, answer
from app.eval import baseline_rag
from app.eval.dataset import ANALOGIES, matches
from app.eval.scoring import Scores
from app.retrieval.hybrid import WorkspaceRetrieval


def _faithful(client, workspace, claims):
    checks = [{"claim_id": index, "claim": row["text"], "quotes": [cite["quote"] for cite in row["citations"]]}
              for index, row in enumerate(claims)
              if row["citations"] and all(cite["quote"] for cite in row["citations"])]
    if not checks:
        return 0
    judged = baseline_rag.complete(client, workspace, "eval_faithfulness", VERIFY,
                                  {"claims": checks}, Verification, judge=True)
    valid_ids = {check["claim_id"] for check in checks}
    verdicts = {}
    for verdict in judged.verdicts:
        if verdict.claim_id in valid_ids:
            verdicts[verdict.claim_id] = verdict.supported if verdict.claim_id not in verdicts else False
    return sum(verdicts.values())


def _monitor(session, viewer):
    state = read_monitor(viewer, session)
    active = [row for row in state["alerts"] if row["review"] != "dismissed"]
    predictions = [{"title": next(item["title"] for item in row["path"] if item["id"] == row["target_node_id"]),
                    "kind": row["kind"], "citations": row["citations"]} for row in active]
    predictions.extend({"title": row["title"], "kind": "contradiction", "citations": [row["citation"]]}
                       for row in state["checks"] if row["verdict"] == "CONTRADICTS")
    return predictions


def _source_for_update(retrieval, case):
    files = {file for ref in case.anchor for file in ref.files}
    variants = (*files, *("artifacts/" + file for file in files))
    statement = retrieval._statement().where(Span.file.in_(variants)).order_by(Span.file, Span.char_start, Span.id)
    return [item for span, artifact in retrieval.session.execute(statement)
            if (item := retrieval._evidence(span, artifact)) is not None
            and matches(item.citation(item.text), case.anchor)]


def run(session, workspace, groups, dataset, split, label, questions, client, embedder, reranker,
        *, provider_label):
    """Evaluate one materialized workspace snapshot. Callers commit one complete run."""
    cases, skipped = dataset.cases(split)
    questions = dataset.questions(split, questions) if questions else []
    if not cases and not questions:
        raise ValueError(f"No revealed scenarios or reviewed questions for {split}")
    viewer = Viewer(workspace_id=workspace, groups=set(groups))
    corpus = WorkspaceRetrieval(session, workspace, viewer.groups)
    embedded = corpus._statement().where(Span.embedding.is_not(None))
    if not any(corpus._evidence(span, artifact) is not None for span, artifact in session.execute(embedded)):
        raise ValueError("A fair RAG comparison requires embedded evidence visible to this evaluation persona")
    echo, baseline = Scores(), Scores()
    threshold, _ = gate(session, workspace)
    monitor = _monitor(session, viewer) if any(case.kind not in ANALOGIES and not case.analogy_control for case in cases) else []
    scored = 0
    analogy = AnalogyEngine(session, workspace, viewer.groups, client, embedder, reranker)
    for case in [*cases, *questions]:
        request = case.request
        retrieval = WorkspaceRetrieval(session, workspace, viewer.groups, request.as_of)
        exclude = ()
        if case.kind != "qa":
            sources = _source_for_update(corpus, case)
            if not sources:
                skipped += 1
                continue
            report = case.report or sources[0].text
            request = request.model_copy(update={"question": f"{request.question} Update: {report}"[:2000]})
        scored += 1
        if case.kind == "qa":
            task = "question"
            actual = answer(request, retrieval, client, embedder)["claims"]
        elif case.kind in ANALOGIES or case.analogy_control:
            task = "analogy"
            # Production search writes audited suggestions. An evaluation must not publish those.
            exclude = tuple(sorted({item.artifact_id for item in sources}))
            savepoint = session.begin_nested()
            try:
                result = analogy.search(request.question, set(exclude))
                actual = [{**row, "kind": "analogy"} for row in result["suggestions"]]
            finally:
                savepoint.rollback()
        else:
            task, actual = "alert", monitor
        comparison = baseline_rag.predict(retrieval, embedder, client, request, task, exclude=exclude)
        if case.kind == "qa":
            echo.record(case, actual, _faithful(client, workspace, actual))
            baseline.record(case, comparison, _faithful(client, workspace, comparison))
        else:
            echo.record(case, actual)
            baseline.record(case, comparison, targeted=True)

    if not scored:
        raise ValueError(f"No visible revealed scenarios or reviewed questions for {split}")
    report = {
        "dataset": label, "provider": provider_label, "scored": scored, "skipped_scenarios": skipped,
        "reviewed_questions": len(questions), "analogy_threshold": threshold,
        "models": {"answer": client.settings.gemini_extraction_model, "judge": client.settings.gemini_judge_model,
                   "analogy": client.settings.gemini_analogy_model},
        "echo": echo.report(), "baseline": baseline.report(),
    }
    row = EvalRun(workspace_id=workspace, split=split, report=report)
    session.add(row)
    session.flush()
    return row
