"""Deterministic validation and reconciliation for the hardened variant (§5 resp. 5, §9).

The evidence gate decides every criterion status and therefore readiness (D1). The model's job
is to explain: atomic claims with verifiable citations, contradictions, next actions. This module
compares the two and produces defects:

- repairable defects go back to the assessor once (bounded repair);
- after the repair budget is spent, unsupported claims are REMOVED from the pack and recorded as
  unresolved findings; anything that leaves a mandatory satisfied criterion without support blocks.

Citation existence does not prove semantic support; the critic and the human reviewer address
meaning (documented limitation).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from elastic_handover.assessment import ModelAssessment, resolve_ref
from elastic_handover.models import Artifact, Claim, ClaimKind, Criterion, CriterionAssessment, CriterionStatus
from elastic_handover.policy.gate import CriterionResult

CriticPolicy = Literal["flag", "remove"]
CRITIC_CODES = ("critic_unsupported", "critic_overstated")
DETERMINISTIC_CLAIM_DEFECTS = ("invalid_citation", "uncited_claim", "duplicate_claim_id")


def repair_worthy(defects: list[dict[str, Any]], critic_policy: CriticPolicy) -> list[dict[str, Any]]:
    """Defects that justify the single repair call. Under "flag", critic opinions alone do not
    (measured: the repair rarely changed the critic's verdict, at ~4x cost; docs/EVALUATION.md)."""
    if critic_policy == "remove":
        return defects
    return [d for d in defects if d["code"] not in CRITIC_CODES]


@dataclass(frozen=True)
class Defect:
    code: str
    criterion_id: str | None
    claim_id: str | None
    detail: str
    blocking_if_unresolved: bool = False


@dataclass
class ValidationReport:
    defects: list[Defect] = field(default_factory=list)
    checks: dict[str, bool] = field(default_factory=dict)

    @property
    def repairable(self) -> bool:
        return bool(self.defects)

    def to_dict(self) -> dict[str, Any]:
        return {"defects": [asdict(d) for d in self.defects], "checks": self.checks}


@dataclass(frozen=True)
class CriticVerdict:
    claim_id: str
    verdict: str  # supported | unsupported | overstated | not_checkable
    reason: str


def validate(
    output: ModelAssessment,
    gate: dict[str, CriterionResult],
    criteria: list[Criterion],
    artifacts: list[Artifact],
    critic: list[CriticVerdict] | None = None,
) -> ValidationReport:
    rep = ValidationReport()
    by_version = {a.version_id: a for a in artifacts}
    expected_ids = {c.criterion_id for c in criteria}
    seen: dict[str, int] = {}
    for mc in output.criteria:
        seen[mc.criterion_id] = seen.get(mc.criterion_id, 0) + 1
    for cid in sorted(expected_ids - set(seen)):
        rep.defects.append(Defect("coverage_missing", cid, None, "criterion not assessed", True))
    for cid, n in sorted(seen.items()):
        if cid not in expected_ids:
            rep.defects.append(Defect("unknown_criterion", cid, None, "criterion id not in requirement set"))
        elif n > 1:
            rep.defects.append(Defect("duplicate_criterion", cid, None, f"assessed {n} times"))

    claim_ids: dict[str, int] = {}
    for mc in output.criteria:
        for cl in mc.claims:
            claim_ids[cl.claim_id] = claim_ids.get(cl.claim_id, 0) + 1
    for cid, n in claim_ids.items():
        if n > 1:
            rep.defects.append(Defect("duplicate_claim_id", None, cid, f"claim id used {n} times"))

    bad_claims = {v.claim_id: v for v in (critic or []) if v.verdict in ("unsupported", "overstated")}
    for mc in output.criteria:
        g = gate.get(mc.criterion_id)
        if g is None:
            continue
        if mc.status != g.status.value:
            rep.defects.append(
                Defect(
                    "status_disagreement",
                    mc.criterion_id,
                    None,
                    f"model said {mc.status}; evidence gate says {g.status.value}: " + "; ".join(g.reasons[:6]),
                )
            )
        valid_obs_on_used = False
        for cl in mc.claims:
            if cl.kind in ("observation", "inference") and not cl.source_refs:
                rep.defects.append(Defect("uncited_claim", mc.criterion_id, cl.claim_id, f"{cl.kind} has no source"))
            for r in cl.source_refs:
                ref, reason = resolve_ref(r, by_version)
                if ref is None:
                    rep.defects.append(
                        Defect(
                            "invalid_citation",
                            mc.criterion_id,
                            cl.claim_id,
                            f"{r.version_id}: {reason} (excerpt must be copied verbatim from that document)",
                        )
                    )
                elif cl.kind == "observation" and r.version_id in g.used_versions:
                    valid_obs_on_used = True
            if cl.kind == "recommendation":
                missing = [s for s in cl.supports if s not in claim_ids]
                if missing or not cl.supports:
                    rep.defects.append(
                        Defect(
                            "bad_supports",
                            mc.criterion_id,
                            cl.claim_id,
                            f"recommendation must cite existing claim ids; missing {missing}",
                        )
                    )
            if cl.claim_id in bad_claims:
                v = bad_claims[cl.claim_id]
                rep.defects.append(Defect(f"critic_{v.verdict}", mc.criterion_id, cl.claim_id, v.reason))
        if g.mandatory and g.status is CriterionStatus.satisfied and not valid_obs_on_used:
            rep.defects.append(
                Defect(
                    "satisfied_without_support",
                    mc.criterion_id,
                    None,
                    f"needs an observation citing evidence the gate relied on: {', '.join(g.used_versions)}",
                    True,
                )
            )

    codes = {d.code for d in rep.defects}
    rep.checks = {
        "schema_valid": True,  # enforced by structured output parsing
        "criterion_coverage": not ({"coverage_missing", "unknown_criterion", "duplicate_criterion"} & codes),
        "citations_resolve": "invalid_citation" not in codes and "uncited_claim" not in codes,
        "recommendations_linked": "bad_supports" not in codes,
        "status_agrees_with_gate": "status_disagreement" not in codes,
        "critic_no_unsupported_claims": not any(c.startswith("critic_") for c in codes),
        "satisfied_criteria_supported": "satisfied_without_support" not in codes,
    }
    return rep


def finalize(
    output: ModelAssessment,
    gate: dict[str, CriterionResult],
    criteria: list[Criterion],
    artifacts: list[Artifact],
    report: ValidationReport,
    critic_contradictions: dict[str, list[str]],
    critic_policy: CriticPolicy = "flag",
) -> tuple[list[CriterionAssessment], list[dict[str, Any]], bool]:
    """Build the reviewable assessment after the repair budget is spent.

    Returns (criteria, unresolved_findings, blocking). Status always comes from the gate.
    critic_policy="flag" (default, D30): critic-only concerns keep the claim, marked disputed for the
    reviewer; "remove" (pre-D30 behaviour) drops it. Deterministic failures are removed either way.
    """
    by_version = {a.version_id: a for a in artifacts}
    removal_codes = set(DETERMINISTIC_CLAIM_DEFECTS) | (set(CRITIC_CODES) if critic_policy == "remove" else set())
    defective_claims = {d.claim_id for d in report.defects if d.claim_id and d.code in removal_codes}
    disputes = {
        d.claim_id: f"{d.code.removeprefix('critic_')}: {d.detail}"
        for d in report.defects
        if d.claim_id and d.code in CRITIC_CODES and d.claim_id not in defective_claims
    }
    model_by_id = {}
    for mc in output.criteria:
        model_by_id.setdefault(mc.criterion_id, mc)
    findings: list[dict[str, Any]] = [
        {
            "code": d.code,
            "criterion_id": d.criterion_id,
            "claim_id": d.claim_id,
            "detail": d.detail,
            "action": "claim removed from pack"
            if d.claim_id in defective_claims
            else ("kept; marked disputed for reviewer" if d.claim_id in disputes else "recorded for reviewer"),
        }
        for d in report.defects
    ]
    out: list[CriterionAssessment] = []
    blocking = False
    for c in sorted(criteria, key=lambda c: c.criterion_id):
        g = gate[c.criterion_id]
        mc = model_by_id.get(c.criterion_id)
        claims: list[Claim] = []
        kept_ids: set[str] = set()
        if mc:
            for cl in mc.claims:
                if cl.claim_id in defective_claims:
                    continue
                refs = [ref for r in cl.source_refs if (ref := resolve_ref(r, by_version)[0]) is not None]
                if cl.kind in ("observation", "inference") and not refs:
                    continue
                kept_ids.add(cl.claim_id)
                claims.append(
                    Claim(
                        claim_id=cl.claim_id,
                        kind=ClaimKind(cl.kind),
                        text=cl.text,
                        source_refs=refs,
                        supports=cl.supports,
                        disputed=cl.claim_id in disputes,
                        dispute_reason=disputes.get(cl.claim_id),
                    )
                )
        claims = [
            cl
            if cl.kind is not ClaimKind.recommendation
            else cl.model_copy(update={"supports": [s for s in cl.supports if s in kept_ids]})
            for cl in claims
        ]
        claims = [cl for cl in claims if cl.kind is not ClaimKind.recommendation or cl.supports]
        supported = any(
            cl.kind is ClaimKind.observation
            and any(f"{r.artifact_id}@{r.version}" in g.used_versions for r in cl.source_refs)
            for cl in claims
        )
        if g.mandatory and g.status is CriterionStatus.satisfied and not supported:
            blocking = True
            findings.append(
                {
                    "code": "satisfied_without_support",
                    "criterion_id": c.criterion_id,
                    "claim_id": None,
                    "detail": "no remaining supported observation after removing defective claims",
                    "action": "blocks approval",
                }
            )
        missing = list(
            dict.fromkeys(
                (
                    [
                        r
                        for r in g.reasons
                        if r.startswith("missing evidence")
                        or "outside freshness" in r
                        or "unavailable" in r
                        or "is superseded" in r
                        or "is revoked" in r
                        or "conflict on" in r
                    ]
                )
                + (mc.missing_evidence if mc else [])
            )
        )
        out.append(
            CriterionAssessment(
                criterion_id=c.criterion_id,
                mandatory=c.mandatory,
                status=g.status,
                claims=claims,
                contradictions=list(
                    dict.fromkeys((mc.contradictions if mc else []) + critic_contradictions.get(c.criterion_id, []))
                ),
                missing_evidence=missing,
                recommended_next_action=mc.recommended_next_action if mc else None,
                responsible_owner=mc.responsible_owner if mc else None,
            )
        )
    if any(d.blocking_if_unresolved and d.code == "coverage_missing" for d in report.defects):
        blocking = True
    return out, findings, blocking
