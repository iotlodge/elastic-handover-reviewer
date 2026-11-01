"""Integration tests against the configured Elasticsearch (local docker or cloud profile).

Run with `make test-es` after `make up bootstrap setup-indices seed`.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime

import pytest
from elasticsearch import ApiError, AuthorizationException, BadRequestError, ConflictError

from elastic_handover.auth import AuthorizationError, authorize_engagement
from elastic_handover.config import get_settings
from elastic_handover.es import retrieval as retrieval_mod
from elastic_handover.es.client import es_client
from elastic_handover.es.indices import alias, concrete, data_stream_name, scope_alias
from elastic_handover.es.retrieval import EvidenceRetrieval
from elastic_handover.es.seed import VersionIdentityError, seed

pytestmark = pytest.mark.es


@pytest.fixture(scope="module")
def app_es():
    try:
        es = es_client("app")
        es.info()
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"Elasticsearch not reachable for profile {get_settings().profile}: {exc}")
    return es


@pytest.fixture(scope="module")
def setup_es(app_es):
    return es_client("setup")


@pytest.fixture(scope="module")
def seeded(setup_es, fx):
    return seed(setup_es, fx)


@pytest.fixture
def retrieval(app_es, seeded):
    return EvidenceRetrieval(app_es)


def test_reseed_is_idempotent(setup_es, fx, seeded):
    again = seed(setup_es, fx)
    assert sum(again.created.values()) == 0
    assert again.unchanged == {"engagements": 8, "criteria": 88, "artifacts": len(fx.artifacts), "knowledge": 6}


def test_existing_version_cannot_be_overwritten(setup_es, fx, seeded):
    original = fx.artifacts[0]
    tampered = original.model_copy(update={"title": "rewritten history"})
    with pytest.raises(VersionIdentityError):
        seed(setup_es, dataclasses.replace(fx, engagements=[], criteria=[], knowledge=[], artifacts=[tampered]))


def test_manifest_is_complete_with_pagination(retrieval, fx, monkeypatch):
    monkeypatch.setattr(retrieval_mod, "PAGE_SIZE", 4)
    for e in fx.engagements:
        got = retrieval.artifacts(e.scope)
        assert sorted(a.version_id for a in got) == sorted(a.version_id for a in fx.artifacts_for(e.engagement_id))
        assert got == sorted(fx.artifacts_for(e.engagement_id), key=lambda a: a.version_id)
        assert len(retrieval.criteria(e.scope)) == 11


def test_t06_foreign_runbook_never_retrieved(retrieval, app_es, fx):
    halv3 = fx.engagement("ENG-HALV-003")
    query = "operational runbook telemetry snapshot restore incident response ILM"
    # Control: without scope the foreign runbook is the obvious match, so isolation is meaningful.
    unscoped = app_es.search(index=alias("artifacts"), query={"match": {"content": query}}, size=20)
    assert "ENG-KEST-002-RUN@1" in {h["_source"]["version_id"] for h in unscoped["hits"]["hits"]}

    passages = retrieval.search_passages(halv3.scope, query, k=20)
    assert passages, "own-engagement passages should still be found"
    assert all(p.version_id.startswith("ENG-HALV-003-") for p in passages)
    assert all(p.evidence_type != "operational_runbook" for p in passages)
    assert all(a.engagement_id == "ENG-HALV-003" for a in retrieval.artifacts(halv3.scope))


def test_filtered_alias_is_defense_in_depth(app_es):
    phrase = {"match_phrase": {"content": "kest-telemetry-prod"}}
    resp = app_es.search(index=scope_alias("C-HALV"), query=phrase)
    assert resp["hits"]["total"]["value"] == 0
    resp = app_es.search(index=scope_alias("C-KEST"), query=phrase)
    assert resp["hits"]["total"]["value"] > 0


def test_relevance_text_is_not_dsl(retrieval, fx):
    scope = fx.engagement("ENG-HALV-001").scope
    for hostile in ['{"match_all": {}}', "*:*", "customer_id:C-KEST OR engagement_id:*"]:
        for p in retrieval.search_passages(scope, hostile, k=20):
            assert p.version_id.startswith("ENG-HALV-001-")


def test_only_approved_unexpired_team_knowledge(retrieval):
    now = datetime(2026, 6, 30, 12, tzinfo=UTC)
    got = {k.version_id for k in retrieval.approved_knowledge("T-PSE-1", now, k=20)}
    assert got == {"K-001@1", "K-002@1"}
    got = {k.version_id for k in retrieval.approved_knowledge("T-PSE-1", now, "runbook telemetry outline", k=20)}
    assert "K-003@1" not in got and "K-101@1" not in got


def test_app_key_least_privilege(app_es):
    with pytest.raises(AuthorizationException):
        app_es.delete(index=alias("artifacts"), id="ENG-HALV-001-SOW@1")
    with pytest.raises(AuthorizationException):
        app_es.indices.delete(index=concrete("artifacts"))
    with pytest.raises(AuthorizationException):
        app_es.indices.put_index_template(name="ehr-evil", index_patterns=["ehr-evil-*"])
    with pytest.raises(AuthorizationException):
        app_es.search(index=".security-7")
    # wildcards resolve only to authorized indices, so system indices are simply invisible
    assert app_es.search(index=".security*", allow_no_indices=True)["hits"]["total"]["value"] == 0


def test_strict_mapping_rejects_malformed_record(app_es):
    with pytest.raises(BadRequestError, match="strict_dynamic_mapping"):
        app_es.index(index=alias("artifacts"), id="bad@1", document={"artifact_id": "bad", "model_confidence": 0.99})


def test_run_events_data_stream_is_append_only(app_es):
    eid = f"it-{uuid.uuid4().hex[:12]}"
    doc = {"@timestamp": "2026-06-30T12:00:00Z", "run_id": "integration-test", "event_id": eid,
           "stage": "integration-test", "event": "probe", "synthetic": True}
    created = app_es.create(index=data_stream_name(), id=eid, document=doc, refresh="wait_for")
    assert created["result"] == "created"
    with pytest.raises((ConflictError, ApiError)):
        app_es.create(index=data_stream_name(), id=eid, document=doc)
    with pytest.raises((BadRequestError, AuthorizationException)):
        app_es.index(index=data_stream_name(), id=eid, document=doc, op_type="index")


def test_optimistic_concurrency_on_assessments(app_es):
    idx = alias("assessments")
    doc = {"assessment_id": "it-occ", "revision": 1, "engagement_id": "ENG-HALV-001", "team_id": "T-PSE-1",
           "customer_id": "C-HALV", "lifecycle": "awaiting_approval", "synthetic": True}
    app_es.index(index=idx, id="it-occ", document=doc, refresh="wait_for")
    cur = app_es.get(index=idx, id="it-occ")
    seq, term = cur["_seq_no"], cur["_primary_term"]
    app_es.index(index=idx, id="it-occ", document={**doc, "lifecycle": "approved"},
                 if_seq_no=seq, if_primary_term=term)
    with pytest.raises(ConflictError):  # a second writer holding the stale version must fail
        app_es.index(index=idx, id="it-occ", document={**doc, "lifecycle": "rejected"},
                     if_seq_no=seq, if_primary_term=term)
    assert app_es.get(index=idx, id="it-occ")["_source"]["lifecycle"] == "approved"


def test_authorization_scopes(retrieval, fx):
    rui, kai, mara = fx.user("u-rui"), fx.user("u-kai"), fx.user("u-mara")
    kest = retrieval.get_engagement("ENG-KEST-001")
    with pytest.raises(AuthorizationError):
        authorize_engagement(rui, kest)  # same team, customer not assigned
    with pytest.raises(AuthorizationError):
        authorize_engagement(kai, retrieval.get_engagement("ENG-HALV-001"))  # other team
    assert authorize_engagement(mara, kest).engagement_id == "ENG-KEST-001"
    assert retrieval.get_engagement("ENG-DOES-NOT-EXIST") is None
