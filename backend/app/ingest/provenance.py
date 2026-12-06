"""Plan and invalidate derivations attached to a particular evidence artifact."""
from dataclasses import dataclass, field

from sqlalchemy import delete, or_, select, update

from app.db.analogy import AnalogyFeedback, AnalogySuggestion
from app.db.evidence import Span
from app.db.graph import Edge, ExtractionRun, GlossaryEntry, Node, NodeSource
from app.db.monitor import MonitorAlert, PremiseCheck


@dataclass
class Cascade:
    rows: list[tuple] = field(default_factory=list)
    repairs: set[str] = field(default_factory=set)

    def counts(self):
        return {**{model.__tablename__: len(ids) for model, ids in self.rows},
                "artifacts_to_reextract": len(self.repairs)}

    def invalidate(self, session, workspace):
        for model, ids in self.rows:
            if model is not Span and ids:
                session.execute(delete(model).where(model.workspace_id == workspace, model.id.in_(ids)))
        if self.repairs:
            session.execute(update(ExtractionRun).where(
                ExtractionRun.workspace_id == workspace, ExtractionRun.artifact_id.in_(self.repairs),
            ).values(applied=False))


def plan(session, workspace, artifact_id):
    def ids(model, *conditions):
        return set(session.scalars(select(model.id).where(model.workspace_id == workspace, *conditions)))

    spans = ids(Span, Span.artifact_id == artifact_id)
    nodes = set(session.scalars(select(NodeSource.node_id).where(
        NodeSource.workspace_id == workspace, NodeSource.span_id.in_(spans),
    ))) if spans else set()
    refs = ids(NodeSource, NodeSource.node_id.in_(nodes))
    repairs = set(session.scalars(select(Span.artifact_id).join(NodeSource, (
        (NodeSource.workspace_id == Span.workspace_id) & (NodeSource.span_id == Span.id)
    )).where(Span.workspace_id == workspace, Span.artifact_id != artifact_id, NodeSource.node_id.in_(nodes))))
    suggestions = ids(AnalogySuggestion, AnalogySuggestion.node_id.in_(nodes))
    checks = ids(PremiseCheck, or_(PremiseCheck.span_id.in_(spans), PremiseCheck.node_id.in_(nodes)))
    alerts = {row.id for row in session.scalars(select(MonitorAlert).where(MonitorAlert.workspace_id == workspace))
              if row.check_id in checks or nodes.intersection(row.node_ids) or spans.intersection(row.span_ids)}
    edges = {row.id for row in session.scalars(select(Edge).where(Edge.workspace_id == workspace))
             if row.src_node_id in nodes or row.dst_node_id in nodes or spans.intersection(row.evidence_span_ids)}

    return Cascade([
        (AnalogyFeedback, ids(AnalogyFeedback, AnalogyFeedback.suggestion_id.in_(suggestions))),
        (AnalogySuggestion, suggestions),
        (MonitorAlert, alerts),
        (PremiseCheck, checks),
        (Edge, edges),
        (NodeSource, refs),
        (Node, nodes),
        (GlossaryEntry, ids(GlossaryEntry, GlossaryEntry.artifact_id == artifact_id)),
        (ExtractionRun, ids(ExtractionRun, ExtractionRun.artifact_id == artifact_id)),
        (Span, spans),
    ], repairs)
