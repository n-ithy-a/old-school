from collections import defaultdict
from pathlib import PurePosixPath

from app.connectors.base import CanonicalSpan
from app.ingest.parse import timestamp


def slack_threads(records: list[dict], file: str) -> dict[str, list[CanonicalSpan]]:
    channel = PurePosixPath(file).parent.name
    threads = defaultdict(list)
    for row in records:
        ts = row.get("ts")
        if not isinstance(ts, str) or not isinstance(row.get("text"), str) or not row["text"].strip():
            continue
        root = str(row.get("thread_ts") or ts)
        threads[root].append(CanonicalSpan(
            locator=f"{channel}:message:{ts}",
            text=row["text"],
            ts=timestamp(ts),
            speaker=row.get("user") or row.get("username"),
            file=file,
        ))
    return dict(threads)
