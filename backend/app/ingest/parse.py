"""Timestamp parsing and one text parser per supported source format.

Parsers turn a file into `Parsed`: a title, optional date and author, and spans whose offsets point into the
text extracted from that file. They never decide workspace, ACL or artifact identity; connectors do that.
"""
import csv
import email
import io
import json
import mailbox
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email import policy
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

from app.connectors.base import CanonicalSpan

PARAGRAPH_LIMIT = 4000


def timestamp(value: str | int | float | datetime | date | None) -> datetime | None:
    """Return a timezone-aware datetime. Naive values are treated as UTC, unparseable values as None."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day)
    elif isinstance(value, int | float):
        seconds = float(value) / 1000 if float(value) > 1e11 else float(value)
        try:
            return datetime.fromtimestamp(seconds, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    else:
        text = str(value).strip()
        if not text:
            return None
        if re.fullmatch(r"\d{9,13}(\.\d+)?", text):
            return timestamp(float(text))
        return _parse_text(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _parse_text(text: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            for pattern in ("%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M", "%m/%d/%Y %H:%M", "%m/%d/%Y", "%d %b %Y",
                            "%b %d, %Y", "%Y/%m/%d %H:%M:%S", "%d/%b/%y %I:%M %p", "%Y-%m-%dT%H:%M:%S.%f%z"):
                try:
                    parsed = datetime.strptime(text, pattern)
                    break
                except ValueError:
                    continue
            else:
                return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


@dataclass
class Parsed:
    title: str
    spans: list[CanonicalSpan]
    created_at: datetime | None = None
    author: str | None = None
    extra: dict = field(default_factory=dict)


def read_text(path: Path) -> str:
    """Decode a text file with normalized newlines. Span offsets index this extracted text."""
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1252"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def paragraphs(text: str, file: str, prefix: str = "", ts: datetime | None = None,
               speaker: str | None = None) -> list[CanonicalSpan]:
    """Split on blank lines, keeping exact offsets. Very long paragraphs are cut at line boundaries."""
    spans = []
    for match in re.finditer(r"\S(?:.*?\S)?(?=\n\s*\n|\s*\Z)", text, flags=re.S):
        start = match.start()
        block = match.group()
        while block:
            cut = len(block) if len(block) <= PARAGRAPH_LIMIT else (block.rfind("\n", 0, PARAGRAPH_LIMIT) + 1
                                                                    or PARAGRAPH_LIMIT)
            piece = block[:cut]
            stripped = piece.strip()
            if stripped:
                offset = start + piece.find(stripped)
                spans.append(CanonicalSpan(locator=f"{prefix}paragraph:{len(spans)}", text=stripped, file=file,
                                           start=offset, end=offset + len(stripped), ts=ts, speaker=speaker))
            start += cut
            block = block[cut:]
    return spans


def first_heading(text: str) -> str | None:
    match = re.search(r"^\s*#{1,6}\s+(.+?)\s*#*\s*$", text, flags=re.M)
    return match.group(1).strip() if match else None


FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)


def front_matter(text: str) -> dict[str, str]:
    match = FRONT_MATTER.match(text)
    if not match:
        return {}
    values = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip():
            values[key.strip().lower()] = value.strip().strip("\"'")
    return values


EMPHASIS = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1|(?<![\w`])`([^`\n]+)`(?![\w`])")


def markdown_text(text: str) -> str:
    """Plain text for markdown: drop bold and inline-code markers so quotes match what readers see.

    Span offsets index this extracted text, not the raw file.
    """
    return EMPHASIS.sub(lambda match: match.group(2) if match.group(2) is not None else match.group(3), text)


def parse_markdown(path: Path, rel: str) -> Parsed:
    text = read_text(path)
    meta = front_matter(text)
    # Blank the front matter rather than removing it so span offsets still index the original file.
    body = markdown_text(FRONT_MATTER.sub("", text, count=1))
    return Parsed(title=meta.get("title") or first_heading(text) or path.stem.replace("_", " "),
                  spans=paragraphs(body, rel), created_at=timestamp(meta.get("date") or meta.get("created")),
                  author=meta.get("author"), extra={k: v for k, v in meta.items() if k not in {"title", "author"}})


def parse_docx(path: Path, rel: str) -> Parsed:
    import docx

    document = docx.Document(str(path))
    blocks = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                blocks.append(" | ".join(dict.fromkeys(cells)))
    text = "\n\n".join(blocks)
    core = document.core_properties
    title = core.title or next((p.text.strip() for p in document.paragraphs
                                if p.style is not None and p.style.name.startswith(("Title", "Heading")) and p.text.strip()),
                               None)
    return Parsed(title=title or path.stem.replace("_", " "), spans=paragraphs(text, rel),
                  created_at=timestamp(core.created), author=core.author or None)


def parse_pdf(path: Path, rel: str) -> Parsed:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    spans = []
    for number, page in enumerate(reader.pages, 1):
        for span in paragraphs(page.extract_text() or "", rel, prefix=f"page:{number}/"):
            spans.append(span)
    meta = reader.metadata or {}
    title = str(meta.get("/Title") or "").strip()
    if not title or title.casefold() in PLACEHOLDER_TITLES:
        title = spans[0].text.splitlines()[0].strip() if spans else path.stem.replace("_", " ")
    return Parsed(title=title, spans=spans,
                  created_at=timestamp(_pdf_date(meta.get("/CreationDate"))), author=meta.get("/Author") or None)


PLACEHOLDER_TITLES = {"(anonymous)", "anonymous", "untitled", "document", "microsoft word - document1"}


def _pdf_date(value) -> str | None:
    match = re.match(r"D:(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?", str(value or ""))
    if not match:
        return None
    year, month, day, hour, minute = match.groups()
    return f"{year}-{month}-{day}T{hour or '00'}:{minute or '00'}:00+00:00"


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "br", "div", "li", "tr"}:
            self.parts.append("\n")


def html_text(markup: str) -> str:
    parser = _Text()
    parser.feed(markup)
    return re.sub(r"\n{3,}", "\n\n", "".join(parser.parts)).strip()


def _body(message) -> str:
    part = message.get_body(preferencelist=("plain", "html")) if hasattr(message, "get_body") else None
    if part is None:
        payload = message.get_payload(decode=True) if not message.is_multipart() else None
        return payload.decode(message.get_content_charset() or "utf-8", errors="replace") if payload else ""
    content = part.get_content()
    return html_text(content) if part.get_content_type() == "text/html" else content


def _person(header: str | None) -> str | None:
    if not header:
        return None
    name, address = getaddresses([header])[0]
    return name or address or None


def _messages(messages, rel: str) -> Parsed:
    spans, subject, first_date, author = [], None, None, None
    for index, message in enumerate(messages):
        sent = timestamp(message.get("Date"))
        sender = _person(message.get("From"))
        subject = subject or (message.get("Subject") or "").strip() or None
        if first_date is None or (sent and sent < first_date):
            first_date = sent
        author = author or sender
        native = (message.get("Message-ID") or "").strip("<> ") or str(index)
        for span in paragraphs(_body(message), rel, prefix=f"message:{native}/", ts=sent, speaker=sender):
            spans.append(span)
    participants = sorted({person for message in messages
                           for person in [_person(message.get("From")), *(_person(value) for value in
                                                                          message.get_all("To", []) or [])] if person})
    return Parsed(title=subject or Path(rel).stem, spans=spans, created_at=first_date, author=author,
                  extra={"participants": participants, "messages": len(messages)})


def parse_eml(path: Path, rel: str) -> Parsed:
    return _messages([email.message_from_bytes(path.read_bytes(), policy=policy.default)], rel)


def parse_mbox(path: Path, rel: str) -> Parsed:
    box = mailbox.mbox(str(path), factory=lambda f: email.message_from_binary_file(f, policy=policy.default))
    try:
        messages = sorted(box, key=lambda message: timestamp(message.get("Date"))
                          or datetime.max.replace(tzinfo=timezone.utc))
    finally:
        box.close()
    return _messages(messages, rel)


CUE_TIME = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?")
VOICE = re.compile(r"^<v(?:\.[^ >]+)?\s+([^>]+)>(.*?)(?:</v>)?$", re.S)
SPEAKER = re.compile(r"^(?:\[?(\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?)\]?\s*[-–]?\s*)?([A-Z][\w .'’-]{0,60}?):\s+(.+)$")


def _offset(value: str) -> timedelta:
    match = CUE_TIME.match(value)
    if not match:
        return timedelta()
    hours, minutes, seconds, millis = match.groups()
    return timedelta(hours=int(hours or 0), minutes=int(minutes), seconds=int(seconds),
                     milliseconds=int((millis or "0").ljust(3, "0")))


def _turns(rows: list[tuple[str | None, str, str, int, int]], rel: str, start: datetime | None) -> list[CanonicalSpan]:
    """Merge consecutive lines by the same speaker into one span. rows: (speaker, cue time, text, start, end)."""
    spans: list[CanonicalSpan] = []
    for speaker, cue, text, begin, end in rows:
        if spans and spans[-1].speaker == speaker and len(spans[-1].text) + len(text) < PARAGRAPH_LIMIT:
            last = spans[-1]
            last.text = f"{last.text}\n{text}"
            last.end = end
            continue
        ts = start + _offset(cue) if start and cue else start
        spans.append(CanonicalSpan(locator=f"turn:{len(spans)}" + (f"@{cue}" if cue else ""), text=text, file=rel,
                                   start=begin, end=end, ts=ts, speaker=speaker))
    return spans


VTT_NOTE = re.compile(r"^NOTE\s+(.+?)(?:\s+[-–]\s+(\d{4}-\d{2}-\d{2}(?:[T ][\d:]+)?))?\s*$", re.M)
HEADER = re.compile(r"^(Meeting|Title|Start|Date|Attendees|Participants)\s*:\s*(.*)$", re.I)


def parse_vtt(path: Path, rel: str, start: datetime | None = None) -> Parsed:
    text = read_text(path)
    title = path.stem.replace("_", " ")
    extra = {}
    if note := VTT_NOTE.search(text):
        title = note.group(1).strip()
        start = timestamp(note.group(2)) or start
        extra["noted_start"] = note.group(2)
    rows = []
    for block in re.finditer(r"(?:^|\n\n)(?:[^\n]*\n)?(\S+ --> \S+)[^\n]*\n(.+?)(?=\n\n|\Z)", text, flags=re.S):
        cue = block.group(1).split(" --> ")[0]
        body = block.group(2)
        voice = VOICE.match(body.strip())
        speaker, line = (voice.group(1).strip(), voice.group(2).strip()) if voice else (None, body.strip())
        if speaker is None and (named := SPEAKER.match(line)):
            speaker, line = named.group(2).strip(), named.group(3).strip()
        line = re.sub(r"<[^>]+>", "", line)
        begin = text.find(line, block.start(2)) if line else -1
        if line:
            rows.append((speaker, cue, line, max(begin, 0), max(begin, 0) + len(line)))
    return Parsed(title=title, spans=_turns(rows, rel, start), created_at=start, extra=extra)


def parse_transcript(path: Path, rel: str, start: datetime | None = None) -> Parsed:
    """Plain transcripts: optional `Meeting:`/`Start:`/`Attendees:` header lines, then `[hh:mm:ss] Name: text`."""
    text = read_text(path)
    rows = []
    position = 0
    title = path.stem.replace("_", " ")
    extra: dict = {}
    in_header = True
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        begin = position + line.find(stripped) if stripped else position
        position += len(line)
        if not stripped:
            in_header = in_header and not rows and not extra
            continue
        if in_header and (header := HEADER.match(stripped)):
            key, value = header.group(1).casefold(), header.group(2).strip()
            if key in {"meeting", "title"}:
                title = value or title
            elif key in {"start", "date"}:
                start = timestamp(value) or start
            else:
                extra["attendees"] = [name.strip() for name in value.split(",") if name.strip()]
            continue
        in_header = False
        if named := SPEAKER.match(stripped):
            cue, speaker, said = named.groups()
            rows.append((speaker.strip(), cue or "", said.strip(), begin + stripped.find(said), begin + len(stripped)))
        elif rows:
            speaker, cue, said, first, _ = rows[-1]
            rows[-1] = (speaker, cue, f"{said}\n{stripped}", first, begin + len(stripped))
        else:
            rows.append((None, "", stripped, begin, begin + len(stripped)))
    spans = _turns(rows, rel, start)
    # Merged turns must still be exact substrings of the file for citation offsets.
    for span in spans:
        if text[span.start:span.end] != span.text:
            span.text = text[span.start:span.end]
    return Parsed(title=title, spans=spans, created_at=start, extra=extra)


def slack_text(text: str, users: dict[str, str]) -> str:
    text = re.sub(r"<@([A-Z0-9]+)(?:\|[^>]+)?>", lambda m: "@" + users.get(m.group(1), m.group(1)), text or "")
    text = re.sub(r"<#[A-Z0-9]+\|([^>]+)>", r"#\1", text)
    text = re.sub(r"<(https?://[^>|]+)\|([^>]+)>", r"\2 (\1)", text)
    text = re.sub(r"<(https?://[^>]+)>", r"\1", text)
    return text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")


def slack_user_names(root: Path) -> dict[str, str]:
    path = root / "users.json"
    if not path.is_file():
        return {}
    names = {}
    for user in json.loads(read_text(path)):
        profile = user.get("profile") or {}
        names[user["id"]] = (profile.get("real_name") or user.get("real_name") or profile.get("display_name")
                             or user.get("name") or user["id"])
    return names


def slack_message_span(message: dict, rel: str, users: dict[str, str]) -> CanonicalSpan | None:
    text = slack_text(message.get("text", ""), users).strip()
    files = [item.get("title") or item.get("name") for item in message.get("files", []) if isinstance(item, dict)]
    if files:
        text = "\n".join(filter(None, [text, "Attached: " + ", ".join(filter(None, files))]))
    if not text:
        return None
    speaker = (message.get("user_profile") or {}).get("real_name") or users.get(message.get("user", ""), None) \
        or message.get("username") or message.get("user")
    return CanonicalSpan(locator=f"message:{message.get('ts')}", text=text, file=rel, ts=timestamp(message.get("ts")),
                         speaker=speaker)


def _record_text(record: dict, skip: set[str] = frozenset()) -> str:
    lines = []
    for key, value in record.items():
        if key in skip or value in (None, "", [], {}):
            continue
        if isinstance(value, dict | list):
            value = json.dumps(value, ensure_ascii=False, default=str)
        lines.append(f"{key}: {value}")
    return "\n".join(lines)


def issue_key(issue: dict) -> str:
    return str(issue.get("key") or issue.get("number") or issue.get("id"))


def parse_github_issue(issue: dict, rel: str) -> Parsed:
    number = issue.get("key") or issue.get("number") or issue.get("id")
    label = f"#{number}" if str(number).isdigit() else str(number)
    author = (issue.get("user") or {}).get("login") if isinstance(issue.get("user"), dict) else issue.get("user")
    created = timestamp(issue.get("created_at"))
    labels = [label.get("name") if isinstance(label, dict) else label for label in issue.get("labels", [])]
    header = "\n".join(filter(None, [
        f"{label} {issue.get('title', '')}".strip(), f"State: {issue.get('state')}" if issue.get("state") else None,
        f"Labels: {', '.join(filter(None, labels))}" if labels else None,
    ]))
    spans = [CanonicalSpan(locator=f"issue:{number}/header", text=header, file=rel, ts=created, speaker=author)]
    spans += paragraphs(issue.get("body") or "", rel, prefix=f"issue:{number}/body/", ts=created, speaker=author)
    comments = issue.get("comments") if isinstance(issue.get("comments"), list) else []
    for index, comment in enumerate(comments):
        who = (comment.get("user") or {}).get("login") if isinstance(comment.get("user"), dict) else comment.get("user")
        spans += paragraphs(comment.get("body") or "", rel, prefix=f"issue:{number}/comment:{index}/",
                            ts=timestamp(comment.get("created_at")), speaker=who or comment.get("author"))
    return Parsed(title=f"{label} {issue.get('title', '')}".strip(), spans=spans, created_at=created, author=author,
                  extra={"labels": labels, "state": issue.get("state"), "closed_at": issue.get("closed_at")})


def read_csv(path: Path) -> list[dict[str, str]]:
    """Rows as dicts. Repeated headers, such as Jira's Comment columns, become `Comment`, `Comment#2`, ..."""
    reader = csv.reader(io.StringIO(read_text(path)))
    try:
        header = next(reader)
    except StopIteration:
        return []
    seen: dict[str, int] = {}
    keys = []
    for name in header:
        name = name.strip()
        seen[name] = seen.get(name, 0) + 1
        keys.append(name if seen[name] == 1 else f"{name}#{seen[name]}")
    return [dict(zip(keys, row, strict=False)) for row in reader if any(cell.strip() for cell in row)]


