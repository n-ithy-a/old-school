"""Folder connector: walks a dataset's `artifacts/` folder and yields canonical artifacts.

Evaluation material is never read. Directories named in `ALWAYS_EXCLUDED` are skipped wherever they appear,
user `--exclude` paths are skipped relative to the root, and symbolic links or paths resolving outside the root
are rejected, including paths supplied by the manifest.

Discovery parses every file into candidates: one per document, email, meeting, Slack thread, issue, ticket row
or record. With a manifest, `apply_manifest` turns each entry into one artifact and keeps unlisted files as
restricted. Without one, each candidate is an artifact; documents and messages are readable by every member and
structured records are restricted. ACL groups are only ever taken from the manifest.
"""
import json
import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from app.connectors import mongo
from app.connectors.base import Acl, CanonicalArtifact, CanonicalPerson
from app.connectors.manifest import (EVALUATION_DIRS, MANIFEST_NAMES, Candidate, FolderImport,  # noqa: F401
                                     ManifestEntry, apply_manifest, entry_files, evaluation_path, find_manifest,
                                     read_manifest)
from app.ingest import parse

ALWAYS_EXCLUDED = EVALUATION_DIRS
DOCUMENTS = {".md", ".markdown", ".txt", ".docx", ".pdf", ".rst"}
TRANSCRIPTS = {".vtt", ".txt"}
NOTES_SUFFIX = "_notes.md"
SLACK_METADATA = {"channels.json", "users.json", "groups.json", "mpims.json", "dms.json", "integration_logs.json",
                  "canvases.json"}
SLACK_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")
HR_HEADERS = {"employee_id", "employee id", "manager", "manager_email", "department", "job title", "title", "team",
              "hire_date", "start_date", "email", "name", "full name"}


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

    def allowed(self, path: Path, report: bool = True) -> bool:
        rel = PurePosixPath(self.rel(path))
        if evaluation_path(str(rel)):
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
                if evaluation_path(child.name) or child.is_symlink():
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
        for row in read_manifest(path):
            files = [rel for value in entry_files(row)
                     if (rel := self._manifest_file(path.parent, value)) is not None]
            self.entries.append(ManifestEntry(row, files))

    def _manifest_file(self, base: Path, value: str) -> str | None:
        """Resolve a manifest path against the manifest folder or its parent. Returns a root-relative path."""
        pure = PurePosixPath(value.replace("\\", "/"))
        if pure.is_absolute() or evaluation_path(value):
            self.result.warnings.append(f"Manifest path rejected: {value}")
            return None
        found = next((candidate for candidate in (base / pure, base.parent / pure)
                      if candidate.exists() or candidate.is_symlink()), None)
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
        if self.entries:
            apply_manifest(self.entries, self.candidates, self.result)
        else:
            self.result.artifacts = [candidate.artifact for candidate in self.candidates]
        self.result.directory = list(self.people.values())
        return self.result

    def load_mongo_seeds(self) -> FolderImport:
        """Offline fallback for MongoDB: read the `<db>.<collection>.json` seed files listed in README.json."""
        return mongo.load_seed_files(self.root, self.manifest_path)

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
                           type_="ticket", acl=default, key=key)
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
            # Structured records are restricted unless the manifest grants access.
            self._emit(native_id=f"{rel}#row-{index}", files=[rel], parsed=parsed, type_="hr" if hr else "record",
                       acl=Acl())
            if hr and name:
                # History exports repeat people; the last row wins.
                self.people[key] = CanonicalPerson(
                    key=key, name=name, email=parse._pick(row, "email", "Email"),
                    team=parse._pick(row, "team", "department", "Department"),
                    title=parse._pick(row, "title", "job_title", "Job Title", "role"))
        return {path}

    def _json(self, path: Path) -> set[Path]:
        rel = self.rel(path)
        data = json.loads(parse.read_text(path))
        for index, record in enumerate(data if isinstance(data, list) else [data]):
            if not isinstance(record, dict):
                record = {"value": record}
            key = str(record.get("_id") or record.get("id") or f"{index}")
            title = record.get("title") or record.get("name") or record.get("subject") or f"{path.stem} {key}"
            parsed = parse.parse_record(record, rel, f"record:{key}", title=str(title))
            self._emit(native_id=f"{rel}#{key}", files=[rel], parsed=parsed, type_="record", acl=Acl(), key=key)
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
            # Without a manifest, private channels are restricted: groups are only ever granted by the manifest.
            acl = Acl() if info.get("_private") or info.get("is_private") else Acl(visibility=self.default_visibility)
            first = spans[0].text.splitlines()[0]
            parsed = parse.Parsed(title=f"#{channel}: {first[:120]}", spans=spans, created_at=spans[0].ts,
                                  author=spans[0].speaker, extra={"channel": channel, "thread_ts": thread,
                                                                  "replies": len(spans) - 1})
            files_used = sorted({rel for _, rel in messages})
            self._emit(native_id=f"{self.rel(root)}#{channel}/{thread}", files=files_used, parsed=parsed,
                       type_="chat", acl=acl, source_system="slack", key=thread)
        return claimed
