"""Folder connector: walks an evidence folder and yields canonical artifacts.

Evaluation material is never read. Directories named in `ALWAYS_EXCLUDED` are skipped wherever they appear,
user `--exclude` paths are skipped relative to the root, and symbolic links or paths resolving outside the root
are rejected. A manifest, when present, may override an artifact's type, title, date and ACL.
"""
import json
import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from app.connectors.base import Acl, CanonicalArtifact, CanonicalPerson, CanonicalSpan
from app.ingest import parse

ALWAYS_EXCLUDED = frozenset({"answer_key", "answer_keys", "world", "_work", "eval", "evals", "evaluation"})
MANIFEST_NAMES = ("manifest.json", "manifest.jsonl", "_manifest.json")
TYPE_ALIASES = {"email_thread": "email", "chat_thread": "chat", "hr_export": "hr"}
DOCUMENTS = {".md", ".markdown", ".txt", ".docx", ".pdf", ".rst"}
TRANSCRIPTS = {".vtt", ".txt"}
NOTES_SUFFIX = "_notes.md"
SLACK_METADATA = {"channels.json", "users.json", "groups.json", "mpims.json", "dms.json", "integration_logs.json",
                  "canvases.json"}
SLACK_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")
HR_HEADERS = {"employee_id", "employee id", "manager", "department", "job title", "title", "team", "hire_date",
              "start_date", "email", "name", "full name"}


@dataclass
class FolderImport:
    artifacts: list[CanonicalArtifact] = field(default_factory=list)
    directory: list[CanonicalPerson] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _acl(value, default: str) -> Acl:
    if isinstance(value, Acl):
        return value
    if isinstance(value, dict):
        return Acl.model_validate(value)
    if isinstance(value, str):
        return Acl(visibility=value) if value in {"public", "internal", "restricted"} else Acl(visibility="restricted",
                                                                                                 groups=[value])
    if isinstance(value, list):
        return Acl(visibility="restricted", groups=[str(group) for group in value])
    return Acl(visibility=default)


def record_acl(record: dict) -> Acl:
    """Structured records declare access inline or are restricted."""
    if "acl" in record:
        return _acl(record["acl"], "restricted")
    if "visibility" in record or "groups" in record:
        return Acl.model_validate({"visibility": record.get("visibility", "restricted"),
                                   "groups": record.get("groups") or []})
    return Acl(visibility="restricted")


