"""Timestamp parsing shared by ingest, extraction and retrieval."""
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime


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
        return datetime.fromtimestamp(seconds, timezone.utc)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            return timestamp(float(text)) if text.replace(".", "", 1).isdigit() else _parse_text(text)
        except (ValueError, OverflowError):
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _parse_text(text: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            for pattern in ("%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M", "%m/%d/%Y", "%d %b %Y", "%b %d, %Y",
                            "%Y/%m/%d %H:%M:%S", "%d/%b/%y %I:%M %p"):
                try:
                    parsed = datetime.strptime(text, pattern)
                    break
                except ValueError:
                    continue
            else:
                return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
