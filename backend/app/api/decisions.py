"""Decision detail: the assumptions a decision rests on, their status as of a date, and the evidence behind it."""

from collections import defaultdict
from datetime import date, datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.extraction import Viewer, records, viewer
from app.db.models import Workspace
from app.db.monitor import MonitorAlert, PremiseCheck
from app.db.session import get_db
from app.engines.premise_monitor import ADVERSE, PREMISE_VERDICTS
from app.retrieval.hybrid import WorkspaceRetrieval

router = APIRouter(prefix="/decisions", tags=["decisions"])

STATUS = {"SUPPORTS": "holding", "WEAKENS": "challenged", "CONTRADICTS": "broken"}


def _day(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).date().isoformat()
    text = str(value)
    return text[:10] if len(text) >= 10 else None


def _cutoff(as_of: str | None) -> str | None:
    if not as_of:
        return None
    try:
        return date.fromisoformat(as_of[:10]).isoformat()
    except ValueError as error:
        raise HTTPException(422, "as_of must be a date such as 2026-08-10") from error


def _threshold(session: Session, workspace_id: str) -> float:
    workspace = session.get(Workspace, workspace_id)
    value = (workspace.settings or {}).get("monitor_min_confidence", 0.8) if workspace else 0.8
    return float(value) if isinstance(value, (int, float)) and 0.5 <= value <= 1 else 0.8


def build(who: Viewer, session: Session, as_of: str | None) -> dict:
    cutoff = _cutoff(as_of)
    graph = records(who, session)
    latest = {entity["versions"][0]["id"]: entity["versions"][0] for entity in graph["records"]}
    # A decision is shown as originally made (its oldest version); later versions (e.g. a renewal) share its history.
    original = {entity["versions"][0]["id"]: entity["versions"][-1] for entity in graph["records"]}
    entity_of = {version["id"]: entity["versions"][0]["id"] for entity in graph["records"]
                 for version in entity["versions"]}

    def first_date(item: dict) -> str | None:
        dates = sorted(d for d in (_day(c.get("date")) for c in item["citations"]) if d)
        return _day(item["body"].get("decided_at")) or (dates[0] if dates else None)

    justified = defaultdict(set)  # decision -> assumptions
    for edge in graph["edges"]:
        src, dst = entity_of.get(edge["source"]), entity_of.get(edge["target"])
        if src and dst and latest[src]["kind"] == "assumption" and latest[dst]["kind"] == "decision" \
                and edge["type"] == "justifies":
            justified[dst].add(src)

    threshold = _threshold(session, who.workspace_id)
    checks = session.scalars(select(PremiseCheck).where(
        PremiseCheck.workspace_id == who.workspace_id, PremiseCheck.quote.is_not(None),
    )).all()
    spans = WorkspaceRetrieval(session, who.workspace_id, who.groups).get({row.span_id for row in checks})
    evidence = defaultdict(list)  # assumption entity head -> checks
    for row in checks:
        head = entity_of.get(row.node_id)
        span = spans.get(row.span_id)
        if not head or span is None or row.quote not in span.text or row.verdict not in PREMISE_VERDICTS \
                or row.confidence < threshold:
            continue
        citation = span.citation(row.quote)
        when = _day(citation.get("date")) or _day(row.created_at)
        evidence[head].append({"verdict": row.verdict, "status": STATUS[row.verdict], "date": when,
                               "confidence": row.confidence, "citation": citation})

    alerts = session.scalars(select(MonitorAlert).where(
        MonitorAlert.workspace_id == who.workspace_id, MonitorAlert.active.is_(True),
        MonitorAlert.kind == "decision_at_risk",
    )).all()
    alert_for = {}
    for row in alerts:
        head = entity_of.get(row.target_node_id)
        if head and row.review != "dismissed":
            alert_for[head] = {"id": row.id, "review": row.review,
                               "path": [entity_of.get(key) for key in row.node_ids if entity_of.get(key)]}

    decisions = []
    for head, current in latest.items():
        if current["kind"] != "decision":
            continue
        item = original[head] if original[head]["kind"] == "decision" else current
        made = first_date(item)
        if cutoff and made and made > cutoff:
            continue  # the decision did not exist yet
        assumptions, timeline = [], []
        if made:
            timeline.append({"date": made, "event": "decided", "status": "holding",
                             "text": f"Decision recorded: {item['title']}"})
        for key in sorted(justified[head], key=lambda k: latest[k]["title"].casefold()):
            assumption = latest[key]
            body = assumption["body"]
            seen = sorted((row for row in evidence[key] if not cutoff or (row["date"] and row["date"] <= cutoff)),
                          key=lambda row: (row["date"] or "", row["confidence"]))
            status = seen[-1]["status"] if seen else "holding"
            for row in seen:
                timeline.append({"date": row["date"], "event": row["verdict"].lower(), "status": row["status"],
                                 "assumption_id": key, "text": f"Assumption {row['status']}: {assumption['title']}",
                                 "citation": row["citation"]})
            assumptions.append({"id": key, "title": assumption["title"], "statement": body.get("statement"),
                                "criticality": body.get("criticality"), "status": status,
                                "citations": assumption["citations"], "evidence": seen})
        at_risk = any(a["status"] != "holding" for a in assumptions)
        alert = alert_for.get(head)
        if alert and not at_risk and not cutoff:
            at_risk = True  # a cascade through a dependent assumption
        timeline.sort(key=lambda row: (row["date"] or "", row["event"] != "decided"))
        risk_since = next((row["date"] for row in timeline if row["status"] in {"challenged", "broken"}), None)
        decisions.append({
            "id": head, "version_ids": [key for key, value in entity_of.items() if value == head],
            "title": item["title"], "statement": item["body"].get("statement"),
            "decided_by": item["body"].get("decided_by") or [], "decided_at": made,
            "rationale": item["body"].get("rationale"),
            "citations": list({(c["span_id"], c["quote"]): c for c in [*item["citations"], *current["citations"]]}.values()),
            "latest_title": current["title"] if current["id"] != item["id"] else None,
            "status": "At Risk" if at_risk else "Holding", "at_risk": at_risk, "risk_since": risk_since,
            "alert": alert, "assumptions": assumptions, "timeline": timeline,
        })
    decisions.sort(key=lambda row: (not row["at_risk"], -(len(row["assumptions"])), row["title"].casefold()))
    return {"as_of": cutoff, "decisions": decisions}


@router.get("")
def list_decisions(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)],
                   response: Response, as_of: Annotated[str | None, Query()] = None):
    response.headers["Cache-Control"] = "no-store"
    return build(who, session, as_of)


@router.get("/{decision_id}")
def decision_detail(decision_id: str, who: Annotated[Viewer, Depends(viewer)],
                    session: Annotated[Session, Depends(get_db)], response: Response,
                    as_of: Annotated[str | None, Query()] = None):
    response.headers["Cache-Control"] = "no-store"
    data = build(who, session, as_of)
    for row in data["decisions"]:
        if decision_id == row["id"] or decision_id in row["version_ids"]:
            return {"as_of": data["as_of"], "decision": row}
    raise HTTPException(404, "Decision not found or not yet made as of that date")
