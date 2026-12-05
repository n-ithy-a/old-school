"""Source-neutral evidence shapes that connectors produce and the ingest service stores."""
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator


class Acl(BaseModel):
    """Who may read a piece of evidence.

    Public and internal evidence with no groups is readable by every workspace member. Evidence with groups is
    readable by viewers who share at least one group. Restricted evidence with no groups is readable by nobody,
    which is the default for records that declare no ACL. `WorkspaceRetrieval._sql_filters` applies the same rule.
    """

    model_config = ConfigDict(extra="ignore")

    visibility: Literal["public", "internal", "restricted"] = "restricted"
    groups: list[str] = Field(default_factory=list)

    @field_validator("groups")
    @classmethod
    def _unique_sorted(cls, groups: list[str]) -> list[str]:
        return sorted({group.strip() for group in groups if group and group.strip()})

    def allows(self, groups: set[str] | frozenset[str] | list[str] = frozenset(), member: bool = False) -> bool:
        if set(self.groups) & set(groups):
            return True
        if self.groups:
            return False
        return self.visibility == "public" or (member and self.visibility == "internal")


class CanonicalSpan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locator: str
    text: str
    file: str
    start: int = 0
    end: int | None = None
    ts: AwareDatetime | None = None
    speaker: str | None = None


class CanonicalArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    native_id: str
    native_location: list[str]
    source_system: str
    title: str
    type: str
    created_at: AwareDatetime | None = None
    author: str | None = None
    acl: Acl = Field(default_factory=Acl)
    spans: list[CanonicalSpan]
    extra: dict = Field(default_factory=dict)


class CanonicalPerson(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    name: str
    email: str | None = None
    team: str | None = None
    title: str | None = None
    aliases: list[str] = Field(default_factory=list)


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