class FolderConnector:
    def __init__(self, root: Path, exclude: list[str] | None = None, default_visibility: str = "internal") -> None:
        self.root = root.resolve()
        self.exclude = {PurePosixPath(item.replace("\\", "/").strip("/")) for item in exclude or [] if item.strip("/")}
        self.default_visibility = default_visibility
        self.result = FolderImport()
        self.manifest: dict[str, dict] = {}

    # Path safety ---------------------------------------------------------------------------------------------
    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def allowed(self, path: Path) -> bool:
        rel = PurePosixPath(self.rel(path)) if path != self.root else PurePosixPath(".")
        if any(part.casefold() in ALWAYS_EXCLUDED for part in rel.parts):
            return False
        if any(rel == item or item in rel.parents for item in self.exclude):
            return False
        if path.is_symlink():
            self.result.warnings.append(f"Skipped linked path {rel}")
            return False
        try:
            path.resolve().relative_to(self.root)
        except ValueError:
            self.result.warnings.append(f"Skipped path outside the import folder: {rel}")
            return False
        return True

    def resolve_manifest_path(self, value: str) -> Path | None:
        candidate = (self.root / value).resolve() if not Path(value).is_absolute() else Path(value).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError:
            self.result.warnings.append(f"Manifest path outside the import folder was rejected: {value}")
            return None
        if not self.allowed(candidate):
            return None
        return candidate

    def walk(self, directory: Path) -> Iterator[Path]:
        for child in sorted(directory.iterdir(), key=lambda item: item.name):
            if not self.allowed(child):
                if child.name.casefold() in ALWAYS_EXCLUDED or child.is_symlink():
                    self.result.skipped.append(self.rel(child))
                continue
            if child.is_dir():
                yield from self.walk(child)
            elif child.is_file():
                yield child

    # Entry point ---------------------------------------------------------------------------------------------
    def load(self) -> FolderImport:
        if not self.root.is_dir():
            raise ValueError(f"{self.root} is not a folder")
        self._load_manifest()
        files = list(self.walk(self.root))
        claimed: set[Path] = set()
        for slack_root in sorted({path.parent for path in files if path.name in {"channels.json", "users.json"}}):
            claimed |= self._slack(slack_root, [path for path in files if slack_root in path.parents
                                                or path.parent == slack_root])
        for path in files:
            if path in claimed or path.name in MANIFEST_NAMES:
                continue
            self.result.files.append(self.rel(path))
            try:
                claimed |= self._file(path, files)
            except Exception as error:  # A single unreadable file should not stop the import.
                self.result.warnings.append(f"Could not parse {self.rel(path)}: {error.__class__.__name__}: {error}")
        return self.result

    def _load_manifest(self) -> None:
        for name in MANIFEST_NAMES:
            path = self.root / name
            if not path.is_file() or not self.allowed(path):
                continue
            text = parse.read_text(path)
            entries = ([json.loads(line) for line in text.splitlines() if line.strip()] if name.endswith(".jsonl")
                       else json.loads(text))
            if isinstance(entries, dict):
                entries = entries.get("artifacts") or entries.get("items") or list(entries.values())
            for entry in entries if isinstance(entries, list) else []:
                if not isinstance(entry, dict):
                    continue
                paths = entry.get("paths") or entry.get("files") or [entry.get("path") or entry.get("file")]
                for value in [item for item in paths if isinstance(item, str)]:
                    if (resolved := self.resolve_manifest_path(value)) is not None:
                        self.manifest[self.rel(resolved)] = entry
            return

    def _emit(self, *, native_id: str, files: list[str], parsed: parse.Parsed, type_: str, acl: Acl,
              source_system: str = "folder") -> None:
        entry = next((self.manifest[file] for file in files if file in self.manifest), None)
        if entry:
            type_ = TYPE_ALIASES.get(entry.get("type"), entry.get("type") or type_)
            if any(key in entry for key in ("acl", "visibility", "groups")):
                acl = record_acl(entry)
            parsed.title = entry.get("title") or parsed.title
            parsed.created_at = parse.timestamp(entry.get("created_at") or entry.get("date")) or parsed.created_at
            native_id = str(entry.get("id") or entry.get("artifact_id") or native_id)
        if not parsed.spans:
            self.result.warnings.append(f"No readable text in {', '.join(files)}")
            return
        self.result.artifacts.append(CanonicalArtifact(
            native_id=native_id, native_location=files, source_system=source_system, title=parsed.title[:500],
            type=type_, created_at=parsed.created_at, author=parsed.author, acl=acl, spans=parsed.spans,
            extra={key: value for key, value in parsed.extra.items() if value not in (None, [], {})},
        ))

    def _file(self, path: Path, files: list[Path]) -> set[Path]:
        rel = self.rel(path)
        suffix = path.suffix.casefold()
        default = Acl(visibility=self.default_visibility)
        if path.name.endswith(NOTES_SUFFIX):
            stem = path.name[:-len(NOTES_SUFFIX)]
            if any(path.parent / f"{stem}{ext}" in files for ext in TRANSCRIPTS):
                return set()  # Claimed by its transcript.
        if suffix in TRANSCRIPTS and (suffix == ".vtt" or self._looks_like_transcript(path)):
            return self._meeting(path, files)
        if path.name.casefold() == "github_issues.json" or (suffix == ".json" and "github" in path.stem.casefold()
                                                             and "issue" in path.stem.casefold()):
            issues = json.loads(parse.read_text(path))
            for issue in issues if isinstance(issues, list) else issues.get("issues", []):
                parsed = parse.parse_github_issue(issue, rel)
                self._emit(native_id=f"{rel}#{issue.get('number') or issue.get('id')}", files=[rel], parsed=parsed,
                           type_="github_issue", acl=_acl(issue.get("acl"), self.default_visibility)
                           if "acl" in issue else default)
            return {path}
        if suffix == ".csv":
            return self._csv(path)
        if suffix in {".eml", ".mbox"}:
            parsed = parse.parse_eml(path, rel) if suffix == ".eml" else parse.parse_mbox(path, rel)
            self._emit(native_id=rel, files=[rel], parsed=parsed, type_="email", acl=default)
            return {path}
        if suffix == ".json":
            return self._json(path)
        if suffix in DOCUMENTS:
            parser = {".docx": parse.parse_docx, ".pdf": parse.parse_pdf}.get(suffix, parse.parse_markdown)
            self._emit(native_id=rel, files=[rel], parsed=parser(path, rel), type_="document", acl=default)
            return {path}
        raw = path.read_bytes()[:4096]
        if b"\x00" in raw:
            self.result.warnings.append(f"Skipped binary file {rel}")
            return {path}
        self._emit(native_id=rel, files=[rel], parsed=parse.parse_markdown(path, rel), type_="document", acl=default)
        return {path}

    @staticmethod
    def _looks_like_transcript(path: Path) -> bool:
        lines = [line for line in parse.read_text(path).splitlines()[:40] if line.strip()]
        return len(lines) >= 2 and sum(bool(parse.SPEAKER.match(line.strip())) for line in lines) >= len(lines) / 2

    def _meeting(self, path: Path, files: list[Path]) -> set[Path]:
        rel = self.rel(path)
        notes = path.parent / f"{path.stem}{NOTES_SUFFIX}"
        notes_parsed = parse.parse_markdown(notes, self.rel(notes)) if notes in files else None
        start = (notes_parsed.created_at if notes_parsed else None) or self._date_from_name(path.stem)
        parsed = (parse.parse_vtt if path.suffix.casefold() == ".vtt" else parse.parse_transcript)(path, rel, start)
        locations = [rel]
        if notes_parsed:
            parsed.spans = parsed.spans + [span.model_copy(update={"ts": span.ts or start})
                                           for span in notes_parsed.spans]
            parsed.title = notes_parsed.title if notes_parsed.title != notes.stem.replace("_", " ") else parsed.title
            locations.append(self.rel(notes))
        self._emit(native_id=rel, files=locations, parsed=parsed, type_="meeting",
                   acl=Acl(visibility=self.default_visibility))
        return {path, notes}

    @staticmethod
    def _date_from_name(name: str):
        match = re.search(r"(\d{4})[-_]?(\d{2})[-_]?(\d{2})", name)
        return parse.timestamp(f"{match.group(1)}-{match.group(2)}-{match.group(3)}") if match else None

    def _csv(self, path: Path) -> set[Path]:
        rel = self.rel(path)
        rows = parse.read_csv(path)
        headers = {key.casefold() for row in rows[:1] for key in row}
        if {"issue key", "summary"} <= headers or "issue key" in headers:
            for index, row in enumerate(rows):
                parsed = parse.parse_jira_row(row, rel, index)
                self._emit(native_id=f"{rel}#{parsed.extra['key']}", files=[rel], parsed=parsed, type_="jira_issue",
                           acl=Acl(visibility=self.default_visibility))
            return {path}
        hr = "hr" in path.stem.casefold().split("_") or len(headers & HR_HEADERS) >= 3
        for index, row in enumerate(rows):
            key = (parse._pick(row, "employee_id", "Employee ID", "id", "email") or f"row-{index}")
            name = parse._pick(row, "name", "full_name", "Full Name", "employee_name")
            parsed = parse.parse_record(row, rel, f"row:{index}", title=f"{name or key}" if hr else None)
            self._emit(native_id=f"{rel}#{key}", files=[rel], parsed=parsed, type_="hr" if hr else "record",
                       acl=record_acl(row))
            if hr and name:
                self.result.directory.append(CanonicalPerson(
                    key=key, name=name, email=parse._pick(row, "email", "Email"),
                    team=parse._pick(row, "team", "department", "Department"),
                    title=parse._pick(row, "title", "job_title", "Job Title", "role")))
        return {path}

    def _json(self, path: Path, *, mongo: bool = False) -> set[Path]:
        rel = self.rel(path)
        data = json.loads(parse.read_text(path))
        if mongo:
            data = parse.extended_json(data)
        records = data if isinstance(data, list) else [data]
        collection = path.stem
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                record = {"value": record}
            key = str(record.get("_id") or record.get("id") or f"{index}")
            title = record.get("title") or record.get("name") or record.get("subject") or f"{collection} {key}"
            parsed = parse.parse_record(record, rel, f"{'document' if mongo else 'record'}:{key}", title=str(title))
            self._emit(native_id=f"{rel}#{key}", files=[rel], parsed=parsed, type_=collection if mongo else "record",
                       acl=record_acl(record), source_system="mongo" if mongo else "folder")
        return {path}

    def load_mongo_seeds(self) -> FolderImport:
        """Each `<collection>.json` holds an Extended JSON array of documents; each document is one artifact."""
        for path in self.walk(self.root):
            if path.suffix.casefold() != ".json":
                continue
            self.result.files.append(self.rel(path))
            try:
                self._json(path, mongo=True)
            except Exception as error:
                self.result.warnings.append(f"Could not parse {self.rel(path)}: {error.__class__.__name__}: {error}")
        return self.result

    # Slack ---------------------------------------------------------------------------------------------------
    def _slack(self, root: Path, files: list[Path]) -> set[Path]:
        users = parse.slack_user_names(root)
        channels = {}
        for name in ("channels.json", "groups.json", "mpims.json", "dms.json"):
            if (root / name).is_file():
                for channel in json.loads(parse.read_text(root / name)):
                    channels[channel.get("name") or channel.get("id")] = {**channel, "_private": name != "channels.json"}
        threads: dict[tuple[str, str], list[tuple[dict, str]]] = defaultdict(list)
        claimed = {path for path in files if path.parent == root and path.name in SLACK_METADATA}
        for path in files:
            if path.parent.parent != root or not SLACK_DAY.match(path.name):
                continue
            claimed.add(path)
            self.result.files.append(self.rel(path))
            try:
                messages = json.loads(parse.read_text(path))
            except ValueError as error:
                self.result.warnings.append(f"Could not parse {self.rel(path)}: {error}")
                continue
            for message in messages:
                if message.get("subtype") in {"channel_join", "channel_leave"} or not message.get("ts"):
                    continue
                thread = message.get("thread_ts") or message["ts"]
                threads[(path.parent.name, thread)].append((message, self.rel(path)))
        for (channel, thread), messages in sorted(threads.items()):
            messages.sort(key=lambda item: float(item[0]["ts"]))
            spans = [span for message, rel in messages
                     if (span := parse.slack_message_span(message, rel, users)) is not None]
            if not spans:
                continue
            info = channels.get(channel, {})
            acl = Acl(visibility="restricted", groups=[f"slack:{channel}"]) if info.get("_private") or info.get(
                "is_private") else Acl(visibility=self.default_visibility)
            first = spans[0].text.splitlines()[0]
            parsed = parse.Parsed(title=f"#{channel}: {first[:120]}", spans=spans, created_at=spans[0].ts,
                                  author=spans[0].speaker, extra={"channel": channel, "thread_ts": thread,
                                                                  "replies": len(spans) - 1})
            files_used = sorted({rel for _, rel in messages})
            self._emit(native_id=f"{self.rel(root) if root != self.root else '.'}#{channel}/{thread}",
                       files=files_used, parsed=parsed, type_="chat", acl=acl, source_system="slack")
        return claimed
