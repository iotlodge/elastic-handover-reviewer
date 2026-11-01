"""Model-facing assessment contract, evidence packet rendering and citation resolution.

The model returns `ModelAssessment` (structured output). Citations are model-supplied
(version_id, excerpt) pairs; `resolve_citations` turns them into immutable `SourceRef`s by exact
substring match inside the frozen, scope-checked manifest. Anything that does not resolve is
recorded as an invalid citation, never repaired silently.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from elastic_handover.config import ROOT
from elastic_handover.models import (
    Artifact,
    Availability,
    Claim,
    Criterion,
    CriterionAssessment,
    Engagement,
    SourceRef,
)

PROMPTS_DIR = ROOT / "prompts"
MAX_EXCERPT = 300
UNAVAILABLE = "[CONTENT UNAVAILABLE: source system did not return this document]"


# --------------------------------------------------------------------------- prompt versions


@dataclass(frozen=True)
class Prompt:
    name: str
    text: str

    @property
    def version(self) -> str:
        return f"{self.name}@sha256:{hashlib.sha256(self.text.encode()).hexdigest()[:12]}"


def load_prompt(name: str) -> Prompt:
    return Prompt(name=name, text=(PROMPTS_DIR / f"{name}.md").read_text())


# --------------------------------------------------------------------------- output contract
# All fields required, no defaults: compatible with both providers' strict structured outputs.


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModelSourceRef(_Out):
    version_id: str
    excerpt: str


class ModelClaim(_Out):
    claim_id: str
    kind: Literal["observation", "inference", "recommendation"]
    text: str
    source_refs: list[ModelSourceRef]
    supports: list[str]


class ModelCriterion(_Out):
    criterion_id: str
    status: Literal["satisfied", "unsatisfied", "unknown", "conflicting"]
    claims: list[ModelClaim]
    contradictions: list[str]
    missing_evidence: list[str]
    recommended_next_action: str | None
    responsible_owner: str | None


class ModelAssessment(_Out):
    readiness: Literal["ready", "not_ready", "insufficient_evidence"]
    summary: str
    criteria: list[ModelCriterion]


def output_hash(output: BaseModel) -> str:
    canonical = json.dumps(output.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


# --------------------------------------------------------------------------- evidence packet


def _criterion_block(c: Criterion) -> dict:
    return {
        "criterion_id": c.criterion_id,
        "title": c.title,
        "mandatory": c.mandatory,
        "description": c.description,
        "requirements": [r.model_dump(mode="json", exclude_none=True) for r in c.requirements],
    }


def _document_block(a: Artifact) -> str:
    facts = {f.key: (f.value.isoformat() if isinstance(f.value, datetime) else f.value) for f in a.facts}
    attrs = (
        f'version_id="{a.version_id}" evidence_type="{a.evidence_type.value}" authority="{a.authority.value}" '
        f'status="{a.status.value}" availability="{a.availability.value}" '
        f'effective_at="{a.effective_at.isoformat()}" title="{a.title}"'
    )
    body = a.content if a.availability is Availability.available else UNAVAILABLE
    facts_json = json.dumps(facts, sort_keys=True)
    return f"<document {attrs}>\n<facts>{facts_json}</facts>\n<content>\n{body}\n</content>\n</document>"


def render_evidence_packet(
    engagement: Engagement, criteria: list[Criterion], artifacts: list[Artifact], now: datetime
) -> str:
    """User-message text. Contains only scope-checked records of one engagement."""
    meta = {
        "engagement_id": engagement.engagement_id,
        "name": engagement.name,
        "summary": engagement.summary,
        "requirement_set_id": engagement.requirement_set_id,
        "requirement_version": engagement.requirement_version,
    }
    crit = [_criterion_block(c) for c in sorted(criteria, key=lambda c: c.criterion_id)]
    docs = "\n\n".join(_document_block(a) for a in sorted(artifacts, key=lambda a: a.version_id))
    return (
        f"Assessment date: {now.isoformat()}\n\n"
        f"<engagement>{json.dumps(meta, sort_keys=True)}</engagement>\n\n"
        f"<requirement_set>{json.dumps(crit, sort_keys=True)}</requirement_set>\n\n"
        f"<evidence>\n{docs}\n</evidence>\n\n"
        "Assess every criterion and return the structured assessment."
    )


# --------------------------------------------------------------------------- citation resolution


@dataclass(frozen=True)
class CitationCheck:
    criterion_id: str
    claim_id: str
    version_id: str
    valid: bool
    reason: str  # ok | unknown_version | content_unavailable | excerpt_not_found | excerpt_too_long | empty_excerpt


def _section_for(a: Artifact, start: int, end: int) -> str | None:
    for s in a.sections:
        if s.start <= start and end <= s.end:
            return s.section_id
    return None


def resolve_ref(ref: ModelSourceRef, by_version: dict[str, Artifact]) -> tuple[SourceRef | None, str]:
    a = by_version.get(ref.version_id)
    if a is None:
        return None, "unknown_version"
    if a.content is None:
        return None, "content_unavailable"
    excerpt = ref.excerpt
    if not excerpt.strip():
        return None, "empty_excerpt"
    if len(excerpt) > MAX_EXCERPT * 2:
        return None, "excerpt_too_long"
    start = a.content.find(excerpt)
    if start < 0:
        return None, "excerpt_not_found"
    end = start + len(excerpt)
    return (
        SourceRef(
            artifact_id=a.artifact_id,
            version=a.version,
            content_hash=a.content_hash or "",
            section_id=_section_for(a, start, end),
            start=start,
            end=end,
            excerpt=excerpt,
        ),
        "ok",
    )


def resolve_citations(
    output: ModelAssessment, artifacts: list[Artifact], criteria: list[Criterion]
) -> tuple[list[CriterionAssessment], list[CitationCheck]]:
    by_version = {a.version_id: a for a in artifacts}
    mandatory = {c.criterion_id: c.mandatory for c in criteria}
    checks: list[CitationCheck] = []
    out: list[CriterionAssessment] = []
    for mc in output.criteria:
        claims = []
        for cl in mc.claims:
            refs = []
            for r in cl.source_refs:
                resolved, reason = resolve_ref(r, by_version)
                checks.append(CitationCheck(mc.criterion_id, cl.claim_id, r.version_id, resolved is not None, reason))
                if resolved is not None:
                    refs.append(resolved)
            claims.append(
                Claim(claim_id=cl.claim_id, kind=cl.kind, text=cl.text, source_refs=refs, supports=cl.supports)
            )
        out.append(
            CriterionAssessment(
                criterion_id=mc.criterion_id,
                mandatory=mandatory.get(mc.criterion_id, False),
                status=mc.status,
                claims=claims,
                contradictions=mc.contradictions,
                missing_evidence=mc.missing_evidence,
                recommended_next_action=mc.recommended_next_action,
                responsible_owner=mc.responsible_owner,
            )
        )
    return out, checks
