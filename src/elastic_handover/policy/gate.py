"""Evidence-completeness gate (PROJECT.md §6, §9, D1, D2).

This is the minimum non-AI check: it computes, from evidence alone, the strongest status each
criterion can have. Model output may describe evidence but can never raise a status above this.

Precedence when combining requirements of one criterion: unsatisfied > conflicting > unknown >
satisfied. An explicit structured failure is definitive; a recent informal note cannot erase it
because informal artifacts never satisfy authoritative requirements.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from elastic_handover.models import (
    Artifact,
    ArtifactStatus,
    Authority,
    Availability,
    Criterion,
    CriterionStatus,
    EvidenceRequirement,
    EvidenceType,
    Readiness,
)
from elastic_handover.policy.predicates import evaluate_predicate

_PRECEDENCE = [
    CriterionStatus.unsatisfied,
    CriterionStatus.conflicting,
    CriterionStatus.unknown,
    CriterionStatus.satisfied,
]


@dataclass
class RequirementResult:
    evidence_type: EvidenceType
    status: CriterionStatus
    used_versions: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)


@dataclass
class CriterionResult:
    criterion_id: str
    mandatory: bool
    status: CriterionStatus
    requirements: list[RequirementResult]

    @property
    def used_versions(self) -> list[str]:
        return sorted({v for r in self.requirements for v in r.used_versions})

    @property
    def reasons(self) -> list[str]:
        return [reason for r in self.requirements for reason in r.reasons]


def _worst(statuses: Iterable[CriterionStatus]) -> CriterionStatus:
    present = set(statuses)
    return next(s for s in _PRECEDENCE if s in present)


def _fresh(a: Artifact, req: EvidenceRequirement, now: datetime) -> bool:
    if a.effective_at > now:
        return False
    if req.freshness_days is None:
        return True
    return a.effective_at >= now - timedelta(days=req.freshness_days)


def _resolution_choice(
    resolutions: list[Artifact],
    req: EvidenceRequirement,
    eligible_ids: set[str],
    resolvers: set[str],
    known_ids: set[str],
) -> str | None:
    """Return the version selected by a valid resolution record, if exactly one applies."""
    choices: set[str] = set()
    for r in resolutions:
        f = r.fact_map()
        if (
            f.get("resolves_type")
            and f["resolves_type"].keyword == req.evidence_type.value
            and f.get("resolves_key")
            and f["resolves_key"].keyword == req.conflict_key
            and f.get("resolved_by")
            and f["resolved_by"].keyword in resolvers
            and r.author_id == f["resolved_by"].keyword  # author is server-assigned at ingestion
            and f.get("supporting_version") is not None
            and f["supporting_version"].keyword in known_ids  # supporting evidence must exist in the manifest
            and f.get("selected_version")
            and f["selected_version"].keyword in eligible_ids
        ):
            choices.add(f["selected_version"].keyword)  # type: ignore[arg-type]
    return choices.pop() if len(choices) == 1 else None


def _evaluate_requirement(
    req: EvidenceRequirement,
    artifacts: list[Artifact],
    now: datetime,
    resolvers: set[str],
) -> RequirementResult:
    of_type = [a for a in artifacts if a.evidence_type is req.evidence_type]
    if req.authority is not None:
        ignored = [a for a in of_type if a.authority is not req.authority]
        of_type = [a for a in of_type if a.authority is req.authority]
    else:
        ignored = []
    result = RequirementResult(req.evidence_type, CriterionStatus.unknown)
    if ignored:
        result.reasons.append(
            f"{len(ignored)} {req.evidence_type.value} artifact(s) ignored: not {req.authority.value}"  # type: ignore[union-attr]
        )

    eligible: list[Artifact] = []
    for a in of_type:
        if a.status is not ArtifactStatus.current:
            result.reasons.append(f"{a.version_id} is {a.status.value}")
        elif a.availability is Availability.unavailable:
            result.reasons.append(f"{a.version_id} source unavailable")
        elif not _fresh(a, req, now):
            result.reasons.append(f"{a.version_id} outside freshness window ({req.freshness_days}d)")
        else:
            eligible.append(a)

    if len(eligible) < req.min_count:
        authority = f"{req.authority.value} " if req.authority else ""
        result.reasons.append(
            f"missing evidence: need {req.min_count} current {authority}{req.evidence_type.value},"
            f" found {len(eligible)}"
        )
        return result

    if req.conflict_key:
        values = {str(a.fact_map()[req.conflict_key].value) for a in eligible if req.conflict_key in a.fact_map()}
        if len(values) > 1:
            resolutions = [
                a
                for a in artifacts
                if a.evidence_type is EvidenceType.resolution
                and a.authority is Authority.authoritative
                and a.status is ArtifactStatus.current
                and a.availability is Availability.available
            ]
            chosen = _resolution_choice(
                resolutions, req, {a.version_id for a in eligible}, resolvers, {a.version_id for a in artifacts}
            )
            if chosen is None:
                result.status = CriterionStatus.conflicting
                result.used_versions = sorted(a.version_id for a in eligible)
                result.reasons.append(
                    f"conflict on {req.conflict_key!r}: {sorted(values)} without authorized resolution"
                )
                return result
            eligible = [a for a in eligible if a.version_id == chosen]
            result.reasons.append(f"conflict on {req.conflict_key!r} resolved to {chosen}")

    outcomes: list[tuple[Artifact, list[bool | None]]] = [
        (a, [evaluate_predicate(p, a) for p in req.predicates]) for a in eligible
    ]
    result.used_versions = sorted(a.version_id for a in eligible)

    def failed(o: list[bool | None]) -> bool:
        return any(v is False for v in o)

    def missing(o: list[bool | None]) -> bool:
        return any(v is None for v in o)

    for a, o in outcomes:
        for p, v in zip(req.predicates, o, strict=True):
            if v is False:
                result.reasons.append(f"{a.version_id} fails predicate {p.fact} {p.op} {p.value!r}")
            elif v is None:
                result.reasons.append(f"{a.version_id} lacks fact {p.fact!r}")

    if req.quantifier == "all":
        if any(failed(o) for _, o in outcomes):
            result.status = CriterionStatus.unsatisfied
        elif any(missing(o) for _, o in outcomes):
            result.status = CriterionStatus.unknown
        else:
            result.status = CriterionStatus.satisfied
    else:
        if any(not failed(o) and not missing(o) for _, o in outcomes):
            result.status = CriterionStatus.satisfied
        elif any(missing(o) for _, o in outcomes):
            result.status = CriterionStatus.unknown
        else:
            result.status = CriterionStatus.unsatisfied
    return result


def evaluate_criterion(
    criterion: Criterion,
    artifacts: list[Artifact],
    now: datetime,
    authorized_resolvers: set[str] | None = None,
) -> CriterionResult:
    """Evaluate one criterion over the engagement's frozen artifact manifest.

    `artifacts` must already be scope-filtered by the retrieval service; anything outside the
    criterion's engagement scope is rejected here as a defensive second check.
    """
    foreign = [a.version_id for a in artifacts if a.engagement_id != criterion.engagement_id]
    if foreign:
        raise ValueError(f"out-of-scope artifacts passed to gate: {foreign}")
    reqs = [_evaluate_requirement(r, artifacts, now, authorized_resolvers or set()) for r in criterion.requirements]
    return CriterionResult(
        criterion_id=criterion.criterion_id,
        mandatory=criterion.mandatory,
        status=_worst(r.status for r in reqs),
        requirements=reqs,
    )


def readiness_for(results: Iterable[tuple[bool, CriterionStatus]]) -> Readiness:
    """D1: map (mandatory, status) pairs to readiness. Non-mandatory criteria never affect it."""
    mandatory = [status for is_mandatory, status in results if is_mandatory]
    if not mandatory:
        return Readiness.insufficient_evidence  # fail closed: no mandatory criteria evaluated
    if CriterionStatus.unsatisfied in mandatory:
        return Readiness.not_ready
    if CriterionStatus.unknown in mandatory or CriterionStatus.conflicting in mandatory:
        return Readiness.insufficient_evidence
    return Readiness.ready
