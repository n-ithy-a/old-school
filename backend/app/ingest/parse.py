import csv
import email
import json
import mailbox
import re
from datetime import datetime, timezone
from email import policy
from email.utils import parsedate_to_datetime
from pathlib import Path

from app.connectors.base import CanonicalSpan


def timestamp(value) -> datetime | None:
    if isinstance(value, dict):
        value = value.get("$date")
        if isinstance(value, dict) and "$numberLong" in value:
            try:
                value = int(value["$numberLong"]) / 1000
            except (ValueError, TypeError, OverflowError):
                return None
    try:
        if isinstance(value, (int, float)) or (isinstance(value, str) and re.fullmatch(r"\d+\.\d+", value)):
            return datetime.fromtimestamp(float(value), timezone.utc)
        if isinstance(value, str):
            try:
                result = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                result = parsedate_to_datetime(value)
            return result if result.tzinfo else result.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return None


def record_text(record: dict) -> str:
    return "\n".join(
        f"{key}: {value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}"
        for key, value in record.items()
        if value is not None
    )


def mail_messages(path: Path):
    if path.suffix.lower() == ".eml":
        yield email.message_from_bytes(path.read_bytes(), policy=policy.default)
    else:
        box = mailbox.mbox(path, factory=lambda stream: email.message_from_binary_file(stream, policy=policy.default), create=False)
        try:
            yield from box
        finally:
            box.close()


def mail_span(message, file: str, index: int) -> CanonicalSpan:
    body = message.get_body(preferencelist=("plain",))
    lines = (body.get_content() if body else "").splitlines()
    text = "\n".join(line for line in lines if not re.match(r"^\s*>", line)).strip()
    return CanonicalSpan(
        locator=f"message:{message.get('Message-ID') or f'{file}:{index}'}",
        text=text,
        ts=timestamp(message.get("Date")),
        speaker=message.get("From"),
        file=file,
    )


def mail_thread_key(message, fallback: str) -> str:
    for header in ("References", "In-Reply-To", "Message-ID"):
        ids = re.findall(r"<[^>]+>", str(message.get(header, "")))
        if ids:
            return ids[0]
    return fallback


def read_records(path: Path) -> list[dict]:
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(value, dict):
        for key in ("issues", "records"):
            if isinstance(value.get(key), list):
                value = value[key]
                break
        else:
            value = [value]
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError("expected a JSON object or array of objects")
    return value


def parse_file(path: Path, file: str, artifact_type: str) -> list[CanonicalSpan]:
    suffix = path.suffix.lower()
    if suffix in {".eml", ".mbox"}:
        return [mail_span(message, file, index) for index, message in enumerate(mail_messages(path))]
    if suffix == ".docx":
        from docx import Document

        parts = [(f"paragraph:{index}", p.text) for index, p in enumerate(Document(path).paragraphs)]
    elif suffix == ".pdf":
        from pypdf import PdfReader

        parts = [(f"page:{page_no}:paragraph:{i}", part) for page_no, page in enumerate(PdfReader(path).pages, 1)
                 for i, part in enumerate(re.split(r"\n\s*\n", page.extract_text() or ""))]
    elif suffix in {".csv", ".json"}:
        return [span for index, row in enumerate(read_records(path)) for span in record_spans(row, file, index, artifact_type)]
    else:
        text = path.read_text(encoding="utf-8-sig")
        if "\x00" in text:
            raise ValueError("binary file has no plain-text representation")
        if suffix == ".vtt":
            result = []
            for index, block in enumerate(re.split(r"\n\s*\n", text)):
                match = re.search(r"-->[^\n]*\n([\s\S]+)", block)
                if match:
                    cue = match[1].strip()
                    voice = re.match(r"<v\s+([^>]+)>([\s\S]+)", cue)
                    result.append(CanonicalSpan(locator=f"cue:{index}", file=file,
                                                text=(voice[2] if voice else cue).removesuffix("</v>").strip(),
                                                speaker=voice[1] if voice else None))
            return result
        if suffix == ".txt" and artifact_type == "meeting":
            matches = list(re.finditer(r"^\[\d{2}:\d{2}:\d{2}\]\s+([^:\n]+):[ \t]*", text, re.M))
            if matches:
                return [
                    CanonicalSpan(locator=f"turn:{i}", file=file, speaker=match[1],
                                  text=text[match.end():matches[i + 1].start() if i + 1 < len(matches) else len(text)].strip())
                    for i, match in enumerate(matches)
                ]
        parts = [(f"paragraph:{index}", part) for index, part in enumerate(re.split(r"\n\s*\n", text))]
    return [CanonicalSpan(locator=locator, text=text.strip(), file=file) for locator, text in parts if text.strip()]


def record_spans(row: dict, file: str, index: int, artifact_type: str) -> list[CanonicalSpan]:
    native = (row.get("id") or row.get("key") or row.get("Issue key") or row.get("number") or row.get("_id")
              or index)
    locator = f"record:{native}"
    if artifact_type == "ticket":
        comments = row.get("comments")
        if isinstance(comments, list):
            base = {key: value for key, value in row.items() if key != "comments"}
            return [CanonicalSpan(locator=locator, text=record_text(base), file=file)] + [
                CanonicalSpan(locator=f"{locator}:comment:{i}", text=(
                    (comment.get("body") or record_text(comment)) if isinstance(comment, dict) else str(comment)
                ), file=file)
                for i, comment in enumerate(comments)
            ]
    return [CanonicalSpan(locator=locator, text=record_text(row), file=file)]
