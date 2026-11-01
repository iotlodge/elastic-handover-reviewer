"""Baseline workflow (§14): minimal retrieval plus ONE assessment call, persisted as an internal draft.

    authorize -> freeze_manifest -> assess -> persist

Deliberately absent (added by the hardened variant in Phase 3): critic, deterministic gate,
validation-driven repair, human approval interrupt, export. Access controls, synthetic-only inputs
and scoped retrieval are preserved. The baseline cannot release anything: it only writes drafts.

State holds raw records; prompts are formatted inside the node. Side effects (events, persist)
are idempotent so a replay after resume is safe.
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypedDict

from elasticsearch import Elasticsearch
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from elastic_handover.assessment import (
    ModelAssessment,
    load_prompt,
    output_hash,
    render_evidence_packet,
    resolve_citations,
)
from elastic_handover.auth import authorize_engagement
from elastic_handover.config import Settings, get_settings
from elastic_handover.es.retrieval import EvidenceRetrieval
from elastic_handover.events import RunEvents
from elastic_handover.llm import ModelCallError, get_spec, structured_call
from elastic_handover.manifest import freeze_manifest
from elastic_handover.models import POLICY_ID, POLICY_VERSION, Scope, User
from elastic_handover.provenance import code_revision, lock_fingerprint
from elastic_handover.store import build_assessment_doc, create_assessment

VARIANT = "baseline"
PROMPT_NAME = "assess_baseline.v1"


class BaselineState(TypedDict, total=False):
    run_id: str
    engagement_id: str
    user_id: str
    model_key: str
    clock: str
    scope: dict
    manifest: dict
    criteria: list[dict]
    artifacts: list[dict]
    model_output: dict
    usage: dict
    prompt_version: str
    error: dict
    assessment_id: str


@dataclass
class Deps:
    es: Elasticsearch
    users: dict[str, User]
    settings: Settings
    # Test/evaluation hook: transforms model output at the validation boundary (T08 mutations).
    output_mutator: Any = None


def build_graph(deps: Deps, checkpointer=None):
    retrieval = EvidenceRetrieval(deps.es)

    def events(state: BaselineState) -> RunEvents:
        scope = Scope(**state["scope"]) if state.get("scope") else None
        return RunEvents(deps.es, state["run_id"], scope, VARIANT)

    def authorize(state: BaselineState) -> dict:
        user = deps.users.get(state["user_id"])
        engagement = retrieval.get_engagement(state["engagement_id"])
        if user is None or engagement is None:
            # Same message for unknown engagement and unauthorized user: no existence oracle.
            raise PermissionError("not authorized for this engagement")
        scope = authorize_engagement(user, engagement)
        RunEvents(deps.es, state["run_id"], scope, VARIANT).emit(
            "authorize", "authorized", detail={"user_id": user.user_id}
        )
        return {"scope": scope.model_dump()}

    def freeze(state: BaselineState) -> dict:
        scope = Scope(**state["scope"])
        artifacts = retrieval.artifacts(scope)
        criteria = retrieval.criteria(scope)
        manifest = freeze_manifest(scope.engagement_id, artifacts)
        events(state).emit(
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

    def assess(state: BaselineState) -> dict:
        from elastic_handover.models import Artifact, Criterion

        scope = Scope(**state["scope"])
        engagement = retrieval.get_engagement(scope.engagement_id)
        assert engagement is not None and engagement.scope == scope
        artifacts = [Artifact.model_validate(a) for a in state["artifacts"]]
        criteria = [Criterion.model_validate(c) for c in state["criteria"]]
        prompt = load_prompt(PROMPT_NAME)
        user_msg = render_evidence_packet(engagement, criteria, artifacts, datetime.fromisoformat(state["clock"]))
        spec = get_spec(state["model_key"])
        ev = events(state)
        ev.emit(
            "assess",
            "model_call_started",
            model_provider=spec.provider,
            model_id=spec.model_id,
            prompt_version=prompt.version,
        )
        try:
            result = structured_call(spec, prompt.text, user_msg, ModelAssessment, deps.settings)
        except ModelCallError as exc:
            ev.emit(
                "assess",
                "model_call_failed",
                status="error",
                error_type=exc.kind,
                model_provider=spec.provider,
                model_id=spec.model_id,
                message=str(exc)[:500],
            )
            return {
                "error": {"stage": "assess", "kind": exc.kind, "message": str(exc)[:500]},
                "prompt_version": prompt.version,
            }
        ev.emit(
            "assess",
            "model_call_completed",
            model_provider=spec.provider,
            model_id=spec.model_id,
            prompt_version=prompt.version,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            latency_ms=result.latency_ms,
            detail={"served_model": result.served_model, "request_id": result.request_id, "cost_usd": result.cost_usd},
        )
        return {
            "model_output": result.output.model_dump(mode="json"),
            "usage": result.usage(),
            "prompt_version": prompt.version,
        }

    def persist(state: BaselineState) -> dict:
        from elastic_handover.models import Artifact, Criterion

        scope = Scope(**state["scope"])
        ev = events(state)
        if state.get("error"):
            ev.emit(
                "persist",
                "run_failed",
                status="error",
                error_type=state["error"]["kind"],
                message="no draft persisted: recoverable system error, not an evidence finding",
            )
            return {}
        output = ModelAssessment.model_validate(state["model_output"])
        if deps.output_mutator is not None:
            output = deps.output_mutator(output)
        artifacts = [Artifact.model_validate(a) for a in state["artifacts"]]
        criteria = [Criterion.model_validate(c) for c in state["criteria"]]
        assessed, checks = resolve_citations(output, artifacts, criteria)
        settings = deps.settings
        payload = {
            "variant": VARIANT,
            "summary": output.summary,
            "declared_readiness": output.readiness,
            "criteria": [c.model_dump(mode="json") for c in assessed],
            "citation_checks": [c.__dict__ for c in checks],
            "raw_output": output.model_dump(mode="json"),
            "usage": state["usage"],
            "prompt_version": state["prompt_version"],
            "provenance": {
                "code_revision": code_revision(),
                "lock_fingerprint": lock_fingerprint(),
                "clock": state["clock"],
                "retrieval": {"mode": "exact_scoped_full_manifest", "relevance_search": False},
                "settings_profile": settings.profile,
            },
            "manifest": state["manifest"],
        }
        doc = build_assessment_doc(
            run_id=state["run_id"],
            scope=scope,
            readiness=output.readiness,
            manifest_hash=state["manifest"]["manifest_hash"],
            requirement_version=criteria[0].requirement_version if criteria else 0,
            out_hash=output_hash(output),
            submitted_by=state["user_id"],
            criteria=[c.model_dump(mode="json") for c in assessed],
            payload=payload,
            policy_id=POLICY_ID,
            policy_version=POLICY_VERSION,
        )
        create_assessment(deps.es, doc)
        invalid = sum(1 for c in checks if not c.valid)
        ev.emit(
            "persist",
            "draft_persisted",
            detail={
                "assessment_id": doc["assessment_id"],
                "readiness": output.readiness,
                "citations": len(checks),
                "invalid_citations": invalid,
                "lifecycle": "draft",
            },
        )
        return {"assessment_id": doc["assessment_id"]}

    transient = RetryPolicy(max_attempts=3, initial_interval=1.0, retry_on=(ConnectionError, TimeoutError))
    builder = (
        StateGraph(BaselineState)
        .add_node("authorize", authorize)
        .add_node("freeze_manifest", freeze, retry_policy=transient)
        .add_node("assess", assess)
        .add_node("persist", persist, retry_policy=transient)
        .add_edge(START, "authorize")
        .add_edge("authorize", "freeze_manifest")
        .add_edge("freeze_manifest", "assess")
        .add_edge("assess", "persist")
        .add_edge("persist", END)
    )
    return builder.compile(checkpointer=checkpointer)


def open_checkpointer(settings: Settings | None = None) -> SqliteSaver:
    settings = settings or get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.checkpoint_path, check_same_thread=False)
    return SqliteSaver(conn)


def run_baseline(
    deps: Deps,
    *,
    engagement_id: str,
    user_id: str,
    model_key: str | None = None,
    run_id: str | None = None,
    clock: datetime | None = None,
    checkpointer=None,
) -> BaselineState:
    settings = deps.settings
    run_id = run_id or f"run-{uuid.uuid4().hex[:16]}"
    graph = build_graph(deps, checkpointer=checkpointer or open_checkpointer(settings))
    return graph.invoke(
        {
            "run_id": run_id,
            "engagement_id": engagement_id,
            "user_id": user_id,
            "model_key": model_key or settings.assessor_model,
            "clock": (clock or settings.clock).isoformat(),
        },
        {"configurable": {"thread_id": run_id}},
    )
