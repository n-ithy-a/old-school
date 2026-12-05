"""Check a dataset's layout and manifest before import. Read-only; evaluation folders are never opened.

The format is specified in docs/DATASET_CONTRACT.md.
"""
import csv
import io
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from app.connectors.base import Acl
from app.connectors.manifest import (EVALUATION_DIRS, KNOWN_TYPES, MANIFEST_NAMES, REQUIRED_FIELDS, entry_files,
                                     evaluation_path)
from app.ingest import parse

SLACK_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")


@dataclass
class Report:
    root: Path
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    info: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def render(self) -> str:
        lines = [f"Dataset {self.root}"]
        lines += [f"  {line}" for line in self.info]
        lines += [f"  WARNING {line}" for line in self.warnings]
        lines += [f"  ERROR {line}" for line in self.errors]
        lines.append(f"  Result: {'OK' if self.ok else 'INVALID'} ({len(self.errors)} errors, "
                     f"{len(self.warnings)} warnings)")
        return "\n".join(lines)


def validate_dataset(root: Path) -> Report:
    root = root.resolve()
    report = Report(root)
    artifacts = root / "artifacts"
    if not artifacts.is_dir():
        report.errors.append("artifacts/ is missing")
        return report
    for name in sorted(EVALUATION_DIRS):
        if (root / name).exists():
            report.info.append(f"{name}/ present; Echo never reads it")
    manifest = next((artifacts / name for name in MANIFEST_NAMES if (artifacts / name).is_file()), None)
    files = sorted(path for path in artifacts.rglob("*") if path.is_file()
                   and not evaluation_path(path.relative_to(artifacts).as_posix()))
    listed: set[str] = set()
    if manifest is None:
        report.warnings.append("artifacts/_manifest.jsonl is missing: every file will be imported, and structured "
                               "records and private channels will be restricted")
    else:
        listed = _manifest(root, manifest, report)
    _slack(artifacts, report)
    _seeds(root / "seeds", report)
    unlisted = [path.relative_to(root).as_posix() for path in files if path != manifest
                and path.name not in {"users.json", "channels.json", "groups.json"}
                and path.relative_to(root).as_posix() not in listed]
    if manifest is not None and unlisted:
        report.warnings.append(f"{len(unlisted)} files are not in the manifest and will be imported as restricted: "
                               + ", ".join(unlisted[:10]) + (" ..." if len(unlisted) > 10 else ""))
    report.info.insert(0, f"{len(files)} files under artifacts/")
    return report


