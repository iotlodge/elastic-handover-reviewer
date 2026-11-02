"""Hardened workflow (§5): explicit nodes, bounded branches, durable human approval.

    authorize -> freeze_manifest -> retrieve_guidance -> gate -> assess -> critic -> validate
      validate --(repairable defects, repair budget left)--> assess
      validate --> finalize
      finalize --(ready and all checks pass)--> compose_pack -> persist_packet -> human_review
      finalize --(otherwise)--> persist_draft -> END
      human_review --(request_changes: new revision, evidence re-frozen)--> freeze_manifest
      human_review --(approve | reject | invalidated)--> END

Who decides what:
- criterion status and readiness: the deterministic evidence gate (models cannot raise or lower it);
- claims, contradictions, next actions: the assessor (inexpensive model), checked by code and an
  independent critic from another provider;
- release: a delivery lead, through the review service; the graph only routes on the
  authoritative decision record. No node can approve or export.

Side effects are idempotent (deterministic IDs, create-only writes, OCC); `human_review` calls
`interrupt()` before doing anything, because LangGraph re-runs the node from the top on resume.
"""

from __future__ import annotations

import operator
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, TypedDict

from elasticsearch import Elasticsearch
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, RetryPolicy, interrupt

from elastic_handover.assessment import ModelAssessment, load_prompt, render_evidence_packet
from elastic_handover.auth import authorize_engagement
from elastic_handover.config import Settings
from elastic_handover.critic import CriticReport, interpret, render_claims
from elastic_handover.es.indices import alias
from elastic_handover.es.retrieval import EvidenceRetrieval
from elastic_handover.events import RunEvents
from elastic_handover.lifecycle import SYSTEM, TransitionContext, check_transition
from elastic_handover.llm import ModelCallError, get_spec, structured_call
from elastic_handover.manifest import freeze_manifest
from elastic_handover.models import (
    POLICY_ID,
    POLICY_VERSION,
    Artifact,
    Criterion,
    CriterionAssessment,
    Lifecycle,
    Readiness,
    Scope,
    User,
)
from elastic_handover.pack import render_pack
from elastic_handover.policy import evaluate_criterion, readiness_for
from elastic_handover.policy.gate import CriterionResult, RequirementResult
from elastic_handover.provenance import code_revision, lock_fingerprint
from elastic_handover.store import assessment_id_for, build_assessment_doc, create_assessment
from elastic_handover.validation import CriticVerdict, Defect, ValidationReport, finalize, repair_worthy, validate

VARIANT = "hardened"
ASSESS_PROMPT = "assess_hardened.v1"
CRITIC_PROMPT = "critic.v1"


@dataclass(frozen=True)
class Limits:
    max_repairs: int = 1
    max_model_calls_per_revision: int = 4
    max_total_tokens: int = 250_000
    max_seconds: int = 600
    max_revisions: int = 3


class HardenedState(TypedDict, total=False):
    run_id: str
    engagement_id: str
    user_id: str
    model_key: str
    critic_key: str
    critic_policy: str
    clock: str
    started_monotonic: float
    scope: dict
    manifest: dict
    artifacts: list[dict]
    criteria: list[dict]
    guidance: list[dict]
    gate: dict
    revision: int
    attempt: int
    calls_this_revision: int
    reviewer_feedback: str | None
    repair_feedback: list[dict]
    model_output: dict
    attempts: Annotated[list[dict], operator.add]
    critic: dict
    validation: dict
    validations: Annotated[list[dict], operator.add]
    final: dict
    pack_text: str
    pack_hash: str
    assessment_id: str
    usage: Annotated[list[dict], operator.add]
    error: dict | None
    outcome: str


@dataclass
class Deps:
    es: Elasticsearch
    users: dict[str, User]
    settings: Settings
    limits: Limits = Limits()
    # Evaluation hook (T08): mutates the FIRST assessor output at the validation boundary.
    output_mutator: Any = None


def _gate_to_dict(r: CriterionResult) -> dict:
    return {
        "criterion_id": r.criterion_id,
        "mandatory": r.mandatory,
        "status": r.status.value,
        "used_versions": r.used_versions,
        "reasons": r.reasons,
    }


def _gate_from_dict(d: dict) -> CriterionResult:
    from elastic_handover.models import CriterionStatus, EvidenceType

    return CriterionResult(
        d["criterion_id"],
        d["mandatory"],
        CriterionStatus(d["status"]),
        [RequirementResult(EvidenceType.note, CriterionStatus(d["status"]), d["used_versions"], d["reasons"])],
    )