def _pick(row: dict, *names: str) -> str | None:
    lowered = {key.casefold(): value for key, value in row.items()}
    for name in names:
        value = lowered.get(name.casefold())
        if value not in (None, ""):
            return value.strip()
    return None


JIRA_INLINE = re.compile(r"^([^\n()]+?)\s+\(([^)]+)\):\s*(.+)$", re.S)


def parse_jira_row(row: dict, rel: str, index: int) -> Parsed:
    key = _pick(row, "Issue key", "Key", "issue_key") or f"row-{index}"
    summary = _pick(row, "Summary", "Title") or key
    created = timestamp(_pick(row, "Created", "created_at"))
    reporter = _pick(row, "Reporter", "Creator", "reporter")
    fields = {k: v for k, v in row.items() if not k.startswith("Comment") and k not in {"Description", "description"}}
    spans = [CanonicalSpan(locator=f"row:{index}/fields", text=_record_text(fields), file=rel, ts=created,
                           speaker=reporter)]
    spans += paragraphs(_pick(row, "Description", "description") or "", rel, prefix=f"row:{index}/description/",
                        ts=created, speaker=reporter)
    number = 0
    for column in sorted((k for k in row if k.startswith("Comment") and row[k].strip()),
                         key=lambda k: int(k.partition("#")[2] or 1)):
        # Jira exports use either one column per comment ("date;author;body") or one column of comments
        # separated by "---" lines ("author (date): body").
        for comment in re.split(r"\n-{3,}\n", row[column]):
            if match := JIRA_INLINE.match(comment.strip()):
                who, when, body = match.groups()
            else:
                when, _, rest = comment.partition(";")
                who, _, body = rest.partition(";")
                if not body:
                    when, who, body = None, None, comment
            spans += paragraphs(body, rel, prefix=f"row:{index}/comment:{number}/", ts=timestamp(when),
                                speaker=who.strip() if who else None)
            number += 1
    return Parsed(title=f"{key}: {summary}", spans=spans, created_at=created, author=reporter,
                  extra={"key": key, "status": _pick(row, "Status")})


