"""The dataset manifest (`artifacts/_manifest.jsonl`) and how its entries turn candidates into artifacts.

See docs/DATASET_CONTRACT.md for the format. The manifest is the only source of artifact identity, dates, authors
and ACL groups. Connectors parse sources into candidates; `apply_manifest` builds one artifact per entry from the
candidates in that entry's files and keeps every unlisted candidate as restricted evidence.
"""
import json
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from app.connectors.base import Acl, CanonicalArtifact, CanonicalPerson
from app.ingest import parse

MANIFEST_NAMES = ("_manifest.jsonl", "manifest.jsonl", "_manifest.json", "manifest.json")
TYPE_ALIASES = {"email_thread": "email", "chat_thread": "chat", "hr_export": "hr"}
KNOWN_TYPES = {"document", "ticket", "chat_thread", "email_thread", "meeting", "db_record", "hr_export",
               "email", "chat", "hr"}
REQUIRED_FIELDS = ("artifact_id", "type", "source_system", "native_id", "files", "created_at", "author",
                   "participants", "acl")
EVALUATION_DIRS = frozenset({"answer_key", "answer_keys", "world", "_work", "eval", "evals", "evaluation"})


@dataclass
class FolderImport:
    artifacts: list[CanonicalArtifact] = field(default_factory=list)
    directory: list[CanonicalPerson] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    unlisted: list[str] = field(default_factory=list)


@dataclass
class Candidate:
    artifact: CanonicalArtifact
    key: str | None  # Record key inside a multi-record source: issue key, row key, document _id or thread ts.


@dataclass
class ManifestEntry:
    data: dict
    files: list[str]  # Locations in the connector's terms, matched against candidate.native_location.

    @property
    def native_id(self) -> str:
        return str(self.data.get("native_id") or "")


def find_manifest(root: Path) -> Path | None:
    return next((root / name for name in MANIFEST_NAMES if (root / name).is_file()), None)


def read_manifest(path: Path) -> list[dict]:
    text = parse.read_text(path)
    rows = ([json.loads(line) for line in text.splitlines() if line.strip()] if path.suffix == ".jsonl"
            else json.loads(text))
    if isinstance(rows, dict):
        rows = rows.get("artifacts") or rows.get("items") or []
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def entry_files(row: dict) -> list[str]:
    values = row.get("files") or row.get("paths") or [row.get("path") or row.get("file")]
    return [value for value in values if isinstance(value, str)]


def evaluation_path(value: str) -> bool:
    return any(part.casefold() in EVALUATION_DIRS for part in PurePosixPath(value.replace("\\", "/")).parts)


def manifest_acl(row: dict) -> Acl:
    acl = row.get("acl")
    return Acl.model_validate(acl) if isinstance(acl, dict) else Acl()


def apply_manifest(entries: list[ManifestEntry], candidates: list[Candidate], result: FolderImport,
                   warn_missing: bool = True) -> None:
    by_file: dict[str, list[Candidate]] = {}
    for candidate in candidates:
        for file in candidate.artifact.native_location:
            by_file.setdefault(file, []).append(candidate)
    sharing: dict[str, int] = {}
    for entry in entries:
        for file in entry.files:
            sharing[file] = sharing.get(file, 0) + 1
    used: set[int] = set()
    for entry in entries:
        if not entry.files:
            continue
        chosen = []
        for file in entry.files:
            for candidate in by_file.get(file, []):
                if id(candidate) in used or not _matches(entry, candidate, sharing[file] > 1):
                    continue
                used.add(id(candidate))
                chosen.append(candidate)
        if chosen:
            result.artifacts.append(_merge(entry, chosen))
        elif warn_missing:
            result.warnings.append(f"No evidence found for manifest entry {entry.data.get('artifact_id')}")
    for candidate in candidates:
        if id(candidate) not in used:
            # Unlisted evidence may duplicate restricted material, so nobody can read it until it is listed.
            result.unlisted.extend(candidate.artifact.native_location)
            result.artifacts.append(candidate.artifact.model_copy(update={"acl": Acl()}))
    result.unlisted = sorted(set(result.unlisted))


def _matches(entry: ManifestEntry, candidate: Candidate, shared: bool) -> bool:
    if entry.native_id and candidate.key is not None:
        return entry.native_id == candidate.key
    if shared and candidate.artifact.type == "chat":
        # Shared Slack day files are matched by the thread's start date.
        created = parse.timestamp(entry.data.get("created_at"))
        return created is not None and candidate.artifact.created_at is not None \
            and created.date() == candidate.artifact.created_at.date()
    return True


def _merge(entry: ManifestEntry, chosen: list[Candidate]) -> CanonicalArtifact:
    data = entry.data
    first = chosen[0].artifact
    spans = [span for candidate in chosen for span in candidate.artifact.spans]
    if first.type in {"email", "chat"}:
        spans.sort(key=lambda span: (span.ts is None, span.ts or 0))
    stated = parse.timestamp(data.get("created_at"))
    earliest = min((c.artifact.created_at for c in chosen if c.artifact.created_at), default=None)
    # Prefer the precise parsed time when it falls on the manifest's date.
    created = earliest if earliest and (stated is None or earliest.date() == stated.date()) else stated
    files = list(dict.fromkeys(file for candidate in chosen for file in candidate.artifact.native_location))
    extra = {**first.extra, "participants": data.get("participants") or first.extra.get("participants"),
             "manifest_native_id": data.get("native_id") or None}
    if len(chosen) > 1:
        extra["parts"] = len(chosen)
    kind = data.get("type") or first.type
    title = data.get("title") or first.title
    if len(chosen) > 1 and first.type in {"hr", "record"}:
        title = data.get("title") or PurePosixPath(files[0]).stem.replace("_", " ")
    return CanonicalArtifact(
        native_id=str(data.get("artifact_id") or first.native_id),
        native_location=files, source_system=str(data.get("source_system") or first.source_system),
        title=title, type=TYPE_ALIASES.get(kind, kind), created_at=created,
        author=data.get("author") or first.author, acl=manifest_acl(data), spans=spans,
        extra={key: value for key, value in extra.items() if value not in (None, [], {})},
    )