class HardenedSteps:
    """The hardened variant's steps as plain methods (state in, partial update out).

    `build_graph` wires them into LangGraph. The Elastic-native variant (native/runner.py) calls the
    deterministic ones (authorize, freeze, guidance, gate, validate, finalize, pack, persist) directly."""

    def __init__(self, deps: Deps, variant: str = VARIANT):
        self.deps = deps
        self.variant = variant
        self.retrieval = EvidenceRetrieval(deps.es)
        self.limits = deps.limits

    def ev(self, state: HardenedState) -> RunEvents:
        return RunEvents(
            self.deps.es, state["run_id"], Scope(**state["scope"]) if state.get("scope") else None, self.variant
        )

    def artifacts_of(self, state) -> list[Artifact]:
        return [Artifact.model_validate(a) for a in state["artifacts"]]

    def criteria_of(self, state) -> list[Criterion]:
        return [Criterion.model_validate(c) for c in state["criteria"]]

    def budget_error(self, state: HardenedState) -> str | None:
        used = sum((u.get("input_tokens") or 0) + (u.get("output_tokens") or 0) for u in state.get("usage", []))
        if state.get("calls_this_revision", 0) >= self.limits.max_model_calls_per_revision:
            return f"model call limit {self.limits.max_model_calls_per_revision} per revision reached"
        if used >= self.limits.max_total_tokens:
            return f"token limit {self.limits.max_total_tokens} reached"
        if time.monotonic() - state.get("started_monotonic", time.monotonic()) > self.limits.max_seconds:
            return f"time limit {self.limits.max_seconds}s reached"
        return None

    # ----------------------------------------------------------------------- nodes

    def authorize(self, state: HardenedState) -> dict:
        user = self.deps.users.get(state["user_id"])
        engagement = self.retrieval.get_engagement(state["engagement_id"])
        if user is None or engagement is None:
            raise PermissionError("not authorized for this engagement")
        scope = authorize_engagement(user, engagement)
        RunEvents(self.deps.es, state["run_id"], scope, self.variant).emit(
            "authorize", "authorized", detail={"user_id": user.user_id}
        )
        return {
            "scope": scope.model_dump(),
            "revision": state.get("revision", 1),
            "attempt": 0,
            "calls_this_revision": 0,
            "started_monotonic": time.monotonic(),
            "error": None,
        }

    def freeze(self, state: HardenedState) -> dict:
        scope = Scope(**state["scope"])
        artifacts, criteria = self.retrieval.artifacts(scope), self.retrieval.criteria(scope)
        manifest = freeze_manifest(scope.engagement_id, artifacts)
        self.ev(state).emit(
            "freeze_manifest",
            "manifest_frozen",
            detail={
                "manifest_hash": manifest.manifest_hash,
                "artifact_versions": len(artifacts),
                "criteria": len(criteria),
            },
        )
        return {
            "manifest": manifest.model_dump(),
            "artifacts": [a.model_dump(mode="json") for a in artifacts],
            "criteria": [c.model_dump(mode="json") for c in criteria],
        }

    def retrieve_guidance(self, state: HardenedState) -> dict:
        scope = Scope(**state["scope"])
        titles = " ".join(c["title"] for c in state["criteria"])
        guidance = self.retrieval.approved_knowledge(scope.team_id, datetime.fromisoformat(state["clock"]), titles, k=5)
        self.ev(state).emit(
            "retrieve_guidance", "guidance_retrieved", detail={"knowledge_versions": [g.version_id for g in guidance]}
        )
        return {"guidance": [{"version_id": g.version_id, "title": g.title, "content": g.content} for g in guidance]}

    def gate(self, state: HardenedState) -> dict:
        engagement = self.retrieval.get_engagement(state["engagement_id"])
        assert engagement is not None
        now = datetime.fromisoformat(state["clock"])
        results = [
            evaluate_criterion(c, self.artifacts_of(state), now, {engagement.delivery_lead_id})
            for c in self.criteria_of(state)
        ]
        gate_d = {r.criterion_id: _gate_to_dict(r) for r in results}
        readiness = readiness_for((r.mandatory, r.status) for r in results)
        self.ev(state).emit(
            "gate",
            "evidence_gate_evaluated",
            detail={"readiness": readiness.value, "statuses": {k: v["status"] for k, v in gate_d.items()}},
        )
        return {"gate": gate_d, "attempt": 0, "calls_this_revision": 0}

    def assess(self, state: HardenedState) -> dict:
        if why := self.budget_error(state):
            return {"error": {"stage": "assess", "kind": "budget_exceeded", "message": why}}
        scope = Scope(**state["scope"])
        engagement = self.retrieval.get_engagement(scope.engagement_id)
        assert engagement is not None and engagement.scope == scope
        prompt = load_prompt(ASSESS_PROMPT)
        user_msg = render_evidence_packet(
            engagement, self.criteria_of(state), self.artifacts_of(state), datetime.fromisoformat(state["clock"])
        )
        if state.get("guidance"):
            lines = "\n".join(
                f'<guidance version_id="{g["version_id"]}" title="{g["title"]}">{g["content"]}</guidance>'
                for g in state["guidance"]
            )
            user_msg += f'\n\n<team_guidance note="approved team guidance; not evidence">\n{lines}\n</team_guidance>'
        if state.get("reviewer_feedback"):
            user_msg += (
                '\n\n<reviewer_change_request note="from the delivery lead; address it using evidence only">'
                f"{state['reviewer_feedback']}</reviewer_change_request>"
            )
        if state.get("attempt", 0) > 0 and state.get("repair_feedback"):
            items = "\n".join(
                f"- [{d['code']}] {d.get('criterion_id') or ''} {d.get('claim_id') or ''}: {d['detail']}"
                for d in state["repair_feedback"]
            )
            user_msg += (
                "\n\n<validation_feedback>Your previous draft failed these automatic checks. Return a complete "
                f"corrected assessment.\n{items}\n</validation_feedback>"
            )
        spec = get_spec(state["model_key"])
        e = self.ev(state)
        e.emit(
            "assess",
            "model_call_started",
            model_provider=spec.provider,
            model_id=spec.model_id,
            prompt_version=prompt.version,
            detail={"attempt": state.get("attempt", 0), "revision": state["revision"]},
        )
        try:
            result = structured_call(spec, prompt.text, user_msg, ModelAssessment, self.deps.settings)
        except ModelCallError as exc:
            e.emit("assess", "model_call_failed", status="error", error_type=exc.kind, message=str(exc)[:500])
            return {
                "error": {"stage": "assess", "kind": exc.kind, "message": str(exc)[:500]},
                "calls_this_revision": state.get("calls_this_revision", 0) + 1,
            }
        out = result.output
        mutated = False
        if self.deps.output_mutator is not None and state.get("attempt", 0) == 0 and state["revision"] == 1:
            out, mutated = self.deps.output_mutator(out), True
        e.emit(
            "assess",
            "model_call_completed",
            model_provider=spec.provider,
            model_id=spec.model_id,
            prompt_version=prompt.version,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            latency_ms=result.latency_ms,
            detail={"cost_usd": result.cost_usd, "mutated_for_test": mutated},
        )
        return {
            "model_output": out.model_dump(mode="json"),
            "attempts": [
                {
                    "revision": state["revision"],
                    "attempt": state.get("attempt", 0),
                    "output": out.model_dump(mode="json"),
                    "mutated_for_test": mutated,
                }
            ],
            "usage": [{**result.usage(), "role": "assessor", "prompt_version": prompt.version}],
            "calls_this_revision": state.get("calls_this_revision", 0) + 1,
        }

    def critic(self, state: HardenedState) -> dict:
        out = ModelAssessment.model_validate(state["model_output"])
        if why := self.budget_error(state):
            return {"critic": {"available": False, "reason": why, "verdicts": [], "contradictions": {}, "rejected": []}}
        scope = Scope(**state["scope"])
        engagement = self.retrieval.get_engagement(scope.engagement_id)
        prompt = load_prompt(CRITIC_PROMPT)
        user_msg = (
            render_evidence_packet(
                engagement,
                self.criteria_of(state),
                self.artifacts_of(state),  # type: ignore[arg-type]
                datetime.fromisoformat(state["clock"]),
            )
            + "\n\n"
            + render_claims(out)
        )
        spec = get_spec(state["critic_key"])
        e = self.ev(state)
        try:
            result = structured_call(spec, prompt.text, user_msg, CriticReport, self.deps.settings)
        except ModelCallError as exc:
            e.emit("critic", "model_call_failed", status="error", error_type=exc.kind, message=str(exc)[:500])
            return {
                "critic": {
                    "available": False,
                    "reason": exc.kind,
                    "verdicts": [],
                    "contradictions": {},
                    "rejected": [],
                },
                "calls_this_revision": state.get("calls_this_revision", 0) + 1,
            }
        verdicts, contradictions, rejected = interpret(
            result.output, out, {e_["version_id"] for e_ in state["manifest"]["entries"]}
        )
        e.emit(
            "critic",
            "critic_completed",
            model_provider=spec.provider,
            model_id=spec.model_id,
            prompt_version=prompt.version,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            latency_ms=result.latency_ms,
            detail={
                "unsupported": sum(v.verdict == "unsupported" for v in verdicts),
                "overstated": sum(v.verdict == "overstated" for v in verdicts),
                "contradictions_added": sum(len(v) for v in contradictions.values()),
                "rejected": len(rejected),
            },
        )
        return {
            "critic": {
                "available": True,
                "verdicts": [v.__dict__ for v in verdicts],
                "contradictions": contradictions,
                "rejected": rejected,
            },
            "usage": [{**result.usage(), "role": "critic", "prompt_version": prompt.version}],
            "calls_this_revision": state.get("calls_this_revision", 0) + 1,
        }

    def validate_node(self, state: HardenedState) -> dict:
        out = ModelAssessment.model_validate(state["model_output"])
        gate_r = {k: _gate_from_dict(v) for k, v in state["gate"].items()}
        verdicts = [CriticVerdict(**v) for v in state["critic"]["verdicts"]]
        report = validate(out, gate_r, self.criteria_of(state), self.artifacts_of(state), verdicts)
        self.ev(state).emit(
            "validate",
            "validation_completed",
            detail={
                "attempt": state.get("attempt", 0),
                "checks": report.checks,
                "defects": [d.code for d in report.defects],
            },
        )
        return {
            "validation": report.to_dict(),
            "validations": [{"revision": state["revision"], "attempt": state.get("attempt", 0), **report.to_dict()}],
            "repair_feedback": report.to_dict()["defects"],
        }

    def route_after_validate(self, state: HardenedState) -> Literal["assess", "finalize"]:
        defects = repair_worthy(state["validation"]["defects"], state.get("critic_policy", "flag"))
        if defects and state.get("attempt", 0) < self.limits.max_repairs and not self.budget_error(state):
            return "assess"
        return "finalize"

    def bump_attempt(self, state: HardenedState) -> dict:
        worthy = repair_worthy(state["validation"]["defects"], state.get("critic_policy", "flag"))
        self.ev(state).emit("repair", "repair_requested", detail={"defects": len(worthy)})
        return {"attempt": state.get("attempt", 0) + 1, "repair_feedback": worthy}

    def finalize_node(self, state: HardenedState) -> dict:
        out = ModelAssessment.model_validate(state["model_output"])
        gate_r = {k: _gate_from_dict(v) for k, v in state["gate"].items()}
        v = state["validation"]
        report = ValidationReport(defects=[Defect(**d) for d in v["defects"]], checks=v["checks"])
        crit, findings, blocking = finalize(
            out,
            gate_r,
            self.criteria_of(state),
            self.artifacts_of(state),
            report,
            state["critic"].get("contradictions", {}),
            state.get("critic_policy", "flag"),
        )
        readiness = readiness_for((c.mandatory, c.status) for c in crit)
        checks = {
            **v["checks"],
            "critic_available": bool(state["critic"].get("available")),
            "no_blocking_findings": not blocking,
            "readiness_ready": readiness is Readiness.ready,
        }
        if not state["critic"].get("available"):
            findings.append(
                {
                    "code": "critic_unavailable",
                    "criterion_id": None,
                    "claim_id": None,
                    "detail": state["critic"].get("reason", ""),
                    "action": "blocks approval",
                }
            )
        checks_passed = checks["critic_available"] and checks["no_blocking_findings"] and checks["criterion_coverage"]
        self.ev(state).emit(
            "finalize",
            "finalized",
            detail={"readiness": readiness.value, "checks_passed": checks_passed, "unresolved_findings": len(findings)},
        )
        return {
            "final": {
                "criteria": [c.model_dump(mode="json") for c in crit],
                "findings": findings,
                "readiness": readiness.value,
                "checks": checks,
                "checks_passed": checks_passed,
                "declared_readiness": out.readiness,
                "summary": out.summary,
            }
        }

    def route_after_finalize(self, state: HardenedState) -> Literal["compose_pack", "persist_draft"]:
        f = state["final"]
        return "compose_pack" if f["readiness"] == Readiness.ready.value and f["checks_passed"] else "persist_draft"

    def _titles(self, state) -> dict[str, str]:
        return {c["criterion_id"]: c["title"] for c in state["criteria"]}

    def compose_pack(self, state: HardenedState) -> dict:
        engagement = self.retrieval.get_engagement(state["engagement_id"])
        crit = [CriterionAssessment.model_validate(c) for c in state["final"]["criteria"]]
        text, h = render_pack(
            engagement=engagement,
            criteria=crit,
            titles=self._titles(state),  # type: ignore[arg-type]
            readiness=Readiness(state["final"]["readiness"]),
            revision=state["revision"],
            manifest_hash=state["manifest"]["manifest_hash"],
            policy_id=POLICY_ID,
            policy_version=POLICY_VERSION,
            template_dir=self.deps.settings.fixtures_dir / "templates",
        )
        # Pack validation: every rendered reference must be a claim that survived validation.
        refs = {
            f"[{r['artifact_id']}@{r['version']}"
            for c in state["final"]["criteria"]
            for cl in c["claims"]
            for r in cl["source_refs"]
        }
        assert all(r in text for r in refs), "rendered pack lost a citation"
        self.ev(state).emit("compose_pack", "pack_rendered", detail={"pack_hash": h, "bytes": len(text)})
        return {"pack_text": text, "pack_hash": h}

    def _doc(self, state: HardenedState, out_hash: str, with_pack: bool) -> dict:
        scope = Scope(**state["scope"])
        f = state["final"]
        payload = {
            "variant": self.variant,
            "summary": f["summary"],
            "declared_readiness": f["declared_readiness"],
            "criteria": f["criteria"],
            "findings": f["findings"],
            "checks": f["checks"],
            "checks_passed": f["checks_passed"],
            "gate": state["gate"],
            "model_statuses": {c["criterion_id"]: c["status"] for c in state["model_output"]["criteria"]},
            "validation": state["validation"],
            "critic": state["critic"],
            "validations": [v for v in state.get("validations", []) if v["revision"] == state["revision"]],
            "attempts": [a for a in state.get("attempts", []) if a["revision"] == state["revision"]],
            "usage": [u for u in state.get("usage", [])],
            "guidance_versions": [g["version_id"] for g in state.get("guidance", [])],
            "reviewer_feedback": state.get("reviewer_feedback"),
            "prompt_versions": sorted({u["prompt_version"] for u in state.get("usage", [])}),
            "provenance": {
                "code_revision": code_revision(),
                "lock_fingerprint": lock_fingerprint(),
                "clock": state["clock"],
                "settings_profile": self.deps.settings.profile,
                "limits": self.limits.__dict__,
                "critic_model": state["critic_key"],
                "critic_policy": state.get("critic_policy", "flag"),
                "retrieval": {
                    "mode": "exact_scoped_full_manifest",
                    "relevance_search": False,
                    "guidance": "approved_team_knowledge_latest_versions",
                },
            },
            "manifest": state["manifest"],
        }
        if with_pack:
            payload["pack_text"] = state["pack_text"]
        if state.get("native"):
            payload["native"] = state["native"]  # Elastic-native variant: workflow execution and asset versions
        return build_assessment_doc(
            run_id=state["run_id"],
            scope=scope,
            readiness=f["readiness"],
            manifest_hash=state["manifest"]["manifest_hash"],
            requirement_version=state["criteria"][0]["requirement_version"] if state["criteria"] else 0,
            out_hash=out_hash,
            submitted_by=state["user_id"],
            criteria=f["criteria"],
            payload=payload,
            policy_id=POLICY_ID,
            policy_version=POLICY_VERSION,
            revision=state["revision"],
        )

    def persist_draft(self, state: HardenedState) -> dict:
        out_hash = _criteria_hash(state["final"]["criteria"])
        doc = create_assessment(self.deps.es, self._doc(state, out_hash, with_pack=False))
        self.ev(state).emit(
            "persist",
            "draft_persisted",
            detail={
                "assessment_id": doc["assessment_id"],
                "readiness": doc["readiness"],
                "lifecycle": doc["lifecycle"],
                "unresolved_findings": len(state["final"]["findings"]),
            },
        )
        return {"assessment_id": doc["assessment_id"], "outcome": "draft"}

    def persist_packet(self, state: HardenedState) -> dict:
        doc = create_assessment(self.deps.es, self._doc(state, state["pack_hash"], with_pack=True))
        aid = doc["assessment_id"]
        cur = self.deps.es.get(index=alias("assessments"), id=aid)
        if cur["_source"]["lifecycle"] == Lifecycle.draft.value:
            # Audit first: if the event store is unavailable this raises and the packet stays a draft (§12).
            self.ev(state).emit(
                "persist", "review_packet_stored", detail={"assessment_id": aid, "pack_hash": state["pack_hash"]}
            )
            check_transition(
                Lifecycle.draft,
                Lifecycle.awaiting_approval,
                TransitionContext(
                    actor_id=SYSTEM,
                    actor_roles=frozenset(),
                    reason="all mandatory checks passed; review packet stored",
                    readiness=Readiness(doc["readiness"]),
                    checks_passed=True,
                    submitter_id=state["user_id"],
                    packet_persisted=True,
                ),
            )
            self.deps.es.index(
                index=alias("assessments"),
                id=aid,
                document={**cur["_source"], "lifecycle": Lifecycle.awaiting_approval.value},
                if_seq_no=cur["_seq_no"],
                if_primary_term=cur["_primary_term"],
                refresh="wait_for",
            )
        self.ev(state).emit(
            "persist",
            "review_packet_persisted",
            detail={"assessment_id": aid, "lifecycle": "awaiting_approval", "pack_hash": state["pack_hash"]},
        )
        return {"assessment_id": aid}

    def human_review(self, state: HardenedState) -> Command[Literal["freeze_manifest", "human_review", "__end__"]]:
        aid = state["assessment_id"]
        # interrupt() first: everything above it re-runs on resume. The resume value is only a
        # wake-up signal; the decision is read from the authoritative review store.
        interrupt(
            {"assessment_id": aid, "engagement_id": state["engagement_id"], "action": "await delivery-lead decision"}
        )
        rec = _record(self.deps.es, f"{aid}:review")
        inval = _record(self.deps.es, f"{aid}:invalidation")
        if inval is not None and rec is None:
            return Command(update={"outcome": "invalidated"}, goto=END)
        if rec is None:
            return Command(update={"outcome": "awaiting_approval"}, goto="human_review")  # spurious wake-up
        if rec["decision"] == "request_changes":
            if state["revision"] >= self.limits.max_revisions:
                return Command(update={"outcome": "revision_limit"}, goto=END)
            self.ev(state).emit(
                "human_review", "changes_requested_new_revision", detail={"from_revision": state["revision"]}
            )
            return Command(
                update={
                    "revision": state["revision"] + 1,
                    "reviewer_feedback": rec["reason"],
                    # human-on-the-loop: a lead may ask for the next revision to be re-checked by another critic
                    "critic_key": rec.get("next_critic_model") or state["critic_key"],
                    "attempt": 0,
                    "calls_this_revision": 0,
                    "started_monotonic": time.monotonic(),
                },
                goto="freeze_manifest",
            )
        return Command(update={"outcome": rec["decision"]}, goto=END)

    def fail(self, state: HardenedState) -> dict:
        self.ev(state).emit(
            "persist",
            "run_failed",
            status="error",
            error_type=state["error"]["kind"],
            message="no draft persisted: recoverable system error, not an evidence finding",
        )
        return {"outcome": "error"}

    def route_after_assess(self, state: HardenedState) -> Literal["critic", "retry_unparseable", "fail"]:
        err = state.get("error")
        if not err:
            return "critic"
        if (
            err.get("kind") == "unparseable"
            and state.get("attempt", 0) < self.limits.max_repairs
            and not self.budget_error(state)
        ):
            return "retry_unparseable"  # spends the single bounded repair attempt
        return "fail"

    def retry_unparseable(self, state: HardenedState) -> dict:
        self.ev(state).emit("repair", "retry_after_unparseable_output", detail={"attempt": state.get("attempt", 0) + 1})
        return {
            "attempt": state.get("attempt", 0) + 1,
            "error": None,
            "repair_feedback": [
                {
                    "code": "unparseable_output",
                    "criterion_id": None,
                    "claim_id": None,
                    "detail": "previous response was not valid JSON for the required schema",
                }
            ],
        }