def parse_record(record: dict, rel: str, locator: str, title: str | None = None) -> Parsed:
    """Structured records (HR rows, Mongo documents, unknown JSON) stay readable as key: value text."""
    created = timestamp(_pick({k: v for k, v in record.items() if isinstance(v, str)},
                              "created_at", "createdAt", "date", "timestamp", "start_date", "updated_at"))
    return Parsed(title=title or locator, created_at=created,
                  spans=[CanonicalSpan(locator=locator, text=_record_text(record), file=rel, ts=created)])


def extended_json(value):
    """Convert MongoDB Extended JSON wrappers ($oid, $date, $numberLong, ...) to plain values."""
    if isinstance(value, list):
        return [extended_json(item) for item in value]
    if not isinstance(value, dict):
        return value
    if len(value) == 1:
        (key, inner), = value.items()
        if key == "$oid":
            return inner
        if key == "$date":
            inner = inner.get("$numberLong") if isinstance(inner, dict) else inner
            parsed = timestamp(int(inner) if isinstance(inner, str) and inner.lstrip("-").isdigit() else inner)
            return parsed.isoformat() if parsed else inner
        if key in {"$numberLong", "$numberInt", "$numberDecimal", "$numberDouble"}:
            return float(inner) if key in {"$numberDecimal", "$numberDouble"} else int(inner)
    return {key: extended_json(inner) for key, inner in value.items()}
