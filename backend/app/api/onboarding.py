"""Onboarding ("Start here") company brief and the relationship explorer.

Everything is built from existing records and spans. Generated sentences come from the Ask pipeline, so each one is
a verified claim with citations; the LLM output is disk-cached and the generated brief is stored per workspace.
"""

from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.api.decisions import build as build_decisions
from app.api.extraction import Viewer, _glossary_rows, records, viewer
from app.api.monitor import _read as read_monitor
from app.db.evidence import Artifact, Person
from app.db.models import Workspace
from app.db.session import SessionLocal, get_db
from app.engines.answer import AskRequest, answer
from app.retrieval.hybrid import WorkspaceRetrieval

router = APIRouter(tags=["onboarding"])

BRIEF_QUESTIONS = {
    "company": "What does {name} do, what products does it build, and who are its customers?",
    "systems": "What are the main systems, projects and vendors {name}'s engineering teams work with?",
}


def _day(value) -> str | None:
    return str(value)[:10] if value else None


def _cites(citations: list[dict], limit: int = 2) -> list[dict]:
    return [{key: cite.get(key) for key in ("span_id", "file", "locator", "quote", "date", "speaker", "title")}
            for cite in citations[:limit]]


def _generated(session: Session, who: Viewer) -> dict:
    workspace = session.get(Workspace, who.workspace_id)
    return ((workspace.settings or {}).get("onboarding_brief") or {}) if workspace else {}


def generate_brief(session: Session, who: Viewer, client, embedder) -> dict:
    """Run the cited Ask pipeline for each brief section and store the verified claims on the workspace."""
    sections = {}
    workspace = session.get(Workspace, who.workspace_id)
    name = workspace.name if workspace else "the company"
    for key, template in BRIEF_QUESTIONS.items():
        question = template.format(name=name)
        retrieval = WorkspaceRetrieval(session, who.workspace_id, who.groups)
        result = answer(AskRequest(question=question), retrieval, client, embedder)
        sections[key] = {"question": question, "claims": result["claims"], "declined": not result["claims"]}
    from fastapi.encoders import jsonable_encoder

    brief = jsonable_encoder({"generated_at": datetime.now(timezone.utc).isoformat(), "sections": sections})
    workspace = session.get(Workspace, who.workspace_id)
    workspace.settings = {**(workspace.settings or {}), "onboarding_brief": brief}
    flag_modified(workspace, "settings")
    session.commit()
    return brief


def _people(session: Session, who: Viewer, latest: list[dict]) -> list[dict]:
    """Who to ask about what: authorship and participation in artifacts, plus record ownership."""
    alias = {}
    for person in session.scalars(select(Person).where(Person.workspace_id == who.workspace_id)):
        name = person.display_name or (person.emails or [None])[0]
        for key in [person.display_name, *(person.emails or []), *(person.handles or []), *(person.aliases or [])]:
            if isinstance(key, str) and key:
                alias[key.casefold()] = name

    def canon(value: str) -> str:
        return alias.get(value.casefold(), value)

    weight = Counter()
    topics = defaultdict(Counter)
    sources = defaultdict(list)
    artifacts = [row for row in session.scalars(select(Artifact).where(Artifact.workspace_id == who.workspace_id))
                 if who.permits(row.metadata_json.get("acl") or {})]
    for row in artifacts:
        meta = row.metadata_json
        system = meta.get("source_system") or meta.get("type")
        if meta.get("author"):
            weight[canon(meta["author"])] += 2
            topics[canon(meta["author"])][f"{system}"] += 1
        for person in meta.get("participants") or []:
            weight[canon(person)] += 1
    for item in latest:
        owners = list(item["body"].get("decided_by") or []) + ([item["body"]["owner"]] if item["body"].get("owner") else [])
        for person in owners:
            if not isinstance(person, str):
                continue
            person = canon(person)
            weight[person] += 3
            topics[person][item["title"]] += 3
            if item["citations"] and len(sources[person]) < 2:
                sources[person].append({"record_id": item["id"], "kind": item["kind"], "title": item["title"],
                                        "citation": _cites(item["citations"], 1)[0]})
    return [{"name": name, "ask_about": [topic for topic, _ in topics[name].most_common(4)],
             "records": sources[name]} for name, _ in weight.most_common(12)]


