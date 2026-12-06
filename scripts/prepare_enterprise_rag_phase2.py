"""Export a small EnterpriseRAG-Bench slice for Echo's Phase 2 importer.

Install `datasets` on the host, then run this script from the repository root.
The reference questions are deliberately written outside the evidence folder.
"""

import argparse
import json
import re
from pathlib import Path

from datasets import load_dataset


DATASET = "onyx-dot-app/EnterpriseRAG-Bench"
TYPE_MAP = {
    "slack": "chat",
    "gmail": "email",
    "fireflies": "meeting",
    "linear": "ticket",
    "jira": "ticket",
    "hubspot": "db_record",
    "confluence": "document",
    "google_drive": "document",
    "github": "document",
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("dataset/enterprise_rag_phase2"))
    parser.add_argument("--questions", type=int, default=5)
    parser.add_argument("--max-docs", type=int, default=20)
    args = parser.parse_args()
    if args.questions < 1 or args.max_docs < 1:
        parser.error("--questions and --max-docs must be positive")

    root = args.output.resolve()
    evidence = root / "artifacts"
    if root.exists() and (any(evidence.iterdir()) if evidence.exists() else False):
        parser.error(f"evidence directory is not empty: {evidence}")
    if (root / "reference_questions.json").exists():
        parser.error(f"reference file already exists: {root / 'reference_questions.json'}")
    evidence.mkdir(parents=True, exist_ok=True)

    # Prefer related-document and conflicting-information cases for Phase 2.
    priority = ("Conflicting Info", "Project Related", "Intra-Document Reasoning", "Semantic", "Basic")
    questions = load_dataset(DATASET, "questions", split="test", streaming=True)
    candidates = []
    for row in questions:
        ids = list(dict.fromkeys(row.get("expected_doc_ids") or []))
        if ids and len(ids) <= args.max_docs:
            candidates.append((row, ids))
    candidates.sort(key=lambda pair: priority.index(pair[0]["question_type"])
                    if pair[0]["question_type"] in priority else len(priority))

    selected, wanted = [], set()
    for row, ids in candidates:
        new_ids = set(ids) - wanted
        if len(selected) < args.questions and len(wanted) + len(new_ids) <= args.max_docs:
            selected.append(row)
            wanted.update(ids)
    if not selected:
        parser.error("no questions fit the requested document limit")

    found = {}
    for doc in load_dataset(DATASET, "documents", split="test", streaming=True):
        doc_id = doc.get("doc_id")
        if doc_id in wanted:
            found[doc_id] = doc
            if len(found) == len(wanted):
                break
    missing = wanted - found.keys()
    if missing:
        raise RuntimeError(f"could not find {len(missing)} referenced documents: {sorted(missing)}")

    with (evidence / "_manifest.jsonl").open("w", encoding="utf-8") as manifest:
        for doc_id in sorted(found):
            doc = found[doc_id]
            content = doc.get("content")
            if not isinstance(content, str) or not content.strip():
                raise ValueError(f"empty or non-text content for {doc_id}")
            safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", doc_id)
            filename = f"{safe_id}.txt"
            (evidence / filename).write_text(content, encoding="utf-8")
            source = str(doc.get("source_type") or "other").lower()
            manifest.write(json.dumps({
                "artifact_id": doc_id,
                "native_id": doc_id,
                "source_system": source,
                "title": str(doc.get("title") or doc_id),
                "type": TYPE_MAP.get(source, "document"),
                "files": [filename],
                "acl": {"visibility": "internal", "groups": []},
            }, ensure_ascii=False) + "\n")

    # This file must never be copied into Echo's evidence directory.
    (root / "reference_questions.json").write_text(
        json.dumps(selected, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"evidence_dir": str(evidence), "documents": len(found),
                      "questions": len(selected), "reference": str(root / "reference_questions.json")}))


if __name__ == "__main__":
    main()
