"""Baseline graph, ingestion and web/API authorization against Elasticsearch, with the model stubbed.

No provider calls are made here: `structured_call` is replaced with a deterministic fake.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import elastic_handover.graph.baseline as baseline_mod
from elastic_handover.assessment import ModelAssessment
from elastic_handover.auth import AuthorizationError, load_users
from elastic_handover.config import get_settings
from elastic_handover.es.client import es_client
from elastic_handover.es.indices import alias, data_stream_name
from elastic_handover.ingest import ArtifactSubmission, IngestError, ingest_version
from elastic_handover.llm import CallResult, ModelCallError
from elastic_handover.store import get_assessment

pytestmark = pytest.mark.es


@pytest.fixture(scope="module")
def es():
    try:
        c = es_client("app")
        c.info()
        return c
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"Elasticsearch unavailable: {exc}")


@pytest.fixture(scope="module")
def users():
    return load_users(get_settings().fixtures_dir / "team.json")


def _fake_output(fx, eid):
    return ModelAssessment.model_validate({
        "readiness": "ready", "summary": "stub",
        "criteria": [{"criterion_id": c.criterion_id, "status": "satisfied",
                      "claims": [{"claim_id": f"{c.criterion_id}-1", "kind": "observation", "text": "stub",
                                  "source_refs": [{"version_id": "ENG-HALV-001-SOW@1", "excerpt": "Signed by the customer sponsor"}],
                                  "supports": []}],
                      "contradictions": [], "missing_evidence": [], "recommended_next_action": None,
                      "responsible_owner": None} for c in fx.criteria_for(eid)],
    })


@pytest.fixture
def stub_model(monkeypatch, fx):
    calls = []

    def fake(spec, system, user, model, settings=None):
        calls.append(user)
        return CallResult(output=_fake_output(fx, "ENG-HALV-001"), spec=spec, served_model=spec.model_id,
                          request_id="stub", input_tokens=10, output_tokens=10, latency_ms=1)

    monkeypatch.setattr(baseline_mod, "structured_call", fake)
    return calls


def _deps(es, users, **kw):
    return baseline_mod.Deps(es=es, users=users, settings=get_settings(), **kw)


def _ckpt(tmp_path):
    import sqlite3

    from langgraph.checkpoint.sqlite import SqliteSaver
    return SqliteSaver(sqlite3.connect(tmp_path / "ckpt.sqlite", check_same_thread=False))


def test_baseline_graph_persists_scoped_draft(es, users, stub_model, tmp_path):
    state = baseline_mod.run_baseline(_deps(es, users), engagement_id="ENG-HALV-001", user_id="u-ada",
                                      model_key="claude-haiku-5-5", checkpointer=_ckpt(tmp_path))
    assert state["assessment_id"] == f"asm-{state['run_id']}-r1"
    prompt = stub_model[0]
    assert "ENG-HALV-001-SOW@1" in prompt and "ENG-KEST" not in prompt and "ENG-BRWT" not in prompt
    from elastic_handover.es.retrieval import EvidenceRetrieval
    eng = EvidenceRetrieval(es).get_engagement("ENG-HALV-001")
    doc = get_assessment(es, state["assessment_id"], eng.scope)
    assert doc["lifecycle"] == "draft" and doc["readiness"] == "ready"
    assert doc["payload"]["variant"] == "baseline"
    assert all(c["valid"] for c in doc["payload"]["citation_checks"])
    # a different engagement scope never sees it
    other = EvidenceRetrieval(es).get_engagement("ENG-HALV-002")
    assert get_assessment(es, state["assessment_id"], other.scope) is None
    es_client("setup").indices.refresh(index=data_stream_name())  # events are near-real-time; make them searchable
    events = es.search(index=data_stream_name(), query={"term": {"run_id": state["run_id"]}}, size=50)["hits"]["hits"]
    assert [e["_source"]["event"] for e in sorted(events, key=lambda h: h["_source"]["@timestamp"])] == [
        "authorized", "manifest_frozen", "model_call_started", "model_call_completed", "draft_persisted"]


def test_persist_replay_is_idempotent(es, users, stub_model, tmp_path):
    from elastic_handover.store import create_assessment

    state = baseline_mod.run_baseline(_deps(es, users), engagement_id="ENG-HALV-001", user_id="u-ada",
                                      model_key="claude-haiku-5-5", checkpointer=_ckpt(tmp_path))
    doc = es.get(index=alias("assessments"), id=state["assessment_id"])["_source"]
    create_assessment(es, {**doc, "updated_at": "2030-01-01T00:00:00Z"})  # replayed write: no error, no change
    from elastic_handover.store import AssessmentConflict
    with pytest.raises(AssessmentConflict):
        create_assessment(es, {**doc, "readiness": "not_ready"})


@pytest.mark.parametrize(("user_id", "eid"), [("u-rui", "ENG-KEST-001"), ("u-kai", "ENG-HALV-001"), ("u-ada", "ENG-NOPE")])
def test_unauthorized_run_rejected_before_any_model_call(es, users, stub_model, tmp_path, user_id, eid):
    with pytest.raises(PermissionError):
        baseline_mod.run_baseline(_deps(es, users), engagement_id=eid, user_id=user_id,
                                  model_key="claude-haiku-5-5", checkpointer=_ckpt(tmp_path))
    assert stub_model == []


def test_provider_outage_is_recoverable_error_not_finding(es, users, monkeypatch, tmp_path):
    def down(*a, **k):
        raise ModelCallError("provider_unreachable", "simulated outage")

    monkeypatch.setattr(baseline_mod, "structured_call", down)
    state = baseline_mod.run_baseline(_deps(es, users), engagement_id="ENG-HALV-001", user_id="u-ada",
                                      model_key="claude-haiku-5-5", checkpointer=_ckpt(tmp_path))
    assert state["error"]["kind"] == "provider_unreachable" and not state.get("assessment_id")


def test_checkpoint_records_completed_run(es, users, stub_model, tmp_path):
    ck = _ckpt(tmp_path)
    state = baseline_mod.run_baseline(_deps(es, users), engagement_id="ENG-HALV-001", user_id="u-ada",
                                      model_key="claude-haiku-5-5", checkpointer=ck)
    graph = baseline_mod.build_graph(_deps(es, users), checkpointer=ck)
    snap = graph.get_state({"configurable": {"thread_id": state["run_id"]}})
    assert snap.next == () and snap.values["assessment_id"] == state["assessment_id"]


# --------------------------------------------------------------------------- ingestion (isolated engagement)


@pytest.fixture(scope="module")
def ingest_engagement(es):
    """A throwaway engagement for team T-PSE-2 / C-ORIO so demo fixtures are never modified."""
    setup = es_client("setup")
    eid = f"ENG-ORIO-IT{uuid.uuid4().hex[:6].upper()}"
    setup.index(index=alias("engagements"), id=eid, refresh="wait_for", document={
        "engagement_id": eid, "team_id": "T-PSE-2", "customer_id": "C-ORIO", "name": "integration test",
        "summary": "synthetic integration-test engagement", "consultant_id": "u-kai", "delivery_lead_id": "u-kai",
        "requirement_set_id": f"{eid}:handover-v1", "requirement_version": 1, "policy_id": "readiness-policy",
        "policy_version": "1", "template_id": "handover-v1", "template_version": 1,
        "started_at": "2026-01-01T00:00:00Z", "synthetic": True})
    yield eid
    setup.delete_by_query(index=alias("artifacts"), query={"term": {"engagement_id": eid}}, refresh=True)
    setup.delete(index=alias("engagements"), id=eid, refresh="wait_for")


def _sub(eid, content, **kw):
    return ArtifactSubmission(artifact_id=f"{eid}-ISS", evidence_type="known_issues", authority="authoritative",
                              title="Known issues", content=content,
                              effective_at=datetime(2026, 6, 1, tzinfo=UTC),
                              facts=[{"key": "open_blockers", "number": kw.get("blockers", 0)}])


def test_ingest_versions_supersede_and_idempotency(es, users, ingest_engagement):
    eid, kai = ingest_engagement, users["u-kai"]
    v1, created = ingest_version(es, kai, eid, _sub(eid, "# Issues\n\n## Blockers\nNone.\n"))
    assert created and v1.version == 1 and v1.customer_id == "C-ORIO" and "SYNTHETIC" in v1.content
    same, created = ingest_version(es, kai, eid, _sub(eid, "# Issues\n\n## Blockers\nNone.\n"))
    assert not created and same.version_id == v1.version_id
    v2, created = ingest_version(es, kai, eid, _sub(eid, "# Issues\n\n## Blockers\nKI-9 open.\n", blockers=1))
    assert created and v2.version == 2 and v2.supersedes == v1.version_id
    old = es.get(index=alias("artifacts"), id=v1.version_id)["_source"]
    assert old["status"] == "superseded" and old["content_hash"] == v1.content_hash  # content untouched


def test_ingest_rejects_foreign_users_and_bad_ids(es, users, ingest_engagement):
    eid = ingest_engagement
    with pytest.raises(AuthorizationError):
        ingest_version(es, users["u-ada"], eid, _sub(eid, "# x\n"))  # other team
    with pytest.raises(AuthorizationError):
        ingest_version(es, users["u-ines"], "ENG-HALV-001", _sub("ENG-HALV-001", "# x\n"))  # curator, no customers
    bad = _sub(eid, "# x\n").model_copy(update={"artifact_id": "ENG-HALV-001-ISS"})
    with pytest.raises(IngestError):
        ingest_version(es, users["u-kai"], eid, bad)
    with pytest.raises(ValidationError):  # scope fields cannot even be submitted
        ArtifactSubmission.model_validate({**_sub(eid, "# x").model_dump(), "customer_id": "C-HALV"})


# --------------------------------------------------------------------------- web/API


@pytest.fixture(scope="module")
def client():
    from elastic_handover.web.app import app
    return TestClient(app)


def _bearer(user_id):
    from elastic_handover.web.app import sign
    return {"Authorization": f"Bearer {sign(user_id)}"}


def test_api_requires_auth_and_rejects_forgery(client):
    assert client.get("/api/engagements").status_code == 401
    assert client.get("/api/engagements", headers={"Authorization": "Bearer u-mara.forged"}).status_code == 401


def test_api_lists_only_authorized_engagements(client):
    ids = {e["engagement_id"] for e in client.get("/api/engagements", headers=_bearer("u-rui")).json()}
    assert ids == {"ENG-HALV-001", "ENG-HALV-002", "ENG-HALV-003", "ENG-BRWT-001", "ENG-BRWT-002", "ENG-BRWT-003"}
    assert client.get("/api/engagements", headers=_bearer("u-ines")).json() == []


@pytest.mark.parametrize("path", [
    "/api/engagements/ENG-KEST-001/assessments/anything",
    "/api/engagements/ENG-KEST-001/runs/anything",
    "/engagements/ENG-KEST-001",
    "/engagements/ENG-HALV-001/sources/ENG-KEST-002-RUN@1",
])
def test_direct_api_access_to_foreign_resources_is_404(client, path):
    assert client.get(path, headers=_bearer("u-rui")).status_code == 404


def test_cannot_start_run_for_foreign_engagement(client):
    assert client.post("/api/engagements/ENG-KEST-001/assessments", headers=_bearer("u-rui")).status_code == 404


def test_assessment_view_from_other_engagement_path_is_404(client, es, users, stub_model, tmp_path):
    state = baseline_mod.run_baseline(_deps(es, users), engagement_id="ENG-HALV-001", user_id="u-ada",
                                      model_key="claude-haiku-5-5", checkpointer=_ckpt(tmp_path))
    aid = state["assessment_id"]
    ok = client.get(f"/api/engagements/ENG-HALV-001/assessments/{aid}", headers=_bearer("u-ada"))
    assert ok.status_code == 200 and ok.json()["lifecycle"] == "draft"
    assert client.get(f"/api/engagements/ENG-HALV-002/assessments/{aid}", headers=_bearer("u-ada")).status_code == 404
    page = client.get(f"/engagements/ENG-HALV-001/assessments/{aid}", headers=_bearer("u-ada"))
    assert "INTERNAL DRAFT" in page.text and "not customer acceptance" in page.text
