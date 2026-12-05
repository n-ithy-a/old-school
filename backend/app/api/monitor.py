from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.extraction import Viewer, records, viewer
from app.db.monitor import MonitorAlert, PremiseCheck
from app.db.session import get_db
from app.retrieval.hybrid import WorkspaceRetrieval

router = APIRouter(prefix="/monitor", tags=["monitor"])


def _read(who: Viewer, session: Session) -> dict:
    graph = records(who, session)
    versions = {version["id"]: version for entity in graph["records"] for version in entity["versions"]}
    decisions = {entity["versions"][0]["id"]: entity["versions"][0] for entity in graph["records"]
                 if entity["versions"][0]["kind"] == "decision"}
    alerts = session.scalars(select(MonitorAlert).where(
        MonitorAlert.workspace_id == who.workspace_id, MonitorAlert.active.is_(True),
    ).order_by(MonitorAlert.created_at.desc(), MonitorAlert.id)).all()
    checks = session.scalars(select(PremiseCheck).where(
        PremiseCheck.workspace_id == who.workspace_id, PremiseCheck.quote.is_not(None),
    ).order_by(PremiseCheck.created_at.desc(), PremiseCheck.id)).all()
    retrieval = WorkspaceRetrieval(session, who.workspace_id, who.groups)
    spans = retrieval.get({key for alert in alerts for key in alert.span_ids} | {row.span_id for row in checks})
    visible_checks = {
        row.id: {"id": row.id, "node_id": row.node_id, "title": versions[row.node_id]["title"],
                 "verdict": row.verdict, "confidence": row.confidence, "created_at": row.created_at,
                 "citation": spans[row.span_id].citation(row.quote),
                 "premise_citations": versions[row.node_id]["citations"]}
        for row in checks if row.node_id in versions and row.span_id in spans and row.quote
        and row.quote in spans[row.span_id].text
    }
    visible_alerts = []
    for row in alerts:
        if not row.node_ids or not row.span_ids or not set(row.node_ids) <= versions.keys() or not set(row.span_ids) <= spans.keys():
            continue
        check = visible_checks.get(row.check_id)
        if row.check_id and not check:
            continue
        path = [{"id": key, "title": versions[key]["title"], "kind": versions[key]["kind"],
                 "version": versions[key]["version"]} for key in row.node_ids]
        citations = [check["citation"]] if check else []
        for key in row.node_ids:
            for cite in versions[key]["citations"]:
                source = spans.get(cite["span_id"])
                if source and cite["quote"] in source.text:
                    citations.append(source.citation(cite["quote"]))
        cited_spans = {item["span_id"] for item in citations}
        citations += [spans[key].citation(spans[key].text[:1000]) for key in row.span_ids if key not in cited_spans]
        unique = list({(item["span_id"], item["quote"]): item for item in citations}.values())
        target = versions[row.target_node_id]
        owner = target["body"].get("decided_by") if target["kind"] == "decision" else None
        visible_alerts.append({
            "id": row.id, "kind": row.kind, "review": row.review, "target_node_id": row.target_node_id,
            "path": path, "citations": unique, "owners": owner or [],
            "due": target["body"].get("due") if row.kind == "overdue_commitment" else None,
            "verdict": check["verdict"] if check else None,
        })
    at_risk = {alert["target_node_id"] for alert in visible_alerts
               if alert["kind"] == "decision_at_risk" and alert["review"] != "dismissed"}
    for alert in visible_alerts:
        if alert["kind"] == "re_debate":
            alert["premise_status"] = "challenged" if alert["target_node_id"] in at_risk else "unconfirmed"
    return {
        "can_review": who.admin,
        "alerts": visible_alerts,
        "checks": list(visible_checks.values()),
        "decisions": [{"id": item["id"], "title": item["title"], "version": item["version"],
                       "owners": item["body"].get("decided_by") or [], "at_risk": item["id"] in at_risk}
                      for item in decisions.values()],
    }


@router.get("")
def review_board(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)], response: Response):
    response.headers["Cache-Control"] = "no-store"
    return _read(who, session)


class ReviewChange(BaseModel):
    review: Literal["open", "acknowledged", "dismissed"]


@router.patch("/alerts/{alert_id}")
def review_alert(alert_id: str, change: ReviewChange, who: Annotated[Viewer, Depends(viewer)],
                 session: Annotated[Session, Depends(get_db)], response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not who.admin:
        raise HTTPException(403, "Workspace alert review requires an admin token")
    visible = _read(who, session)["alerts"]
    if not any(row["id"] == alert_id for row in visible):
        raise HTTPException(404, "Monitor alert not found")
    row = session.get(MonitorAlert, (who.workspace_id, alert_id))
    if row is None or not row.active:
        raise HTTPException(404, "Monitor alert not found")
    row.review = change.review
    session.commit()
    return {"review": change.review}
