"""Assessment persistence in ehr-assessments.

The assessment ID is derived from the run ID, so a replayed persist node (LangGraph may re-run a
node on resume) re-creates the same document: `create` + content comparison makes it idempotent.
Lifecycle transitions (Phase 3) use optimistic concurrency on this document.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from elasticsearch import ConflictError, Elasticsearch, NotFoundError

from elastic_handover.es.indices import alias
from elastic_handover.models import Lifecycle, Scope


class AssessmentConflict(RuntimeError):
    pass


def assessment_id_for(run_id: str, revision: int = 1) -> str:
    return f"asm-{run_id}-r{revision}"


def create_assessment(es: Elasticsearch, doc: dict[str, Any]) -> dict[str, Any]:
    _id = doc["assessment_id"]
    try:
        es.create(index=alias("assessments"), id=_id, document=doc, refresh="wait_for")
    except ConflictError:
        existing = es.get(index=alias("assessments"), id=_id)["_source"]
        comparable = {k: v for k, v in existing.items() if k not in ("created_at", "updated_at")}
        if comparable != {k: v for k, v in doc.items() if k not in ("created_at", "updated_at")}:
            raise AssessmentConflict(f"{_id} already exists with different content") from None
        return existing
    return doc


def build_assessment_doc(
    *,
    run_id: str,
    scope: Scope,
    readiness: str,
    manifest_hash: str,
    requirement_version: int,
    out_hash: str,
    submitted_by: str,
    criteria: list[dict[str, Any]],
    payload: dict[str, Any],
    policy_id: str,
    policy_version: str,
    revision: int = 1,
) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    return {
        "assessment_id": assessment_id_for(run_id, revision),
        "revision": revision,
        "run_id": run_id,
        "team_id": scope.team_id,
        "customer_id": scope.customer_id,
        "engagement_id": scope.engagement_id,
        "readiness": readiness,
        "lifecycle": Lifecycle.draft.value,
        "manifest_hash": manifest_hash,
        "policy_id": policy_id,
        "policy_version": policy_version,
        "requirement_version": requirement_version,
        "output_revision": 1,
        "output_hash": out_hash,
        "submitted_by": submitted_by,
        "created_at": now,
        "updated_at": now,
        "criteria": [
            {"criterion_id": c["criterion_id"], "mandatory": c["mandatory"], "status": c["status"]} for c in criteria
        ],
        "payload": payload,
        "synthetic": True,
    }


def get_assessment(es: Elasticsearch, assessment_id: str, scope: Scope) -> dict[str, Any] | None:
    try:
        doc = es.get(index=alias("assessments"), id=assessment_id)
    except NotFoundError:
        return None
    src = doc["_source"]
    if (src["team_id"], src["customer_id"], src["engagement_id"]) != (
        scope.team_id,
        scope.customer_id,
        scope.engagement_id,
    ):
        return None  # never reveal another engagement's assessment
    return {**src, "_seq_no": doc["_seq_no"], "_primary_term": doc["_primary_term"]}


def list_assessments(es: Elasticsearch, scope: Scope, size: int = 50) -> list[dict[str, Any]]:
    resp = es.search(
        index=alias("assessments"),
        query={
            "bool": {
                "filter": [
                    {"term": {"team_id": scope.team_id}},
                    {"term": {"customer_id": scope.customer_id}},
                    {"term": {"engagement_id": scope.engagement_id}},
                ]
            }
        },
        sort=[{"created_at": "desc"}],
        size=size,
        source_excludes=["payload"],
    )
    return [h["_source"] for h in resp["hits"]["hits"]]
