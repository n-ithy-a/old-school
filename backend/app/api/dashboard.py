"""One-call homepage summary: counts, top At Risk decisions, latest analogies and the latest benchmark score."""

from collections import defaultdict
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.decisions import build as build_decisions
from app.api.extraction import Viewer, viewer
from app.api.monitor import _read as read_monitor
from app.db.analogy import AnalogySuggestion
from app.db.evaluation import EvalRun
from app.db.evidence import Artifact
from app.db.session import get_db

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


def overall(rows: list[dict]) -> dict[str, float | None]:
    totals = defaultdict(lambda: [0, 0])
    for row in rows or []:
        totals[row["metric"]][0] += row["numerator"]
        totals[row["metric"]][1] += row["denominator"]
    return {metric: round(100 * num / den, 1) if den else None for metric, (num, den) in sorted(totals.items())}


def eval_summary(session: Session, workspace_id: str) -> list[dict]:
    result = []
    for split in ("test", "dev"):
        row = session.scalars(select(EvalRun).where(EvalRun.workspace_id == workspace_id, EvalRun.split == split)
                              .order_by(EvalRun.created_at.desc())).first()
        if row is None:
            continue
        echo, baseline = overall(row.report.get("echo")), overall(row.report.get("baseline"))
        result.append({"split": split, "created_at": row.created_at, "scored": row.report.get("scored"),
                       "metrics": [{"metric": key, "echo": echo.get(key), "baseline": baseline.get(key)}
                                   for key in sorted(set(echo) | set(baseline))]})
    return result


@router.get("")
def dashboard(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)],
              response: Response):
    response.headers["Cache-Control"] = "no-store"
    artifacts = [row for row in session.scalars(select(Artifact).where(Artifact.workspace_id == who.workspace_id))
                 if who.permits(row.metadata_json.get("acl") or {})]
    decisions = build_decisions(who, session, None)["decisions"]
    monitor = read_monitor(who, session)
    alerts = [row for row in monitor["alerts"] if row["review"] != "dismissed"]
    from app.api.extraction import records

    graph = records(who, session)
    analogies = session.scalars(select(AnalogySuggestion).where(AnalogySuggestion.workspace_id == who.workspace_id)
                                .order_by(AnalogySuggestion.created_at.desc()).limit(3)).all()
    at_risk = [row for row in decisions if row["at_risk"]]
    return {
        "counts": {
            "artifacts": len(artifacts),
            "records": len(graph["records"]),
            "decisions": len(decisions),
            "decisions_at_risk": len(at_risk),
            "open_alerts": sum(row["review"] == "open" for row in alerts),
            "overdue_commitments": sum(row["kind"] == "overdue_commitment" for row in alerts),
        },
        "at_risk": [{"id": row["id"], "title": row["title"], "risk_since": row["risk_since"],
                     "decided_by": row["decided_by"],
                     "broken": [a["title"] for a in row["assumptions"] if a["status"] != "holding"]}
                    for row in at_risk[:3]],
        "insights": [{"id": row["id"], "kind": row["kind"], "review": row["review"],
                      "title": row["path"][0]["title"] if row["path"] else "", "due": row["due"],
                      "target_id": row["target_node_id"], "citation": row["citations"][0] if row["citations"] else None}
                     for row in alerts if row["review"] == "open"][:4],
        "analogies": [{"id": row.id, "score": row.score, **row.result_json} for row in analogies],
        "eval": eval_summary(session, who.workspace_id) if who.admin else [],
    }