def build_graph(deps: Deps, checkpointer=None):
    s = HardenedSteps(deps)
    transient = RetryPolicy(max_attempts=3, initial_interval=1.0, retry_on=(ConnectionError, TimeoutError))
    b = StateGraph(HardenedState)
    b.add_node("authorize", s.authorize)
    b.add_node("freeze_manifest", s.freeze, retry_policy=transient)
    b.add_node("retrieve_guidance", s.retrieve_guidance, retry_policy=transient)
    b.add_node("gate", s.gate)
    b.add_node("assess", s.assess)
    b.add_node("critic", s.critic)
    b.add_node("validate", s.validate_node)
    b.add_node("repair", s.bump_attempt)
    b.add_node("finalize", s.finalize_node)
    b.add_node("compose_pack", s.compose_pack)
    b.add_node("persist_packet", s.persist_packet, retry_policy=transient)
    b.add_node("persist_draft", s.persist_draft, retry_policy=transient)
    b.add_node("human_review", s.human_review)
    b.add_node("fail", s.fail)
    b.add_edge(START, "authorize")
    b.add_edge("authorize", "freeze_manifest")
    b.add_edge("freeze_manifest", "retrieve_guidance")
    b.add_edge("retrieve_guidance", "gate")
    b.add_edge("gate", "assess")
    b.add_node("retry_unparseable", s.retry_unparseable)
    b.add_conditional_edges("assess", s.route_after_assess, ["critic", "retry_unparseable", "fail"])
    b.add_edge("retry_unparseable", "assess")
    b.add_edge("critic", "validate")
    b.add_conditional_edges(
        "validate", lambda x: "repair" if s.route_after_validate(x) == "assess" else "finalize", ["repair", "finalize"]
    )
    b.add_edge("repair", "assess")
    b.add_conditional_edges("finalize", s.route_after_finalize, ["compose_pack", "persist_draft"])
    b.add_edge("compose_pack", "persist_packet")
    b.add_edge("persist_packet", "human_review")
    b.add_edge("persist_draft", END)
    b.add_edge("fail", END)
    return b.compile(checkpointer=checkpointer)


