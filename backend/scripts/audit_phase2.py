"""Check Echo Phase 2 records and citations after extraction.

Run inside the backend container: python -m scripts.audit_phase2 --workspace ID
"""

import argparse
import json
from collections import Counter, defaultdict

from sqlalchemy import and_, select

from app.db.evidence import Artifact, Span
from app.db.graph import ExtractionRun, GlossaryEntry, Node, NodeSource
from app.db.session import SessionLocal


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    args = parser.parse_args()
    ws = args.workspace

    with SessionLocal() as session:
        artifacts = list(session.scalars(select(Artifact).where(Artifact.workspace_id == ws)))
        runs = list(session.scalars(select(ExtractionRun).where(ExtractionRun.workspace_id == ws)))
        nodes = list(session.scalars(select(Node).where(Node.workspace_id == ws)))
        glossary = list(session.scalars(select(GlossaryEntry).where(GlossaryEntry.workspace_id == ws)))
        citations = list(session.execute(
            select(NodeSource, Span).outerjoin(Span, and_(
                Span.workspace_id == NodeSource.workspace_id,
                Span.id == NodeSource.span_id,
            )).where(NodeSource.workspace_id == ws)
        ))

    node_ids = {node.id for node in nodes}
    citation_counts = Counter(source.node_id for source, _ in citations)
    bad_quotes = sum(span is None or not source.quote or source.quote not in span.text
                     for source, span in citations)
    missing_nodes = sum(source.node_id not in node_ids for source, _ in citations)
    uncited_nodes = sum(citation_counts[node.id] == 0 for node in nodes)
    versions = defaultdict(list)
    for node in nodes:
        versions[node.entity_id].append(node.version)
    report = {
        "workspace": ws,
        "artifacts": len(artifacts),
        "extraction_runs_applied": sum(run.applied for run in runs),
        "model_items_discarded": sum(run.output.get("discarded_items", 0) for run in runs if run.applied),
        "records_by_kind": dict(sorted(Counter(node.kind for node in nodes).items())),
        "record_entities_with_multiple_versions": sum(len(items) > 1 for items in versions.values()),
        "glossary_proposals": len(glossary),
        "citations": len(citations),
        "invalid_quotes": bad_quotes,
        "orphan_citations": missing_nodes,
        "records_without_citations": uncited_nodes,
    }
    print(json.dumps(report, indent=2))
    if not artifacts or len({run.artifact_id for run in runs if run.applied}) < len(artifacts):
        parser.exit(1, "Import or extraction is incomplete.\n")
    if not nodes or bad_quotes or missing_nodes or uncited_nodes:
        parser.exit(1, "Phase 2 audit failed.\n")


if __name__ == "__main__":
    main()
