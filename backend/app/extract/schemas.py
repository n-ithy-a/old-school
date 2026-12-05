from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Citation(StrictModel):
    span_id: str
    quote: str = Field(min_length=1)


class Record(StrictModel):
    ref: str = Field(min_length=1)
    title: str = Field(min_length=1)
    citations: list[Citation] = Field(min_length=1)


class Decision(Record):
    statement: str
    decision_type: str | None = None
    decided_at: str | None = None
    decided_by: list[str] = Field(default_factory=list)
    options_considered: list[str] = Field(default_factory=list)
    chosen_option: str | None = None
    rationale: str | None = None
    review_triggers: list[str] = Field(default_factory=list)
    documentation_level: str | None = None


class Predicate(StrictModel):
    subject: str
    metric: str
    operator: Literal["<", "<=", "=", ">=", ">", "!="]
    value: str | float
    unit: str | None = None


class Assumption(Record):
    statement: str
    type: Literal["cost", "capacity", "performance", "capability", "regulatory", "market", "timeline", "people", "demand", "other"]
    predicate: Predicate | None = None
    stated_explicitly: bool
    criticality: Literal["load_bearing", "supporting", "minor"]
    decision_refs: list[str] = Field(default_factory=list)
    depends_on_refs: list[str] = Field(default_factory=list)


class Signature(StrictModel):
    component_class: str | None = None
    failure_mode: str | None = None
    resource: str | None = None
    trigger_class: str | None = None


class Problem(Record):
    symptoms: list[str] = Field(default_factory=list)
    trigger_conditions: list[str] = Field(default_factory=list)
    root_cause: str | None = None
    fix: str | None = None
    fix_status: Literal["documented", "proposed", "unknown"]
    system_names: list[str] = Field(default_factory=list)
    team: str | None = None
    signature: Signature


class Commitment(Record):
    promiser: str
    promisees: list[str] = Field(default_factory=list)
    statement: str
    due: str | None = None
    strength: Literal["explicit", "tentative"]


class Position(StrictModel):
    person: str
    position: str


class Conflict(Record):
    topic: str
    positions: list[Position] = Field(default_factory=list)
    status: str | None = None


class Event(Record):
    type: str
    date: str | None = None
    description: str
    entities: list[str] = Field(default_factory=list)


class Term(StrictModel):
    term: str = Field(min_length=1)
    normalized_concept: str = Field(min_length=1)
    team: str | None = None
    citations: list[Citation] = Field(min_length=1)


class Extraction(StrictModel):
    decisions: list[Decision]
    assumptions: list[Assumption]
    problems: list[Problem]
    commitments: list[Commitment]
    conflicts: list[Conflict]
    events: list[Event]
    glossary: list[Term]


class LinkDecision(StrictModel):
    verdict: Literal["same", "updates", "different"]
    candidate_id: str | None = None
