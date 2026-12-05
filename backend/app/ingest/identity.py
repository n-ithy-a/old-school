from collections import defaultdict
from email.utils import parseaddr

from app.connectors.base import CanonicalArtifact


def identities(artifacts: list[CanonicalArtifact], directory: list[dict]) -> dict[str, dict[str, set[str]]]:
    people = defaultdict(lambda: {"names": set(), "handles": set()})
    for row in directory:
        profile = row.get("profile") if isinstance(row.get("profile"), dict) else {}
        _, address = parseaddr(str(profile.get("email") or row.get("email") or row.get("work_email") or ""))
        if "@" not in address:
            continue
        person = people[address.casefold()]
        for value in (profile.get("real_name"), profile.get("display_name"), row.get("display_name"), row.get("full_name"), row.get("name")):
            if isinstance(value, str) and value.strip():
                person["names"].add(value.strip())
        for value in (row.get("id") if profile else None, row.get("handle"), row.get("slack_handle")):
            if isinstance(value, str) and value.strip():
                person["handles"].add(value.strip().lstrip("@").casefold())
    for artifact in artifacts:
        if artifact.acl.visibility not in {"public", "internal"} or artifact.acl.groups:
            continue
        authors = [artifact.author, *artifact.participants, *(span.speaker for span in artifact.spans)]
        for author in authors:
            name, address = parseaddr(author or "")
            if "@" in address and not address.startswith("@"):
                person = people[address.casefold()]
                if name:
                    person["names"].add(name)
    return dict(people)
