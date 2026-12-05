"""Onboarding brief for a new joiner, and the relationship graph between records."""

from collections import Counter, defaultdict
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.api.decisions import build as build_decisions
from app.api.extraction import Viewer, _glossary_rows, records, viewer
from app.db.session import get_db

router = APIRouter(tags=["onboarding"])


@router.get("/onboarding")
def onboarding(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)],
               response: Response):
    response.headers["Cache-Control"] = "no-store"
    decisions = build_decisions(who, session, None)["decisions"]
    graph = records(who, session)
    latest = [entity["versions"][0] for entity in graph["records"]]

    people = Counter()
    for item in latest:
        for name in item["body"].get("decided_by") or []:
            people[name] += 2
        for cite in item["citations"]:
            if cite.get("speaker"):
                people[cite["speaker"]] += 1
    # Knowledge at risk: decisions whose rationale rests on a single person's statements.
    at_risk_knowledge = []
    for row in decisions:
        speakers = {cite.get("speaker") for cite in row["citations"] if cite.get("speaker")}
        if len(speakers) == 1 and row["rationale"]:
            at_risk_knowledge.append({"id": row["id"], "title": row["title"], "holder": next(iter(speakers)),
                                      "rationale": row["rationale"]})
    commitments = [{"id": item["id"], "title": item["title"], "due": item["body"].get("due"),
                    "owner": item["body"].get("owner"), "citations": item["citations"][:1]}
                   for item in latest if item["kind"] == "commitment"]
    commitments.sort(key=lambda row: str(row["due"] or "9999"))
    glossary = [{"term": row.term, "concept": row.normalized_concept, "team": row.team, "example": sources[0]}
                for row, sources in _glossary_rows(who, session)]
    return {
        "key_decisions": [{key: row[key] for key in ("id", "title", "statement", "rationale", "decided_by",
                                                       "decided_at", "status", "citations")}
                          for row in sorted(decisions, key=lambda r: (-len(r["assumptions"]), r["title"]))[:8]],
        "at_risk": [{"id": row["id"], "title": row["title"], "risk_since": row["risk_since"]}
                    for row in decisions if row["at_risk"]],
        "people": [{"name": name, "weight": weight} for name, weight in people.most_common(10)],
        "glossary": glossary,
        "commitments": commitments[:10],
        "knowledge_at_risk": at_risk_knowledge[:6],
    }


@router.get("/graph")
def relationship_graph(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)],
                       response: Response):
    response.headers["Cache-Control"] = "no-store"
    graph = records(who, session)
    head = {version["id"]: entity["versions"][0]["id"] for entity in graph["records"] for version in entity["versions"]}
    latest = {entity["versions"][0]["id"]: entity["versions"][0] for entity in graph["records"]}
    status = {row["id"]: row["status"] for row in build_decisions(who, session, None)["decisions"]}
    edges, degree = {}, defaultdict(int)
    for edge in graph["edges"]:
        src, dst = head.get(edge["source"]), head.get(edge["target"])
        if src and dst and src != dst:
            edges[(src, dst, edge["type"])] = {"source": src, "target": dst, "type": edge["type"]}
            degree[src] += 1
            degree[dst] += 1
    nodes = [{"id": key, "kind": item["kind"], "title": item["title"], "degree": degree[key],
              "status": status.get(key)} for key, item in latest.items()
             if degree[key] or item["kind"] == "decision"]
    return {"nodes": nodes, "edges": list(edges.values())}