def _manifest(root: Path, manifest: Path, report: Report) -> set[str]:
    listed: set[str] = set()
    rows = []
    for number, line in enumerate(parse.read_text(manifest).splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as error:
            report.errors.append(f"manifest line {number}: not JSON ({error.msg})")
            continue
        if not isinstance(row, dict):
            report.errors.append(f"manifest line {number}: expected an object")
            continue
        rows.append((number, row))
    report.info.append(f"manifest: {len(rows)} entries")
    ids = Counter(str(row.get("artifact_id")) for _, row in rows)
    for duplicate in sorted(key for key, count in ids.items() if count > 1):
        report.errors.append(f"manifest: artifact_id {duplicate} appears {ids[duplicate]} times")
    types: Counter[str] = Counter()
    groups: set[str] = set()
    records: dict[str, set[str]] = {}
    for number, row in rows:
        where = f"manifest line {number} ({row.get('artifact_id', '?')})"
        missing = [name for name in REQUIRED_FIELDS if name not in row]
        if missing:
            report.errors.append(f"{where}: missing {', '.join(missing)}")
        kind = row.get("type")
        types[str(kind)] += 1
        if kind not in KNOWN_TYPES:
            report.errors.append(f"{where}: unknown type {kind!r}")
        if row.get("created_at") and parse.timestamp(row["created_at"]) is None:
            report.errors.append(f"{where}: created_at {row['created_at']!r} is not a date")
        if "participants" in row and not isinstance(row["participants"], list):
            report.errors.append(f"{where}: participants must be a list")
        acl = row.get("acl")
        if isinstance(acl, dict) and isinstance(acl.get("groups", []), list) and \
                acl.get("visibility") in {"public", "internal", "restricted"}:
            groups.update(Acl.model_validate(acl).groups)
        elif "acl" in row:
            report.errors.append(f"{where}: acl needs visibility public, internal or restricted and a groups list")
        paths = entry_files(row)
        if not paths:
            report.errors.append(f"{where}: files is empty")
        for value in paths:
            pure = PurePosixPath(value.replace("\\", "/"))
            if pure.is_absolute() or ".." in pure.parts or evaluation_path(value):
                report.errors.append(f"{where}: file {value} is outside artifacts/ and seeds/ or in an "
                                     "evaluation folder")
                continue
            path = root / pure
            if not path.is_file():
                report.errors.append(f"{where}: file {value} does not exist")
                continue
            if path.is_symlink():
                report.errors.append(f"{where}: file {value} is a link")
                continue
            listed.add(pure.as_posix())
            native = str(row.get("native_id") or "")
            if native and path.suffix in {".json", ".csv"}:
                keys = records.setdefault(value, _record_keys(path))
                if keys and native not in keys:
                    report.errors.append(f"{where}: native_id {native} not found in {value}")
    report.info.append("types: " + ", ".join(f"{kind} {count}" for kind, count in sorted(types.items())))
    report.info.append("ACL groups: " + (", ".join(sorted(groups)) or "none"))
    return listed


def _record_keys(path: Path) -> set[str]:
    """Keys a manifest native_id can refer to inside a multi-record file."""
    text = parse.read_text(path)
    try:
        if path.suffix == ".csv":
            rows = list(csv.DictReader(io.StringIO(text)))
            return {row.get("Issue key", "") for row in rows if row.get("Issue key")}
        data = json.loads(text)
    except ValueError:
        return set()
    items = data if isinstance(data, list) else []
    return {str(parse.extended_json(item.get("_id")) if "_id" in item else parse.issue_key(item))
            for item in items if isinstance(item, dict)}


def _slack(artifacts: Path, report: Report) -> None:
    for users in sorted(artifacts.rglob("users.json")):
        export = users.parent
        if evaluation_path(export.relative_to(artifacts).as_posix()):
            continue
        rel = export.relative_to(artifacts).as_posix()
        try:
            channels = json.loads(parse.read_text(export / "channels.json"))
            json.loads(parse.read_text(users))
        except (OSError, ValueError) as error:
            report.errors.append(f"Slack export {rel}: users.json and channels.json must be JSON ({error})")
            continue
        names = {channel.get("name") for channel in channels if isinstance(channel, dict)}
        days = 0
        for folder in sorted(path for path in export.iterdir() if path.is_dir()):
            if folder.name not in names:
                report.warnings.append(f"Slack export {rel}: channel folder {folder.name} is not in channels.json")
            for day in sorted(folder.iterdir()):
                if not SLACK_DAY.match(day.name):
                    report.warnings.append(f"Slack export {rel}: {folder.name}/{day.name} is not a YYYY-MM-DD.json")
                    continue
                days += 1
                try:
                    if not isinstance(json.loads(parse.read_text(day)), list):
                        raise ValueError("expected a list of messages")
                except ValueError as error:
                    report.errors.append(f"Slack export {rel}: {folder.name}/{day.name}: {error}")
        report.info.append(f"Slack export {rel}: {len(names)} channels, {days} day files")


def _seeds(seeds: Path, report: Report) -> None:
    mongo = seeds / "mongo"
    if not mongo.is_dir():
        return
    readme = mongo / "README.json"
    names = []
    if readme.is_file():
        try:
            names = [str(name) for name in json.loads(parse.read_text(readme)).get("collections", [])]
        except (ValueError, AttributeError):
            report.errors.append("seeds/mongo/README.json must be JSON with a collections list")
    else:
        report.warnings.append("seeds/mongo/README.json is missing; every <db>.<collection>.json will be loaded")
        names = sorted(path.stem for path in mongo.glob("*.json") if "." in path.stem)
    for name in names:
        if "." not in name:
            report.errors.append(f"seeds/mongo: collection {name} must be named <db>.<collection>")
        elif not (mongo / f"{name}.json").is_file():
            report.errors.append(f"seeds/mongo: {name}.json listed in README.json does not exist")
    report.info.append(f"Mongo seeds: {', '.join(names) or 'none'}")
