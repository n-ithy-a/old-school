import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from app.connectors.base import Acl, CanonicalArtifact
from app.connectors.slack_export import slack_threads
from app.ingest.parse import mail_messages, mail_span, mail_thread_key, parse_file, read_records, timestamp

TYPE_MAP = {"email_thread": "email", "chat_thread": "chat", "hr_export": "hr"}
EXT_TYPES = {
    ".eml": "email", ".mbox": "email", ".vtt": "meeting",
    ".md": "document", ".txt": "document", ".docx": "document", ".pdf": "document",
}


class FolderConnector:
    """Read one explicit evidence root and collect visible import warnings."""

    def __init__(self, root: Path, *, exclude: tuple[str, ...] = (), mongo_seeds: bool = False):
        if root.is_symlink() or root.is_junction():
            raise ValueError("evidence root must be a real directory")
        self.root = root.resolve(strict=True)
        if not self.root.is_dir() or self.root.name.casefold() in {"answer_key", "world", "_work"}:
            raise ValueError("select the evidence directory")
        if any(part.casefold() in {"answer_key", "world", "_work"} for part in self.root.parts):
            raise ValueError("evaluation data cannot be ingested")
        if any((self.root / name).exists() for name in ("artifacts", "answer_key", "world", "_work")):
            raise ValueError("select the artifacts directory or a standalone evidence directory")
        self.exclude = tuple(PurePosixPath(item.replace("\\", "/")).as_posix().rstrip("/") for item in exclude)
        self.mongo_seeds = mongo_seeds
        self.warnings: list[str] = []

    def _path(self, raw: str) -> tuple[Path, str]:
        item = PurePosixPath(raw.replace("\\", "/"))
        parts = item.parts[1:] if item.parts and item.parts[0] == "artifacts" else item.parts
        if not parts or item.is_absolute() or any(
            part in {".", ".."} or ":" in part or part.casefold() in {"world", "answer_key", "_work"} for part in parts
        ):
            raise ValueError("path outside evidence scope")
        rel = PurePosixPath(*parts).as_posix()
        if any(rel == prefix or rel.startswith(prefix + "/") for prefix in self.exclude):
            raise ValueError("excluded by configuration")
        path = self.root
        for part in parts:
            path = path / part
            if path.is_symlink() or path.is_junction():
                raise ValueError("linked evidence paths are disallowed")
        if not path.resolve().is_relative_to(self.root) or not path.is_file():
            raise ValueError("file missing or outside evidence scope")
        return path, rel

    def _entries(self) -> list[dict]:
        manifest = self.root / "_manifest.jsonl"
        if not self.mongo_seeds and (manifest.exists() or manifest.is_symlink()):
            path, _ = self._path("_manifest.jsonl")
            rows = []
            for index, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict) or not isinstance(row.get("files"), list) or not row.get("artifact_id"):
                        raise ValueError("expected an artifact_id and file list")
                    rows.append(row)
                except ValueError as exc:
                    self.warnings.append(f"manifest line {index}: {exc}")
            return rows

        rows = []
        for folder, dirs, files in self.root.walk():
            dirs[:] = sorted(name for name in dirs if name.casefold() not in {"answer_key", "world", "_work"}
                             and not (folder / name).is_symlink() and not (folder / name).is_junction())
            for name in sorted(files):
                path = folder / name
                rel = path.relative_to(self.root).as_posix()
                if self.mongo_seeds:
                    if path.suffix.lower() == ".json" and path.name.casefold() != "readme.json":
                        rows.append({"files": [rel], "artifact_id": rel, "type": "db_record",
                                     "source_system": "mongodb", "standalone": True})
                    continue
                kind = "meeting" if name.endswith("_notes.md") else EXT_TYPES.get(path.suffix.lower(), "other")
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json", name) and len(path.relative_to(self.root).parts) >= 2:
                    if (folder.parent / "channels.json").is_file() or (folder.parent / "users.json").is_file():
                        kind = "chat"
                if name not in {"users.json", "channels.json", "_manifest.jsonl"}:
                    rows.append({"files": [rel], "artifact_id": rel, "type": kind, "standalone": True})
        return rows

    def read(self) -> list[CanonicalArtifact]:
        entries = self._entries()
        entries.sort(key=lambda row: timestamp(row.get("created_at")) or datetime.max.replace(tzinfo=timezone.utc))
        file_counts = Counter(
            raw.replace("\\", "/").removeprefix("artifacts/")
            for row in entries for raw in row["files"] if isinstance(raw, str)
        )
        standalone_threads = defaultdict(list)
        standalone_mail = defaultdict(dict)
        artifacts = []
        for row in entries:
            spans = []
            kind = TYPE_MAP.get(row.get("type"), row.get("type", "other"))
            if kind not in {"email", "chat", "meeting", "document", "ticket", "db_record", "hr"}:
                kind = "other"
            artifact_id = str(row["artifact_id"])
            native = str(row.get("native_id") or artifact_id)
            system = str(row.get("source_system") or ("slack" if kind == "chat" else "folder"))
            try:
                acl = Acl.model_validate(row.get("acl") or {})
            except ValueError as exc:
                self.warnings.append(f"{artifact_id}: invalid permissions ({exc.error_count()} validation errors)")
                continue
            for raw in row["files"]:
                try:
                    if not isinstance(raw, str):
                        raise ValueError("expected a file path")
                    path, rel = self._path(raw)
                    if kind == "email" and row.get("standalone"):
                        for index, message in enumerate(mail_messages(path)):
                            span = mail_span(message, rel, index)
                            if span.text:
                                thread = standalone_mail[mail_thread_key(message, span.locator)]
                                if span.locator not in thread or path.suffix.lower() == ".eml":
                                    thread[span.locator] = span
                        continue
                    if kind == "chat" and path.suffix.lower() == ".json":
                        if path.name in {"users.json", "channels.json"}:
                            continue
                        threads = slack_threads(read_records(path), rel)
                        if row.get("standalone"):
                            for root, messages in threads.items():
                                standalone_threads[(str(path.parent.relative_to(self.root)), root)].extend(messages)
                            continue
                        selected = [messages for root, messages in threads.items()
                                    if root == native or re.search(rf"(?<![0-9.]){re.escape(root)}(?![0-9.])", native)]
                        # A day file owned by one manifest entry with no thread ID is that whole conversation.
                        if not selected and file_counts[rel] == 1 and (len(threads) == 1 or not row.get("native_id")):
                            selected = list(threads.values())
                        if not selected and threads:
                            raise ValueError("could not identify the Slack thread")
                        spans.extend(span for messages in selected for span in messages)
                    else:
                        parsed = parse_file(path, rel, kind)
                        if file_counts[rel] > 1 and kind in {"ticket", "db_record", "hr", "email"}:
                            matches = [span for span in parsed if self._matches_locator(span.locator, native)]
                            if not matches:
                                raise ValueError("could not identify the record in a shared file")
                            parsed = matches
                        spans.extend(parsed)
                except Exception as exc:
                    self.warnings.append(f"{artifact_id} ({raw}): {exc}")
            if not any(span.text.strip() for span in spans):
                if kind not in {"chat", "email"} or not row.get("standalone"):
                    self.warnings.append(f"{artifact_id}: skipped, no readable spans")
                continue
            if self.mongo_seeds and row.get("standalone"):
                for span in spans:
                    artifacts.append(CanonicalArtifact(
                        type="db_record", title=f"{artifact_id} · {span.locator}",
                        native_id=f"{artifact_id}:{span.locator}", source_system="mongodb",
                        acl=acl, spans=[span], native_location=[span.file],
                    ))
                continue
            by_locator = {}
            for span in spans:
                if span.text.strip():
                    # Prefer the individual email to its duplicate in the mailbox export.
                    key = span.locator if kind in {"email", "chat"} else f"{span.file}:{span.locator}"
                    previous = by_locator.get(key)
                    if previous is None or (span.file.endswith(".eml") and previous.file.endswith(".mbox")):
                        by_locator[key] = span
            artifacts.append(CanonicalArtifact(
                type=kind, title=str(row.get("title") or artifact_id), native_id=native, manifest_id=artifact_id,
                source_system=system, created_at=timestamp(row.get("created_at")),
                author=row.get("author") if isinstance(row.get("author"), str) else None,
                participants=[p for p in (row.get("participants") or []) if isinstance(p, str)],
                acl=acl, spans=sorted(by_locator.values(), key=lambda span: span.ts or datetime.max.replace(tzinfo=timezone.utc)),
                native_location=list(dict.fromkeys(span.file for span in spans)),
            ))
        for (channel, root), messages in standalone_threads.items():
            spans = sorted({span.locator: span for span in messages}.values(), key=lambda span: span.ts or datetime.max.replace(tzinfo=timezone.utc))
            artifacts.append(CanonicalArtifact(
                type="chat", title=f"Slack thread {root}", native_id=f"{channel}:{root}", source_system="slack",
                created_at=spans[0].ts, spans=spans, native_location=list(dict.fromkeys(span.file for span in spans)),
            ))
        for root, messages in standalone_mail.items():
            spans = sorted(messages.values(), key=lambda span: span.ts or datetime.max.replace(tzinfo=timezone.utc))
            artifacts.append(CanonicalArtifact(
                type="email", title=f"Email thread {root}", native_id=root, source_system="folder",
                created_at=spans[0].ts, author=spans[0].speaker, spans=spans,
                native_location=list(dict.fromkeys(span.file for span in spans)),
            ))
        return sorted(artifacts, key=lambda artifact: artifact.created_at or datetime.max.replace(tzinfo=timezone.utc))

    @staticmethod
    def _matches_locator(locator: str, native: str) -> bool:
        key = locator.split(":", 1)[-1].split(":comment:", 1)[0]
        return key == native or (key.strip("<>") == native.strip("<>")) or (
            bool(key) and bool(re.search(rf"(?<![\w.]){re.escape(key)}(?![\w.])", native))
        )

    def directory(self, artifacts: list[CanonicalArtifact]) -> list[dict]:
        records = []
        files = set()
        for artifact in artifacts:
            if artifact.acl.visibility not in {"public", "internal"} or artifact.acl.groups:
                continue
            if artifact.type == "hr":
                # The parser already checked which records belong to this artifact.
                for span in artifact.spans:
                    records.append(dict(line.split(": ", 1) for line in span.text.splitlines() if ": " in line))
            if artifact.type == "chat":
                files.update(((PurePosixPath(span.file).parent.parent / "users.json").as_posix(), span.speaker)
                             for span in artifact.spans if span.speaker)
        handles = defaultdict(set)
        for file, speaker in files:
            handles[file].add(speaker)
        for file, speakers in sorted(handles.items()):
            try:
                path, _ = self._path(file)
                records.extend(row for row in read_records(path) if row.get("id") in speakers)
            except (ValueError, OSError) as exc:
                self.warnings.append(f"{file}: {exc}")
        return records
