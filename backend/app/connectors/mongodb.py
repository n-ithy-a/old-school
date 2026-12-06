"""Map approved MongoDB fields into Echo's canonical evidence."""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import re
from typing import Literal

from bson import json_util
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
import yaml

from app.connectors.base import Acl, ArtifactType, CanonicalArtifact, CanonicalSpan
from app.ingest.parse import timestamp


PATH = re.compile(r"^[^.$\x00\r\n]+(?:\.[^.$\x00\r\n]+)*$")
PLACEHOLDER = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")


class Author(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str
    resolve: Literal["identity"] = "identity"


class Access(Acl):
    model_config = ConfigDict(extra="forbid")
    visibility_field: str | None = None
    groups_field: str | None = None


class Incremental(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["change_stream"] = "change_stream"
    fallback_cursor: str | None = None


class Mapping(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    connector: Literal["mongodb"] = "mongodb"
    stream: str = Field(max_length=200)
    artifact_type: ArtifactType = "db_record"
    identity: str = Field("_id", alias="id")
    created_at: str | None = None
    author: str | Author | None = None
    title: str | None = None
    participants: str | None = None
    body_template: str = Field(min_length=1, max_length=4000)
    acl: Access = Field(default_factory=Access)
    incremental: Incremental = Field(default_factory=Incremental)

    @field_validator("stream")
    @classmethod
    def namespace(cls, value):
        database, dot, collection = value.partition(".")
        if not dot or not re.fullmatch(r"[\w-]+", database) or database in {"admin", "local", "config"}:
            raise ValueError("use an application database and collection, such as ops.incidents")
        if not collection or collection.startswith("system.") or not re.fullmatch(r"[\w.-]+", collection):
            raise ValueError("invalid collection name")
        return value

    @field_validator("body_template")
    @classmethod
    def placeholders(cls, value):
        fields = PLACEHOLDER.findall(value)
        remainder = PLACEHOLDER.sub("", value)
        if not fields or "{{" in remainder or "}}" in remainder or not all(PATH.fullmatch(key) for key in fields):
            raise ValueError("include valid {{field.path}} placeholders for the evidence body")
        return value

    @model_validator(mode="after")
    def validate_paths(self):
        if any(path and not PATH.fullmatch(path) for path in self.paths()):
            raise ValueError("field mappings must be dotted field paths")
        return self

    def paths(self):
        return [
            self.identity, self.created_at, self.author.field if isinstance(self.author, Author) else self.author,
            self.title, self.participants, self.acl.visibility_field, self.acl.groups_field,
            *PLACEHOLDER.findall(self.body_template),
        ]

    @classmethod
    def from_yaml(cls, value):
        return cls.model_validate(yaml.safe_load(value))

    def to_yaml(self):
        return yaml.safe_dump(self.model_dump(mode="json", by_alias=True, exclude_none=True), sort_keys=False)


def value_at(document, path):
    value = document
    for part in path.split(".") if path else ():
        value = value.get(part) if isinstance(value, dict) else None
    return value if path else None


def text(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else json_util.dumps(value, ensure_ascii=False)


def document_key(value):
    encoded = json_util.dumps(value, json_options=json_util.CANONICAL_JSON_OPTIONS, separators=(",", ":"))
    return sha256(encoded.encode()).hexdigest()


def _acl(document, mapping):
    access = mapping.acl
    visibility = value_at(document, access.visibility_field) if access.visibility_field else access.visibility
    groups = value_at(document, access.groups_field) if access.groups_field else access.groups
    if isinstance(groups, str):
        groups = [groups]
    if (visibility not in ("public", "internal", "restricted", "private")
            or not isinstance(groups, list) or any(not isinstance(group, str) or not group.strip() for group in groups)):
        return Acl(visibility="private")
    return Acl(visibility=visibility, groups=sorted(set(groups)))


def map_record(mapping: Mapping, document: dict) -> CanonicalArtifact:
    key = document_key(document["_id"])
    title = text(value_at(document, mapping.title)).strip() or f"{mapping.stream} record {text(value_at(document, mapping.identity))[:120]}".strip()
    body = PLACEHOLDER.sub(lambda match: text(value_at(document, match[1])), mapping.body_template).strip()
    date = value_at(document, mapping.created_at)
    date = (date if date.tzinfo else date.replace(tzinfo=timezone.utc)) if isinstance(date, datetime) else timestamp(date)
    author = value_at(document, mapping.author.field if isinstance(mapping.author, Author) else mapping.author)
    people = value_at(document, mapping.participants)
    if isinstance(people, str):
        people = [people]
    location = f"mongodb/{mapping.stream}"
    return CanonicalArtifact(type=mapping.artifact_type, source_system="mongodb", native_id=key,
                             native_location=[location], title=title, created_at=date,
                             manifest_id=None, author=author if isinstance(author, str) else None,
                             acl=_acl(document, mapping),
                             participants=[item for item in people if isinstance(item, str)] if isinstance(people, list) else [],
                             spans=[CanonicalSpan(locator=f"record:{key}", file=location, text=body, ts=date)] if body else [])


def suggest(stream, samples):
    """Propose fields from schema shape only; document values stay on the server."""
    types = {}

    def visit(data, prefix="", depth=0):
        for key, value in data.items():
            path = prefix + key
            if not PATH.fullmatch(path) or value is None:
                continue
            if isinstance(value, dict) and depth < 3:
                visit(value, path + ".", depth + 1)
            else:
                types.setdefault(path, Counter())[type(value).__name__] += 1

    for sample in samples:
        visit(sample)

    def choose(names, predicate):
        return next((path for name in names for path in sorted(types, key=lambda p: (-sum(types[p].values()), p))
                     if path.rsplit(".", 1)[-1].replace("_", "").lower() == name and predicate(types[path])), None)

    string = lambda kinds: "str" in kinds
    all_strings = sorted(path for path, kinds in types.items() if string(kinds) and path != "_id"
                         and not any(secret in path.casefold() for secret in ("password", "token", "secret", "credential")))
    title = choose(("title", "summary", "subject", "name"), string)
    body = [path for name in ("description", "body", "details", "symptoms", "resolution", "notes", "text", "outcome")
            if (path := choose((name,), string))]
    fields = list(dict.fromkeys([*([title] if title else []), *body])) or all_strings[:5] or ["_id"]
    mapping = Mapping(stream=stream, title=title, body_template="\n".join(f"{key}: {{{{{key}}}}}" for key in fields),
                      created_at=choose(("createdat", "openedat", "timestamp", "date", "created"),
                                        lambda kinds: "datetime" in kinds or "str" in kinds),
                      author=choose(("email", "reporter", "author", "owner"), string),
                      participants=choose(("participants", "attendees"), lambda kinds: "list" in kinds),
                      acl=Access(visibility_field=choose(("visibility",), string),
                                 groups_field=choose(("groups", "allowedgroups"), lambda kinds: "list" in kinds)))
    return {"yaml": mapping.to_yaml(), "fields": {path: dict(kinds) for path, kinds in sorted(types.items())},
            "sampled": len(samples)}
