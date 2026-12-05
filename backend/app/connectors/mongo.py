"""MongoDB connector. Each document becomes one candidate; the dataset manifest supplies identity and ACLs.

Documents are read from a live MongoDB (`MongoConnector`) or, offline, from the Extended JSON seed files that
`infra/seed_mongo.py` loads (`load_seed_files`). Both produce identical artifacts, so switching between them
re-imports nothing. A collection `<db>.<collection>` is matched to manifest entries whose files are named
`<db>.<collection>.json`; documents are matched to entries by `_id` = `native_id`.
"""
import json
from datetime import date, datetime
from pathlib import Path, PurePosixPath

from app.connectors.base import Acl, CanonicalArtifact
from app.connectors.manifest import (Candidate, FolderImport, ManifestEntry, apply_manifest, entry_files,
                                     evaluation_path, read_manifest)
from app.ingest import parse

SYSTEM_DATABASES = {"admin", "config", "local"}
TITLE_FIELDS = ("title", "summary", "name", "vendor", "subject")


def plain(value):
    """Convert BSON values (ObjectId, datetime, Decimal128) and Extended JSON wrappers to JSON values."""
    if isinstance(value, dict):
        if len(value) == 1 and next(iter(value)).startswith("$"):
            return plain(parse.extended_json(value))
        return {key: plain(inner) for key, inner in value.items()}
    if isinstance(value, list):
        return [plain(item) for item in value]
    if isinstance(value, datetime | date):
        stamp = parse.timestamp(value)
        return stamp.isoformat() if stamp else str(value)
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def document_candidate(collection: str, document: dict) -> Candidate:
    record = plain(document)
    key = str(record.get("_id"))
    location = f"mongodb:{collection}"
    title = next((str(record[field]) for field in TITLE_FIELDS if record.get(field)), key)
    parsed = parse.parse_record(record, location, f"document:{key}", title=f"{collection} {key}: {title}")
    return Candidate(CanonicalArtifact(
        native_id=f"{collection}#{key}", native_location=[location], source_system=location, title=parsed.title,
        type="db_record", created_at=parsed.created_at, acl=Acl(), spans=parsed.spans,
    ), key)


def manifest_entries(manifest: Path | None, result: FolderImport) -> list[ManifestEntry]:
    """Entries whose files name a collection seed file (`<db>.<collection>.json`)."""
    entries = []
    for row in read_manifest(manifest) if manifest else []:
        files = []
        for value in entry_files(row):
            if evaluation_path(value):
                result.warnings.append(f"Manifest path rejected: {value}")
            elif value.endswith(".json"):
                files.append(f"mongodb:{PurePosixPath(value).stem}")
        entries.append(ManifestEntry(row, files))
    return entries


def finish(candidates: list[Candidate], manifest: Path | None, result: FolderImport) -> FolderImport:
    entries = manifest_entries(manifest, result)
    if entries:
        apply_manifest(entries, candidates, result, warn_missing=False)
        collections = {location for candidate in candidates for location in candidate.artifact.native_location}
        for entry in entries:
            if entry.files and set(entry.files) <= collections and not any(
                    entry.data.get("artifact_id") == artifact.native_id for artifact in result.artifacts):
                result.warnings.append(f"No document found for manifest entry {entry.data.get('artifact_id')}")
    else:
        result.artifacts = [candidate.artifact for candidate in candidates]
    return result


def seed_collections(seeds: Path) -> list[tuple[str, Path]]:
    """(collection name, file) pairs from README.json, or every `<db>.<collection>.json` when it is absent."""
    readme = seeds / "README.json"
    names = []
    if readme.is_file():
        names = [str(name) for name in json.loads(parse.read_text(readme)).get("collections", [])]
    if not names:
        names = sorted(path.stem for path in seeds.glob("*.json") if path.name != "README.json" and "." in path.stem)
    return [(name, seeds / f"{name}.json") for name in names]


def load_seed_files(seeds: Path, manifest: Path | None = None) -> FolderImport:
    """Offline fallback: read the seed files directly instead of MongoDB."""
    result = FolderImport()
    candidates = []
    for name, path in seed_collections(seeds):
        if not path.is_file():
            result.warnings.append(f"Seed file for {name} is missing: {path.name}")
            continue
        result.files.append(path.name)
        documents = json.loads(parse.read_text(path))
        for document in documents if isinstance(documents, list) else [documents]:
            candidates.append(document_candidate(name, document))
    return finish(candidates, manifest, result)


class MongoConnector:
    def __init__(self, client, manifest: Path | None = None, databases: list[str] | None = None,
                 collections: list[str] | None = None) -> None:
        self.client = client
        self.manifest = manifest
        self.databases = databases
        self.collections = collections  # Exact `<db>.<collection>` names; a dataset import passes its README.json list.

    def names(self) -> list[str]:
        if self.collections is not None:
            return list(self.collections)
        databases = self.databases or sorted(name for name in self.client.list_database_names()
                                             if name not in SYSTEM_DATABASES)
        return [f"{database}.{collection}" for database in databases
                for collection in sorted(self.client[database].list_collection_names())]

    def load(self) -> FolderImport:
        result = FolderImport()
        candidates = []
        for name in self.names():
            database, collection = name.split(".", 1)
            result.files.append(f"mongodb:{name}")
            for document in self.client[database][collection].find().sort("_id", 1):
                candidates.append(document_candidate(name, document))
        return finish(candidates, self.manifest, result)
