"""Folder connector: walks an evidence folder and yields canonical artifacts.

Evaluation material is never read. Directories named in `ALWAYS_EXCLUDED` are skipped wherever they appear,
user `--exclude` paths are skipped relative to the root, and symbolic links or paths resolving outside the root
are rejected, including paths supplied by a manifest.

Import runs in two stages. Discovery parses every file into candidates: one per document, email, meeting,
Slack thread, issue, ticket row or record. When a manifest (`_manifest.jsonl`) is present, each manifest entry
then becomes one artifact built from the candidates in its files, selected by `native_id` for files that hold
many records. The entry supplies identity, type, date, author and ACL. Files the manifest does not list are kept
as restricted evidence. Without a manifest, each candidate is an artifact with a default ACL.
"""
import json
import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from app.connectors.base import Acl, CanonicalArtifact, CanonicalPerson
from app.ingest import parse

ALWAYS_EXCLUDED = frozenset({"answer_key", "answer_keys", "world", "_work", "eval", "evals", "evaluation"})
MANIFEST_NAMES = ("_manifest.jsonl", "manifest.jsonl", "_manifest.json", "manifest.json")
TYPE_ALIASES = {"email_thread": "email", "chat_thread": "chat", "hr_export": "hr"}
DOCUMENTS = {".md", ".markdown", ".txt", ".docx", ".pdf", ".rst"}
TRANSCRIPTS = {".vtt", ".txt"}
NOTES_SUFFIX = "_notes.md"
SLACK_METADATA = {"channels.json", "users.json", "groups.json", "mpims.json", "dms.json", "integration_logs.json",
                  "canvases.json"}
SLACK_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")
HR_HEADERS = {"employee_id", "employee id", "manager", "manager_email", "department", "job title", "title", "team",
              "hire_date", "start_date", "email", "name", "full name"}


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
    key: str | None  # Record key inside a multi-record file: issue key, row key, document _id or thread ts.


@dataclass
class ManifestEntry:
    data: dict
    files: list[str]  # Paths relative to the connector root.

    @property
    def native_id(self) -> str:
        return str(self.data.get("native_id") or "")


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


def find_manifest(root: Path) -> Path | None:
    return next((root / name for name in MANIFEST_NAMES if (root / name).is_file()), None)


