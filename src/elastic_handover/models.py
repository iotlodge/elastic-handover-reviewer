"""Pydantic contracts shared by ingestion, retrieval, policy, graph, API and evaluation.

Field names mirror the strict Elasticsearch mappings in schemas/elasticsearch/; a unit test keeps
them aligned. Every record type that can hold engagement content carries the full access scope.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

POLICY_ID = "readiness-policy"
POLICY_VERSION = "1"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Versioned(Strict):
    """Record whose `version_id` is derived; a stored copy round-trips without tripping extra=forbid."""

    @model_validator(mode="before")
    @classmethod
    def _drop_derived(cls, data: object) -> object:
        if isinstance(data, dict) and "version_id" in data:
            data = dict(data)
            data.pop("version_id")
        return data


def sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- enums


class Role(StrEnum):
    consultant = "consultant"
    delivery_lead = "delivery_lead"
    knowledge_curator = "knowledge_curator"
    maintainer = "maintainer"


class EvidenceType(StrEnum):
    scope_agreement = "scope_agreement"
    acceptance_criteria = "acceptance_criteria"
    deployment_summary = "deployment_summary"
    configuration_inventory = "configuration_inventory"
    test_result = "test_result"
    operational_runbook = "operational_runbook"
    known_issues = "known_issues"
    knowledge_transfer = "knowledge_transfer"
    support_owner = "support_owner"
    acceptance_record = "acceptance_record"
    note = "note"
    resolution = "resolution"


class Authority(StrEnum):
    authoritative = "authoritative"
    informal = "informal"


class ArtifactStatus(StrEnum):
    current = "current"
    superseded = "superseded"
    revoked = "revoked"


class Availability(StrEnum):
    available = "available"
    unavailable = "unavailable"


class CriterionStatus(StrEnum):
    satisfied = "satisfied"
    unsatisfied = "unsatisfied"
    unknown = "unknown"
    conflicting = "conflicting"


class Readiness(StrEnum):
    ready = "ready"
    not_ready = "not_ready"
    insufficient_evidence = "insufficient_evidence"


class Lifecycle(StrEnum):
    draft = "draft"
    changes_requested = "changes_requested"
    rejected = "rejected"
    awaiting_approval = "awaiting_approval"
    approved = "approved"
    invalidated = "invalidated"
    exported = "exported"


class ClaimKind(StrEnum):
    observation = "observation"
    inference = "inference"
    recommendation = "recommendation"


class KnowledgeStatus(StrEnum):
    candidate = "candidate"
    approved = "approved"
    revoked = "revoked"


# --------------------------------------------------------------------------- identity & scope


class Scope(Strict):
    """Access scope of one engagement. Built only from authenticated server-side state."""

    team_id: str
    customer_id: str
    engagement_id: str


class User(Strict):
    user_id: str
    display_name: str
    roles: list[Role]
    team_id: str
    customer_ids: list[str]
    synthetic: Literal[True] = True


# --------------------------------------------------------------------------- evidence


class Fact(Strict):
    """One typed structured fact on an artifact; exactly one value field is set."""

    key: str
    keyword: str | None = None
    number: float | None = None
    boolean: bool | None = None
    date: datetime | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        set_fields = [f for f in ("keyword", "number", "boolean", "date") if getattr(self, f) is not None]
        if len(set_fields) != 1:
            raise ValueError(f"fact {self.key!r} must set exactly one value, got {set_fields}")
        return self

    @property
    def value(self) -> str | float | bool | datetime:
        for f in ("keyword", "number", "boolean", "date"):
            v = getattr(self, f)
            if v is not None:
                return v
        raise AssertionError("unreachable")


class Section(Strict):
    section_id: str
    heading: str
    start: int = Field(ge=0)
    end: int = Field(ge=0)


class Artifact(Versioned):
    artifact_id: str
    version: int = Field(ge=1)
    team_id: str
    customer_id: str
    engagement_id: str
    evidence_type: EvidenceType
    authority: Authority
    title: str
    content_format: Literal["markdown", "json", "text"]
    content: str | None
    content_hash: str | None
    availability: Availability = Availability.available
    status: ArtifactStatus = ArtifactStatus.current
    supersedes: str | None = None
    effective_at: datetime
    recorded_at: datetime
    author_id: str
    source_system: str
    sections: list[Section] = []
    facts: list[Fact] = []
    synthetic: Literal[True] = True

    @computed_field
    @property
    def version_id(self) -> str:
        return f"{self.artifact_id}@{self.version}"

    @model_validator(mode="after")
    def _content_integrity(self) -> Self:
        if self.availability is Availability.unavailable:
            if self.content is not None:
                raise ValueError(f"{self.version_id}: unavailable artifact must not carry content")
            return self
        if self.content is None or self.content_hash is None:
            raise ValueError(f"{self.version_id}: available artifact needs content and content_hash")
        if sha256_text(self.content) != self.content_hash:
            raise ValueError(f"{self.version_id}: content_hash does not match content")
        for s in self.sections:
            if not (s.start < s.end <= len(self.content)):
                raise ValueError(f"{self.version_id}: section {s.section_id} span out of range")
        keys = [f.key for f in self.facts]
        if len(keys) != len(set(keys)):
            raise ValueError(f"{self.version_id}: duplicate fact keys")
        return self

    @property
    def scope(self) -> Scope:
        return Scope(team_id=self.team_id, customer_id=self.customer_id, engagement_id=self.engagement_id)

    def fact_map(self) -> dict[str, Fact]:
        return {f.key: f for f in self.facts}


# --------------------------------------------------------------------------- criteria & policy


PredicateOp = Literal["eq", "ne", "gt", "gte", "lt", "lte", "in", "exists", "is_true", "is_false"]


class Predicate(Strict):
    fact: str
    op: PredicateOp
    value: str | float | bool | list[str] | None = None

    @model_validator(mode="after")
    def _value_shape(self) -> Self:
        if self.op in ("exists", "is_true", "is_false"):
            if self.value is not None:
                raise ValueError(f"op {self.op} takes no value")
        elif self.op == "in":
            if not isinstance(self.value, list):
                raise ValueError("op in requires a list value")
        elif self.value is None or isinstance(self.value, list):
            raise ValueError(f"op {self.op} requires a scalar value")
        return self


class EvidenceRequirement(Strict):
    evidence_type: EvidenceType
    min_count: int = Field(default=1, ge=1)
    authority: Authority | None = Authority.authoritative
    quantifier: Literal["all", "any"] = "all"
    predicates: list[Predicate] = []
    freshness_days: int | None = Field(default=None, ge=1)
    conflict_key: str | None = None


class Criterion(Strict):
    criterion_id: str
    requirement_set_id: str
    requirement_version: int = Field(ge=1)
    team_id: str
    customer_id: str
    engagement_id: str
    title: str
    description: str
    mandatory: bool
    requirements: list[EvidenceRequirement] = Field(min_length=1)
    synthetic: Literal[True] = True


class Engagement(Strict):
    engagement_id: str
    team_id: str
    customer_id: str
    name: str
    summary: str
    consultant_id: str
    delivery_lead_id: str
    support_owner_id: str | None = None
    requirement_set_id: str
    requirement_version: int = Field(ge=1)
    policy_id: str = POLICY_ID
    policy_version: str = POLICY_VERSION
    template_id: str
    template_version: int = Field(ge=1)
    started_at: datetime
    synthetic: Literal[True] = True

    @property
    def scope(self) -> Scope:
        return Scope(team_id=self.team_id, customer_id=self.customer_id, engagement_id=self.engagement_id)


class Knowledge(Versioned):
    """Curator-approved reusable team guidance. Customer-agnostic by construction."""

    knowledge_id: str
    version: int = Field(ge=1)
    team_id: str
    title: str
    content: str
    content_hash: str
    tags: list[str] = []
    status: KnowledgeStatus
    derived_from: str
    approved_by: str | None = None
    approved_at: datetime | None = None
    review_at: datetime | None = None
    expires_at: datetime | None = None
    synthetic: Literal[True] = True

    @computed_field
    @property
    def version_id(self) -> str:
        return f"{self.knowledge_id}@{self.version}"

    @model_validator(mode="after")
    def _integrity(self) -> Self:
        if sha256_text(self.content) != self.content_hash:
            raise ValueError(f"{self.version_id}: content_hash does not match content")
        if self.status is KnowledgeStatus.approved and not (self.approved_by and self.approved_at):
            raise ValueError(f"{self.version_id}: approved knowledge needs approved_by and approved_at")
        return self


# --------------------------------------------------------------------------- assessment outputs


class SourceRef(Strict):
    artifact_id: str
    version: int
    content_hash: str
    section_id: str | None = None
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    excerpt: str


class Claim(Strict):
    claim_id: str
    kind: ClaimKind
    text: str
    source_refs: list[SourceRef] = []
    supports: list[str] = []  # for recommendations: claim_ids of supporting observations
    disputed: bool = False  # independent critic doubts it; kept for the reviewer to judge (D30)
    dispute_reason: str | None = None


class CriterionAssessment(Strict):
    criterion_id: str
    mandatory: bool
    status: CriterionStatus
    claims: list[Claim] = []
    contradictions: list[str] = []
    missing_evidence: list[str] = []
    recommended_next_action: str | None = None
    responsible_owner: str | None = None