def _glossary(who: Viewer, session: Session) -> list[dict]:
    concepts = defaultdict(list)
    for row, examples in _glossary_rows(who, session):
        concepts[row.normalized_concept.casefold()].append(
            {"term": row.term, "team": row.team, "concept": row.normalized_concept, "citation": examples[0]})
    groups = [{"concept": terms[0]["concept"], "terms": terms} for terms in concepts.values()]
    groups.sort(key=lambda group: (-len({item["term"].casefold() for item in group["terms"]}), group["concept"]))
    return groups[:20]


@router.get("/onboarding")
def onboarding(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)],
               response: Response):
    response.headers["Cache-Control"] = "no-store"
    decisions = build_decisions(who, session, None)["decisions"]
    graph = records(who, session)
    latest = [entity["versions"][0] for entity in graph["records"]]
    monitor = read_monitor(who, session)

    key_decisions = sorted(decisions, key=lambda r: (-len(r["assumptions"]), -len(r["citations"]), r["title"]))[:10]
    timeline = []
    for item in latest:
        if item["kind"] not in {"decision", "event"} or not item["citations"]:
            continue
        when = _day(item["body"].get("decided_at") or item["body"].get("occurred_at") or item["body"].get("date")) \
            or min((_day(c.get("date")) for c in item["citations"] if c.get("date")), default=None)
        if when:
            timeline.append({"date": when, "kind": item["kind"], "record_id": item["id"], "title": item["title"],
                             "citation": _cites(item["citations"], 1)[0]})
    timeline.sort(key=lambda row: row["date"])
    if len(timeline) > 40:  # keep every decision, thin out events
        keep = [row for row in timeline if row["kind"] == "decision"]
        events = [row for row in timeline if row["kind"] == "event"]
        timeline = sorted(keep + events[:: max(1, len(events) // max(1, 40 - len(keep)))], key=lambda r: r["date"])

    open_problems = [{"record_id": item["id"], "title": item["title"], "citations": _cites(item["citations"], 1)}
                     for item in latest if item["kind"] == "problem"
                     and not (item["body"].get("resolution") or item["body"].get("fix") or item["body"].get("status") in {"resolved", "fixed"})]
    open_problems.sort(key=lambda row: str(row["citations"][0].get("date") if row["citations"] else ""), reverse=True)
    alerts = [row for row in monitor["alerts"] if row["review"] != "dismissed"]
    workspace = session.get(Workspace, who.workspace_id)
    return {
        "workspace": workspace.name if workspace else "",
        "brief": _generated(session, who),
        "people": _people(session, who, latest),
        "key_decisions": [{"id": row["id"], "title": row["title"], "rationale": row["rationale"],
                           "decided_by": row["decided_by"], "decided_at": row["decided_at"], "status": row["status"],
                           "citations": _cites(row["citations"])} for row in key_decisions],
        "timeline": timeline,
        "now": {
            "at_risk": [{"id": row["id"], "title": row["title"], "risk_since": row["risk_since"]}
                        for row in decisions if row["at_risk"]],
            "overdue": [{"record_id": row["target_node_id"], "title": row["path"][0]["title"], "due": row["due"],
                         "citations": _cites(row["citations"], 1)}
                        for row in alerts if row["kind"] == "overdue_commitment"],
            "open_problems": open_problems[:8],
        },
        "glossary": _glossary(who, session),
    }


@router.post("/onboarding/brief")
def regenerate(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)]):
    if not who.admin:
        raise HTTPException(403, "Regenerating the brief requires an admin token")
    from app.api.ask import ask_client, ask_embedder

    return generate_brief(session, who, ask_client(), ask_embedder())


def _record_nodes(graph: dict) -> tuple[dict, dict]:
    head = {version["id"]: entity["versions"][0]["id"] for entity in graph["records"] for version in entity["versions"]}
    latest = {entity["versions"][0]["id"]: entity["versions"][0] for entity in graph["records"]}
    return head, latest


@router.get("/graph")
def relationship_graph(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)],
                       response: Response, center: Annotated[str | None, Query()] = None,
                       hops: Annotated[int, Query(ge=1, le=2)] = 2):
    """Records, people and source documents around a record (1-2 hops), or the whole record graph."""
    response.headers["Cache-Control"] = "no-store"
    graph = records(who, session)
    head, latest = _record_nodes(graph)
    status = {row["id"]: row["status"] for row in build_decisions(who, session, None)["decisions"]}
    adjacency = defaultdict(set)
    edges = {}

    def link(a: str, b: str, kind: str):
        if a == b:
            return
        edges[(a, b, kind)] = {"source": a, "target": b, "type": kind}
        adjacency[a].add(b)
        adjacency[b].add(a)

    nodes = {}
    for key, item in latest.items():
        nodes[key] = {"id": key, "kind": item["kind"], "title": item["title"], "status": status.get(key),
                      "detail": item["body"].get("statement") or item["body"].get("rationale") or item["body"].get("summary"),
                      "citations": _cites(item["citations"], 3)}
    for edge in graph["edges"]:
        src, dst = head.get(edge["source"]), head.get(edge["target"])
        if src and dst:
            link(src, dst, edge["type"])
    for key, item in latest.items():
        people = list(item["body"].get("decided_by") or []) + ([item["body"]["owner"]] if isinstance(item["body"].get("owner"), str) else [])
        for person in people:
            if isinstance(person, str):
                pid = f"person:{person.casefold()}"
                nodes.setdefault(pid, {"id": pid, "kind": "person", "title": person, "status": None, "detail": None, "citations": []})
                link(pid, key, "decided_by" if item["kind"] == "decision" else "owns")
        for cite in item["citations"][:3]:
            did = f"doc:{cite['file']}"
            nodes.setdefault(did, {"id": did, "kind": "document", "title": cite.get("title") or cite["file"],
                                   "status": None, "detail": cite["file"], "citations": []})
            if len(nodes[did]["citations"]) < 3:
                nodes[did]["citations"].append(_cites([cite], 1)[0])
            link(key, did, "cited_in")

    if center:
        start = head.get(center, center)
        if start not in nodes:
            raise HTTPException(404, "Record not found")
        keep, frontier = {start}, {start}
        for _ in range(hops):
            # Documents and people are hubs: expand through them only from the center itself.
            frontier = {n for node in frontier for n in adjacency[node]
                        if node == start or not node.startswith(("doc:", "person:"))} - keep
            keep |= frontier
        if len(keep) > 80:
            first = adjacency[start] | {start}
            keep = first | set(sorted(keep - first, key=lambda n: -len(adjacency[n]))[: 80 - len(first)])
    else:
        keep = {key for key in latest if latest[key]["kind"] == "decision"
                or any(not n.startswith(("doc:", "person:")) for n in adjacency[key])}
    return {"center": head.get(center, center) if center else None,
            "nodes": [nodes[key] for key in keep],
            "edges": [edge for edge in edges.values() if edge["source"] in keep and edge["target"] in keep]}


@router.get("/workspace")
def workspace_info(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)],
                   response: Response):
    """Which workspace this token opens: used by the UI's workspace switcher and token status."""
    response.headers["Cache-Control"] = "no-store"
    workspace = session.get(Workspace, who.workspace_id)
    return {"id": who.workspace_id, "name": workspace.name if workspace else who.workspace_id,
            "admin": who.admin, "groups": sorted(who.groups)}