class FolderConnector:
    def __init__(self, root: Path, exclude: list[str] | None = None, default_visibility: str = "internal",
                 manifest: Path | None = None) -> None:
        self.root = root.resolve()
        self.exclude = {PurePosixPath(item.replace("\\", "/").strip("/")) for item in exclude or [] if item.strip("/")}
        self.default_visibility = default_visibility
        self.manifest_path = manifest
        self.result = FolderImport()
        self.entries: list[ManifestEntry] = []
        self.candidates: list[Candidate] = []
        self.people: dict[str, CanonicalPerson] = {}

    # Path safety ---------------------------------------------------------------------------------------------
    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix() if path != self.root else "."

    @staticmethod
    def evaluation_path(parts) -> bool:
        return any(part.casefold() in ALWAYS_EXCLUDED for part in parts)

    def allowed(self, path: Path, report: bool = True) -> bool:
        rel = PurePosixPath(self.rel(path))
        if self.evaluation_path(rel.parts):
            return False
        if any(rel == item or item in rel.parents for item in self.exclude):
            return False
        if path.is_symlink():
            if report:
                self.result.warnings.append(f"Skipped linked path {rel}")
            return False
        try:
            path.resolve().relative_to(self.root)
        except ValueError:
            if report:
                self.result.warnings.append(f"Skipped path outside the import folder: {rel}")
            return False
        return True

    def walk(self, directory: Path) -> Iterator[Path]:
        for child in sorted(directory.iterdir(), key=lambda item: item.name):
            if not self.allowed(child):
                if self.evaluation_path([child.name]) or child.is_symlink():
                    self.result.skipped.append(self.rel(child))
                continue
            if child.is_dir():
                yield from self.walk(child)
            elif child.is_file():
                yield child

    # Manifest ------------------------------------------------------------------------------------------------
    def _load_manifest(self) -> None:
        path = self.manifest_path or find_manifest(self.root)
        if path is None:
            return
        self.manifest_path = path = path.resolve()
        text = parse.read_text(path)
        rows = ([json.loads(line) for line in text.splitlines() if line.strip()] if path.suffix == ".jsonl"
                else json.loads(text))
        if isinstance(rows, dict):
            rows = rows.get("artifacts") or rows.get("items") or []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            values = row.get("files") or row.get("paths") or [row.get("path") or row.get("file")]
            files = [rel for value in values if isinstance(value, str)
                     if (rel := self._manifest_file(path.parent, value)) is not None]
            self.entries.append(ManifestEntry(row, files))

    def _manifest_file(self, base: Path, value: str) -> str | None:
        """Resolve a manifest path against the manifest folder or its parent. Returns a root-relative path."""
        pure = PurePosixPath(value.replace("\\", "/"))
        if pure.is_absolute() or self.evaluation_path(pure.parts):
            self.result.warnings.append(f"Manifest path rejected: {value}")
            return None
        candidates = [base / pure, base.parent / pure]
        found = next((candidate for candidate in candidates if candidate.exists() or candidate.is_symlink()), None)
        if found is None:
            self.result.warnings.append(f"Manifest file is missing: {value}")
            return None
        if any(parent.is_symlink() for parent in [found, *found.parents]):
            self.result.warnings.append(f"Manifest path rejected: {value}")
            return None
        resolved = found.resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError:
            try:
                resolved.relative_to(base.parent.resolve())
            except ValueError:
                self.result.warnings.append(f"Manifest path rejected: {value}")
            # Otherwise it belongs to a sibling import, such as seeds/mongo for the artifacts folder.
            return None
        return self.rel(resolved) if self.allowed(resolved, report=False) else None

    def _apply_manifest(self) -> None:
        by_file: dict[str, list[Candidate]] = defaultdict(list)
        for candidate in self.candidates:
            for file in candidate.artifact.native_location:
                by_file[file].append(candidate)
        sharing = defaultdict(int)
        for entry in self.entries:
            for file in entry.files:
                sharing[file] += 1
        used: set[int] = set()
        for entry in self.entries:
            if not entry.files:
                continue
            chosen = []
            for file in entry.files:
                for candidate in by_file.get(file, []):
                    if id(candidate) in used or not self._matches(entry, candidate, sharing[file] > 1):
                        continue
                    used.add(id(candidate))
                    chosen.append(candidate)
            if not chosen:
                self.result.warnings.append(
                    f"No evidence found for manifest entry {entry.data.get('artifact_id') or entry.files}")
                continue
            self.result.artifacts.append(self._merge(entry, chosen))
        for candidate in self.candidates:
            if id(candidate) not in used:
                # Unlisted evidence may duplicate restricted material, so it is restricted.
                self.result.unlisted.extend(candidate.artifact.native_location)
                self.result.artifacts.append(candidate.artifact.model_copy(update={"acl": Acl()}))
        self.result.unlisted = sorted(set(self.result.unlisted))

    @staticmethod
    def _matches(entry: ManifestEntry, candidate: Candidate, shared: bool) -> bool:
        if entry.native_id and candidate.key is not None:
            return entry.native_id == candidate.key
        if shared and candidate.artifact.type == "chat":
            # Shared Slack day files are matched by the thread's start date.
            created = parse.timestamp(entry.data.get("created_at"))
            return created is not None and candidate.artifact.created_at is not None \
                and created.date() == candidate.artifact.created_at.date()
        return True

    def _merge(self, entry: ManifestEntry, chosen: list[Candidate]) -> CanonicalArtifact:
        data = entry.data
        first = chosen[0].artifact
        spans = [span for candidate in chosen for span in candidate.artifact.spans]
        if first.type in {"email", "chat"}:
            spans.sort(key=lambda span: (span.ts is None, span.ts or 0))
        stated = parse.timestamp(data.get("created_at"))
        parsed_dates = [c.artifact.created_at for c in chosen if c.artifact.created_at]
        earliest = min(parsed_dates, default=None)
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
            native_id=str(data.get("artifact_id") or data.get("id") or first.native_id),
            native_location=files, source_system=str(data.get("source_system") or first.source_system),
            title=title, type=TYPE_ALIASES.get(kind, kind), created_at=created,
            author=data.get("author") or first.author,
            acl=record_acl(data) if any(key in data for key in ("acl", "visibility", "groups")) else first.acl,
            spans=spans, extra={key: value for key, value in extra.items() if value not in (None, [], {})},
        )

    # Entry points --------------------------------------------------------------------------------------------
    def load(self) -> FolderImport:
        if not self.root.is_dir():
            raise ValueError(f"{self.root} is not a folder")
        self._load_manifest()
        files = list(self.walk(self.root))
        claimed: set[Path] = set()
        if self.manifest_path is not None:
            claimed.add(self.manifest_path)
        for slack_root in sorted({path.parent for path in files if path.name in {"channels.json", "users.json"}}):
            claimed |= self._slack(slack_root, [path for path in files if slack_root in path.parents])
        for path in files:
            if path in claimed or path.name in MANIFEST_NAMES:
                continue
            self.result.files.append(self.rel(path))
            try:
                claimed |= self._file(path, files)
            except Exception as error:  # A single unreadable file should not stop the import.
                self.result.warnings.append(f"Could not parse {self.rel(path)}: {error.__class__.__name__}: {error}")
        return self._finish()

    def load_mongo_seeds(self) -> FolderImport:
        """Each `<db>.<collection>.json` holds an Extended JSON array of documents; each document is a candidate."""
        self._load_manifest()
        for path in self.walk(self.root):
            if path.suffix.casefold() != ".json" or path.stem.casefold() == "readme" or path == self.manifest_path:
                continue
            self.result.files.append(self.rel(path))
            try:
                self._json(path, mongo=True)
            except Exception as error:
                self.result.warnings.append(f"Could not parse {self.rel(path)}: {error.__class__.__name__}: {error}")
        return self._finish()

    def _finish(self) -> FolderImport:
        if self.entries:
            self._apply_manifest()
        else:
            self.result.artifacts = [candidate.artifact for candidate in self.candidates]
        self.result.directory = list(self.people.values())
        return self.result

    # Discovery -----------------------------------------------------------------------------------------------
    def _emit(self, *, native_id: str, files: list[str], parsed: parse.Parsed, type_: str, acl: Acl,
              source_system: str = "folder", key: str | None = None) -> None:
        if not parsed.spans:
            self.result.warnings.append(f"No readable text in {', '.join(files)}" + (f" ({key})" if key else ""))
            return
        self.candidates.append(Candidate(CanonicalArtifact(
            native_id=native_id, native_location=files, source_system=source_system, title=parsed.title[:500],
            type=type_, created_at=parsed.created_at, author=parsed.author, acl=acl, spans=parsed.spans,
            extra={k: v for k, v in parsed.extra.items() if v not in (None, [], {})},
        ), key))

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
                key = parse.issue_key(issue)
                self._emit(native_id=f"{rel}#{key}", files=[rel], parsed=parse.parse_github_issue(issue, rel),
                           type_="ticket", acl=record_acl(issue) if "acl" in issue else default, key=key)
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
        if b"\x00" in path.read_bytes()[:4096]:
            self.result.warnings.append(f"Skipped binary file {rel}")
            return {path}
        self._emit(native_id=rel, files=[rel], parsed=parse.parse_markdown(path, rel), type_="document", acl=default)
        return {path}

    @staticmethod
    def _looks_like_transcript(path: Path) -> bool:
        lines = [line.strip() for line in parse.read_text(path).splitlines()[:40] if line.strip()]
        lines = [line for line in lines if not parse.HEADER.match(line)]
        return len(lines) >= 2 and sum(bool(parse.SPEAKER.match(line)) for line in lines) >= len(lines) / 2

    def _meeting(self, path: Path, files: list[Path]) -> set[Path]:
        rel = self.rel(path)
        notes = path.parent / f"{path.stem}{NOTES_SUFFIX}"
        notes_parsed = parse.parse_markdown(notes, self.rel(notes)) if notes in files else None
        start = (notes_parsed.created_at if notes_parsed else None) or self._date_from_name(path.stem)
        parsed = (parse.parse_vtt if path.suffix.casefold() == ".vtt" else parse.parse_transcript)(path, rel, start)
        locations = [rel]
        if notes_parsed:
            when = parsed.created_at or start
            parsed.spans = parsed.spans + [span.model_copy(update={"ts": span.ts or when})
                                           for span in notes_parsed.spans]
            if parsed.title == path.stem.replace("_", " ") and notes_parsed.title != notes.stem.replace("_", " "):
                parsed.title = notes_parsed.title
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
        if "issue key" in headers:
            for index, row in enumerate(rows):
                parsed = parse.parse_jira_row(row, rel, index)
                self._emit(native_id=f"{rel}#{parsed.extra['key']}", files=[rel], parsed=parsed, type_="ticket",
                           acl=Acl(visibility=self.default_visibility), key=parsed.extra["key"])
            return {path}
        hr = "hr" in re.split(r"[_\-. ]", path.stem.casefold()) or len(headers & HR_HEADERS) >= 3
        for index, row in enumerate(rows):
            key = parse._pick(row, "employee_id", "Employee ID", "id", "email") or f"row-{index}"
            name = parse._pick(row, "name", "full_name", "Full Name", "employee_name")
            title = f"{path.stem.replace('_', ' ')}: {name or key}" if hr else None
            parsed = parse.parse_record(row, rel, f"row:{index}", title=title)
            self._emit(native_id=f"{rel}#row-{index}", files=[rel], parsed=parsed, type_="hr" if hr else "record",
                       acl=record_acl(row))
            if hr and name:
                # History exports repeat people; the last row wins.
                self.people[key] = CanonicalPerson(
                    key=key, name=name, email=parse._pick(row, "email", "Email"),
                    team=parse._pick(row, "team", "department", "Department"),
                    title=parse._pick(row, "title", "job_title", "Job Title", "role"))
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
            title = (record.get("title") or record.get("summary") or record.get("name") or record.get("vendor")
                     or record.get("subject") or f"{collection} {key}")
            parsed = parse.parse_record(record, rel, f"{'document' if mongo else 'record'}:{key}",
                                        title=f"{collection} {key}: {title}" if mongo else str(title))
            self._emit(native_id=f"{rel}#{key}", files=[rel], parsed=parsed, type_="db_record" if mongo else "record",
                       acl=record_acl(record), source_system=f"mongodb:{collection}" if mongo else "folder", key=key)
        return {path}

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
            self._emit(native_id=f"{self.rel(root)}#{channel}/{thread}", files=files_used, parsed=parsed,
                       type_="chat", acl=acl, source_system="slack", key=thread)
        return claimed
