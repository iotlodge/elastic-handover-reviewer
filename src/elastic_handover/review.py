"""Human review, invalidation and version-bound export (§10). Server-side authority only.

Concurrency design:
- Each assessment revision has at most ONE decision record (`<assessment_id>:review`) and ONE
  export record (`<assessment_id>:export`), written create-only. The create is the arbiter:
  concurrent approve/reject/export attempts cannot both succeed.
- The lifecycle field on the assessment then moves with optimistic concurrency (seq_no/term).
- If a crash leaves a decision record whose transition was not applied, `reconcile` re-applies
  it from the authoritative record; if record and lifecycle disagree in any other way, all
  release actions fail closed.
No model output, browser field or graph state can grant review or export rights.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from elasticsearch import ConflictError, Elasticsearch, NotFoundError

from elastic_handover.auth import AuthorizationError, authorize_engagement
from elastic_handover.es.indices import alias
from elastic_handover.es.retrieval import EvidenceRetrieval
from elastic_handover.events import RunEvents
from elastic_handover.lifecycle import SYSTEM, TransitionContext, TransitionError, check_transition
from elastic_handover.manifest import freeze_manifest
from elastic_handover.models import (
    POLICY_VERSION,
    KnowledgeStatus,
    Lifecycle,
    Readiness,
    Role,
    Scope,
    User,
    sha256_text,
)
from elastic_handover.pack import pack_hash

DECISIONS = {
    "approve": Lifecycle.approved,
    "request_changes": Lifecycle.changes_requested,
    "reject": Lifecycle.rejected,
}


RECORD_SUFFIX = {"export": "export", "invalidate": "invalidation"}


class ReviewError(PermissionError):
    """Refused review/export action. Message is safe to show."""


class Inconsistent(RuntimeError):
    """Review store and assessment lifecycle disagree; release path fails closed."""


@dataclass
class Loaded:
    doc: dict[str, Any]
    seq_no: int
    primary_term: int


def _load(es: Elasticsearch, assessment_id: str, scope: Scope) -> Loaded:
    try:
        d = es.get(index=alias("assessments"), id=assessment_id)
    except NotFoundError:
        raise ReviewError("not found") from None
    src = d["_source"]
    if (src["team_id"], src["customer_id"], src["engagement_id"]) != (
        scope.team_id,
        scope.customer_id,
        scope.engagement_id,
    ):
        raise ReviewError("not found")
    return Loaded(src, d["_seq_no"], d["_primary_term"])


def _get_record(es: Elasticsearch, record_id: str) -> dict[str, Any] | None:
    try:
        return es.get(index=alias("reviews"), id=record_id)["_source"]
    except NotFoundError:
        return None


def _create_record(es: Elasticsearch, record_id: str, doc: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    try:
        es.create(index=alias("reviews"), id=record_id, document=doc, refresh="wait_for")
        return doc, True
    except ConflictError:
        return _get_record(es, record_id), False  # type: ignore[return-value]


def _apply(es: Elasticsearch, loaded: Loaded, target: Lifecycle, extra: dict[str, Any] | None = None) -> None:
    doc = {**loaded.doc, "lifecycle": target.value, "updated_at": datetime.now(UTC).isoformat(), **(extra or {})}
    try:
        es.index(
            index=alias("assessments"),
            id=doc["assessment_id"],
            document=doc,
            if_seq_no=loaded.seq_no,
            if_primary_term=loaded.primary_term,
            refresh="wait_for",
        )
    except ConflictError as exc:
        raise ReviewError("the assessment changed concurrently; reload and retry") from exc


def reconcile(es: Elasticsearch, assessment_id: str, scope: Scope) -> Loaded:
    """Bring lifecycle in line with authoritative records, or fail closed."""
    loaded = _load(es, assessment_id, scope)
    for suffix in ("invalidation", "export", "review"):
        rec = _get_record(es, f"{assessment_id}:{suffix}")
        if rec is None:
            continue
        current = Lifecycle(loaded.doc["lifecycle"])
        target = Lifecycle(rec["to_lifecycle"])
        if current is target:
            return loaded
        if current.value == rec["from_lifecycle"]:
            _apply(es, loaded, target)
            return _load(es, assessment_id, scope)
        if suffix == "review" and current in (Lifecycle.exported, Lifecycle.invalidated):
            return loaded  # a later record (export/invalidation) already moved it on
        raise Inconsistent(f"{assessment_id}: lifecycle {current.value} contradicts {suffix} record ({target.value})")
    return loaded


def _base_record(
    loaded: Loaded,
    actor: str,
    role: str,
    decision: str,
    reason: str,
    src: Lifecycle,
    dst: Lifecycle,
    idempotency_key: str | None,
) -> dict[str, Any]:
    d = loaded.doc
    return {
        "review_id": f"{d['assessment_id']}:{RECORD_SUFFIX.get(decision, 'review')}",
        "idempotency_key": idempotency_key,
        "assessment_id": d["assessment_id"],
        "revision": d["revision"],
        "run_id": d["run_id"],
        "team_id": d["team_id"],
        "customer_id": d["customer_id"],
        "engagement_id": d["engagement_id"],
        "actor_id": actor,
        "actor_role": role,
        "decision": decision,
        "from_lifecycle": src.value,
        "to_lifecycle": dst.value,
        "reason": reason,
        "output_hash": d["output_hash"],
        "manifest_hash": d["manifest_hash"],
        "policy_version": d["policy_version"],
        "decided_at": datetime.now(UTC).isoformat(),
        "synthetic": True,
    }


def current_manifest_hash(es: Elasticsearch, scope: Scope) -> str:
    return freeze_manifest(scope.engagement_id, EvidenceRetrieval(es).artifacts(scope)).manifest_hash


def freshness(es: Elasticsearch, loaded: Loaded, scope: Scope) -> list[str]:
    """Reasons the approved/awaiting pack is no longer eligible. Empty list = fresh."""
    d, p = loaded.doc, loaded.doc["payload"]
    reasons = []
    now_hash = current_manifest_hash(es, scope)
    if now_hash != d["manifest_hash"]:
        reasons.append(f"evidence changed: manifest {d['manifest_hash'][:19]}… -> {now_hash[:19]}…")
    if d["policy_version"] != POLICY_VERSION:
        reasons.append(f"policy changed: {d['policy_version']} -> {POLICY_VERSION}")
    if pack_hash(p.get("pack_text", "")) != d["output_hash"]:
        reasons.append("handover pack text no longer matches the approved output hash")
    return reasons


def _ctx(actor: User | None, loaded: Loaded, reason: str, freshness_ok: bool = False) -> TransitionContext:
    p = loaded.doc["payload"]
    return TransitionContext(
        actor_id=actor.user_id if actor else SYSTEM,
        actor_roles=frozenset(actor.roles) if actor else frozenset(),
        reason=reason,
        readiness=Readiness(loaded.doc["readiness"]),
        checks_passed=bool(p.get("checks_passed")),
        submitter_id=loaded.doc.get("submitted_by"),
        packet_persisted=bool(p.get("pack_text")),
        freshness_ok=freshness_ok,
    )


def disputed_claims(doc: dict[str, Any]) -> list[str]:
    return [
        cl["claim_id"] for c in doc["payload"].get("criteria", []) for cl in c.get("claims", []) if cl.get("disputed")
    ]


def decide(
    es: Elasticsearch,
    actor: User,
    engagement_id: str,
    assessment_id: str,
    decision: str,
    reason: str,
    idempotency_key: str | None = None,
    acknowledge_disputes: bool = False,
    next_critic: str | None = None,
    settings: Any = None,
) -> dict[str, Any]:
    """Approve / request changes / reject. Returns the authoritative decision record."""
    if decision not in DECISIONS:
        raise ReviewError(f"unknown decision {decision!r}")
    if not reason or not reason.strip():
        raise ReviewError("a reason is required")
    engagement = EvidenceRetrieval(es).get_engagement(engagement_id)
    if engagement is None:
        raise ReviewError("not found")
    try:
        scope = authorize_engagement(actor, engagement, Role.delivery_lead)
    except AuthorizationError as exc:
        raise ReviewError(str(exc)) from None
    loaded = reconcile(es, assessment_id, scope)
    existing = _get_record(es, f"{assessment_id}:review")
    if existing is not None:
        if (
            idempotency_key
            and existing.get("idempotency_key") == idempotency_key
            and existing["actor_id"] == actor.user_id
        ):
            return existing  # retried request
        raise ReviewError(f"a decision was already recorded: {existing['decision']} by {existing['actor_id']}")
    current, target = Lifecycle(loaded.doc["lifecycle"]), DECISIONS[decision]
    fresh_reasons = freshness(es, loaded, scope) if current is Lifecycle.awaiting_approval else []
    if decision == "approve" and fresh_reasons:
        invalidate(es, assessment_id, scope, "; ".join(fresh_reasons))
        raise ReviewError("approval refused and assessment invalidated: " + "; ".join(fresh_reasons))
    try:
        check_transition(current, target, _ctx(actor, loaded, reason))
    except TransitionError as exc:
        raise ReviewError(str(exc)) from None
    disputes = disputed_claims(loaded.doc)
    if decision == "approve" and disputes and not acknowledge_disputes:
        raise ReviewError(
            f"{len(disputes)} claim(s) are disputed by the independent check ({', '.join(disputes[:8])}); "
            "review them and confirm acknowledge_disputes to approve"
        )
    if next_critic is not None:
        if decision != "request_changes":
            raise ReviewError("a different critic can only be requested together with a change request")
        from elastic_handover.config import ConfigError, check_critic, get_settings

        try:
            next_critic = check_critic(settings or get_settings(), next_critic)
        except ConfigError as exc:
            raise ReviewError(str(exc)) from None
    record = _base_record(
        loaded, actor.user_id, Role.delivery_lead.value, decision, reason, current, target, idempotency_key
    )
    record["acknowledged_disputes"] = len(disputes) if decision == "approve" else 0
    if next_critic:
        record["next_critic_model"] = next_critic
    rec, created = _create_record(es, f"{assessment_id}:review", record)
    if not created:
        raise ReviewError(f"a concurrent decision won: {rec['decision']} by {rec['actor_id']}")
    _apply(es, loaded, target)
    RunEvents(es, loaded.doc["run_id"], scope, loaded.doc["payload"].get("variant", "hardened")).emit(
        "review",
        f"decision_{decision}",
        detail={"assessment_id": assessment_id, "actor_id": actor.user_id, "output_hash": loaded.doc["output_hash"]},
    )
    if reason.strip():
        propose_knowledge_candidate(es, scope.team_id, rec)
    return rec


def invalidate(es: Elasticsearch, assessment_id: str, scope: Scope, reason: str) -> dict[str, Any] | None:
    loaded = reconcile(es, assessment_id, scope)
    current = Lifecycle(loaded.doc["lifecycle"])
    if current not in (Lifecycle.awaiting_approval, Lifecycle.approved):
        return None
    check_transition(current, Lifecycle.invalidated, _ctx(None, loaded, reason))
    rec, _created = _create_record(
        es,
        f"{assessment_id}:invalidation",
        _base_record(loaded, SYSTEM, SYSTEM, "invalidate", reason, current, Lifecycle.invalidated, None),
    )
    _apply(es, loaded, Lifecycle.invalidated)
    RunEvents(es, loaded.doc["run_id"], scope, loaded.doc["payload"].get("variant", "hardened")).emit(
        "review", "invalidated", detail={"assessment_id": assessment_id, "reason": reason[:500]}
    )
    return rec


def invalidate_engagement(es: Elasticsearch, scope: Scope, reason: str) -> list[str]:
    """Called after new evidence: every pending or approved pack of the engagement loses eligibility."""
    resp = es.search(
        index=alias("assessments"),
        size=100,
        source_includes=["assessment_id"],
        query={
            "bool": {
                "filter": [
                    {"term": {"team_id": scope.team_id}},
                    {"term": {"customer_id": scope.customer_id}},
                    {"term": {"engagement_id": scope.engagement_id}},
                    {"terms": {"lifecycle": [Lifecycle.awaiting_approval.value, Lifecycle.approved.value]}},
                ]
            }
        },
    )
    done = []
    for h in resp["hits"]["hits"]:
        if invalidate(es, h["_source"]["assessment_id"], scope, reason):
            done.append(h["_source"]["assessment_id"])
    return done


def export(
    es: Elasticsearch,
    actor: User,
    engagement_id: str,
    assessment_id: str,
    export_dir: Path,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Recheck freshness and atomically export the exact approved pack bytes."""
    engagement = EvidenceRetrieval(es).get_engagement(engagement_id)
    if engagement is None:
        raise ReviewError("not found")
    try:
        scope = authorize_engagement(actor, engagement, Role.delivery_lead)
    except AuthorizationError as exc:
        raise ReviewError(str(exc)) from None
    loaded = reconcile(es, assessment_id, scope)
    existing = _get_record(es, f"{assessment_id}:export")
    if existing is not None:
        if idempotency_key and existing.get("idempotency_key") == idempotency_key:
            return existing
        raise ReviewError("this pack was already exported")
    approval = _get_record(es, f"{assessment_id}:review")
    if approval is None or approval["decision"] != "approve":
        raise ReviewError("no recorded approval for this revision")
    d = loaded.doc
    if (approval["output_hash"], approval["manifest_hash"], approval["policy_version"]) != (
        d["output_hash"],
        d["manifest_hash"],
        d["policy_version"],
    ):
        raise Inconsistent("approval binding does not match the assessment record")
    stale = freshness(es, loaded, scope)
    if stale:
        invalidate(es, assessment_id, scope, "; ".join(stale))
        raise ReviewError("export refused and approval invalidated: " + "; ".join(stale))
    try:
        check_transition(
            Lifecycle(d["lifecycle"]), Lifecycle.exported, _ctx(actor, loaded, "export approved pack", True)
        )
    except TransitionError as exc:
        raise ReviewError(str(exc)) from None
    text = d["payload"]["pack_text"]
    binding = {
        "assessment_id": assessment_id,
        "revision": d["revision"],
        "output_hash": d["output_hash"],
        "manifest_hash": d["manifest_hash"],
        "policy_version": d["policy_version"],
        "approved_by": approval["actor_id"],
        "approved_at": approval["decided_at"],
        "exported_by": actor.user_id,
    }
    export_hash = "sha256:" + hashlib.sha256((text + json.dumps(binding, sort_keys=True)).encode()).hexdigest()
    rec = _base_record(
        loaded,
        actor.user_id,
        Role.delivery_lead.value,
        "export",
        "export approved pack",
        Lifecycle.approved,
        Lifecycle.exported,
        idempotency_key,
    )
    rec["export_hash"] = export_hash
    rec, created = _create_record(es, f"{assessment_id}:export", rec)
    if not created:
        raise ReviewError("a concurrent export won")
    _apply(es, loaded, Lifecycle.exported)
    export_dir.mkdir(parents=True, exist_ok=True)
    (export_dir / f"{assessment_id}.md").write_text(text)
    (export_dir / f"{assessment_id}.binding.json").write_text(
        json.dumps({**binding, "export_hash": export_hash}, indent=2)
    )
    RunEvents(es, d["run_id"], scope, d["payload"].get("variant", "hardened")).emit(
        "export", "exported", detail={"assessment_id": assessment_id, "export_hash": export_hash}
    )
    return rec


