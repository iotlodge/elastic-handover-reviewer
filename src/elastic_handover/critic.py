"""Critic agent (§5 responsibility 3): independent, fallible, recorded.

Runs on a different provider than the assessor (D5) and receives the original evidence plus the
draft's claims, never only the assessor's narrative. Its contradiction reports are accepted only
when every cited version_id exists in the frozen manifest.
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict

from elastic_handover.assessment import ModelAssessment
from elastic_handover.validation import CriticVerdict


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClaimVerdict(_Out):
    claim_id: str
    verdict: Literal["supported", "unsupported", "overstated", "not_checkable"]
    reason: str


class MissedContradiction(_Out):
    criterion_id: str
    version_ids: list[str]
    description: str


class CriticReport(_Out):
    claim_verdicts: list[ClaimVerdict]
    missed_contradictions: list[MissedContradiction]


def render_claims(output: ModelAssessment) -> str:
    claims = [
        {
            "criterion_id": c.criterion_id,
            "claim_id": cl.claim_id,
            "kind": cl.kind,
            "text": cl.text,
            "citations": [{"version_id": r.version_id, "excerpt": r.excerpt} for r in cl.source_refs],
            "supports": cl.supports,
        }
        for c in output.criteria
        for cl in c.claims
    ]
    listed = {c.criterion_id: c.contradictions for c in output.criteria if c.contradictions}
    return (
        f"<claims>{json.dumps(claims, sort_keys=True)}</claims>\n\n"
        f"<draft_listed_contradictions>{json.dumps(listed, sort_keys=True)}</draft_listed_contradictions>"
    )


def interpret(
    report: CriticReport, output: ModelAssessment, manifest_versions: set[str]
) -> tuple[list[CriticVerdict], dict[str, list[str]], list[dict]]:
    """Returns (verdicts for known claims, accepted contradictions by criterion, rejected critic items)."""
    known_claims = {cl.claim_id for c in output.criteria for cl in c.claims}
    known_criteria = {c.criterion_id for c in output.criteria}
    verdicts, rejected = [], []
    for v in report.claim_verdicts:
        if v.claim_id in known_claims:
            verdicts.append(CriticVerdict(v.claim_id, v.verdict, v.reason))
        else:
            rejected.append({"kind": "verdict_for_unknown_claim", "claim_id": v.claim_id})
    accepted: dict[str, list[str]] = {}
    for mc in report.missed_contradictions:
        if mc.criterion_id in known_criteria and len(mc.version_ids) >= 2 and set(mc.version_ids) <= manifest_versions:
            accepted.setdefault(mc.criterion_id, []).append(f"[critic] {' vs '.join(mc.version_ids)}: {mc.description}")
        else:
            rejected.append(
                {"kind": "unverifiable_contradiction", "criterion_id": mc.criterion_id, "version_ids": mc.version_ids}
            )
    return verdicts, accepted, rejected
