from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ArtifactType = Literal["email", "chat", "meeting", "document", "ticket", "db_record", "hr", "other"]


class Acl(BaseModel):
    visibility: Literal["public", "internal", "restricted", "private"] = "restricted"
    groups: list[str] = Field(default_factory=list)

    def allows(self, *, groups: set[str], member: bool) -> bool:
        if self.visibility == "public" and not self.groups:
            return True
        if not member:
            return False
        if self.visibility == "internal" and not self.groups:
            return True
        if self.visibility == "private":
            return False
        return bool(groups.intersection(self.groups))


class CanonicalSpan(BaseModel):
    locator: str
    text: str
    ts: datetime | None = None
    speaker: str | None = None
    file: str


class CanonicalArtifact(BaseModel):
    type: ArtifactType
    title: str
    created_at: datetime | None = None
    author: str | None = None
    participants: list[str] = Field(default_factory=list)
    acl: Acl = Field(default_factory=Acl)
    spans: list[CanonicalSpan] = Field(default_factory=list)
    source_system: str
    native_id: str
    manifest_id: str | None = None
    native_location: list[str]