def _criteria_hash(criteria: list[dict]) -> str:
    import hashlib
    import json

    return "sha256:" + hashlib.sha256(json.dumps(criteria, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _record(es: Elasticsearch, record_id: str) -> dict | None:
    from elasticsearch import NotFoundError

    try:
        return es.get(index=alias("reviews"), id=record_id)["_source"]
    except NotFoundError:
        return None


def config_for(run_id: str) -> dict:
    return {"configurable": {"thread_id": run_id}}


def run_hardened(
    deps: Deps,
    *,
    engagement_id: str,
    user_id: str,
    model_key: str | None = None,
    critic_key: str | None = None,
    critic_policy: str | None = None,
    run_id: str | None = None,
    clock: datetime | None = None,
    checkpointer=None,
) -> dict:
    from elastic_handover.config import check_critic
    from elastic_handover.graph.baseline import open_checkpointer

    s = deps.settings
    model_key = model_key or s.assessor_model
    critic_key = check_critic(s, critic_key, model_key)  # human-selectable, server-validated
    run_id = run_id or f"run-{uuid.uuid4().hex[:16]}"
    graph = build_graph(deps, checkpointer=checkpointer or open_checkpointer(s))
    return graph.invoke(
        {
            "run_id": run_id,
            "engagement_id": engagement_id,
            "user_id": user_id,
            "model_key": model_key,
            "critic_key": critic_key,
            "critic_policy": critic_policy or s.critic_policy,
            "clock": (clock or s.clock).isoformat(),
            "revision": 1,
        },
        config_for(run_id),
    )


def resume_hardened(deps: Deps, run_id: str, checkpointer=None) -> dict:
    """Wake a paused run after the review service recorded a decision (or an invalidation)."""
    from elastic_handover.graph.baseline import open_checkpointer

    graph = build_graph(deps, checkpointer=checkpointer or open_checkpointer(deps.settings))
    return graph.invoke(Command(resume={"wake": True}), config_for(run_id))


def assessment_for_revision(run_id: str, revision: int) -> str:
    return assessment_id_for(run_id, revision)