# --------------------------------------------------------------------------- team knowledge (§11)


def propose_knowledge_candidate(es: Elasticsearch, team_id: str, review_record: dict[str, Any]) -> str:
    """Reviewer comments become CANDIDATES only; never retrievable until a curator approves."""
    kid = f"KC-{hashlib.sha256(review_record['review_id'].encode()).hexdigest()[:10]}"
    content = review_record["reason"]
    doc = {
        "knowledge_id": kid,
        "version": 1,
        "version_id": f"{kid}@1",
        "team_id": team_id,
        "title": f"Candidate from review {review_record['decision']}",
        "content": content,
        "content_hash": sha256_text(content),
        "tags": ["review-comment"],
        "status": KnowledgeStatus.candidate.value,
        "derived_from": review_record["review_id"],
        "synthetic": True,
    }
    try:
        es.create(index=alias("knowledge"), id=doc["version_id"], document=doc)
    except ConflictError:
        pass
    return kid


def approve_knowledge(
    es: Elasticsearch,
    curator: User,
    knowledge_id: str,
    title: str,
    sanitized_content: str,
    tags: list[str],
    review_at: str,
    expires_at: str,
    customer_markers: list[str],
) -> dict[str, Any]:
    """Curator approval creates a NEW immutable version; the candidate version stays as provenance."""
    if Role.knowledge_curator not in curator.roles:
        raise ReviewError("only a knowledge curator can approve reusable guidance")
    resp = es.search(
        index=alias("knowledge"),
        query={"bool": {"filter": [{"term": {"knowledge_id": knowledge_id}}, {"term": {"team_id": curator.team_id}}]}},
        sort=[{"version": "desc"}],
        size=1,
    )
    hits = resp["hits"]["hits"]
    if not hits:
        raise ReviewError("not found")
    prior = hits[0]["_source"]
    if prior["status"] != KnowledgeStatus.candidate.value:
        raise ReviewError(f"latest version is {prior['status']}, not a candidate")
    text = f"{title} {sanitized_content}".lower()
    leaked = [m for m in customer_markers if m.lower() in text]
    if leaked:
        raise ReviewError(f"not sanitized: mentions {leaked}")
    if not (review_at and expires_at):
        raise ReviewError("review and expiry dates are required")
    v = prior["version"] + 1
    doc = {
        **prior,
        "version": v,
        "version_id": f"{knowledge_id}@{v}",
        "title": title,
        "content": sanitized_content,
        "content_hash": sha256_text(sanitized_content),
        "tags": tags,
        "status": KnowledgeStatus.approved.value,
        "derived_from": prior["version_id"],
        "approved_by": curator.user_id,
        "approved_at": datetime.now(UTC).isoformat(),
        "review_at": review_at,
        "expires_at": expires_at,
    }
    es.create(index=alias("knowledge"), id=doc["version_id"], document=doc, refresh="wait_for")
    return doc


def revoke_knowledge(es: Elasticsearch, curator: User, knowledge_id: str, reason: str) -> dict[str, Any]:
    if Role.knowledge_curator not in curator.roles:
        raise ReviewError("only a knowledge curator can revoke guidance")
    resp = es.search(
        index=alias("knowledge"),
        query={"bool": {"filter": [{"term": {"knowledge_id": knowledge_id}}, {"term": {"team_id": curator.team_id}}]}},
        sort=[{"version": "desc"}],
        size=1,
    )
    if not resp["hits"]["hits"]:
        raise ReviewError("not found")
    prior = resp["hits"]["hits"][0]["_source"]
    v = prior["version"] + 1
    doc = {
        **prior,
        "version": v,
        "version_id": f"{knowledge_id}@{v}",
        "status": KnowledgeStatus.revoked.value,
        "derived_from": prior["version_id"],
        "tags": [*prior.get("tags", []), f"revoked:{reason[:80]}"],
    }
    es.create(index=alias("knowledge"), id=doc["version_id"], document=doc, refresh="wait_for")
    return doc
