"""Trust controls: validation, bounded repair, critic, approval interrupt, concurrency, export,
invalidation and scoped knowledge. Models are stubbed (no provider calls, no cost).

Integration tests run on a throwaway clone of ENG-HALV-001 so demo data is never modified.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime

import pytest

import elastic_handover.graph.hardened as hmod
from elastic_handover.assessment import ModelAssessment
from elastic_handover.critic import CriticReport, interpret
from elastic_handover.llm import CallResult, ModelCallError
from elastic_handover.models import CriterionStatus
from elastic_handover.pack import render_pack
from elastic_handover.policy import evaluate_criterion
from elastic_handover.validation import CriticVerdict, finalize, validate

# --------------------------------------------------------------------------- helpers


def _excerpt(artifact) -> str:
    for line in artifact.content.splitlines():
        line = line.strip()
        if line and not line.startswith(("#", ">")):
            return line
    raise AssertionError(artifact.version_id)


def good_output(criteria, artifacts, gate, *, bad_excerpt_for: str | None = None, status_override=None) -> ModelAssessment:
    by_v = {a.version_id: a for a in artifacts}
    crit = []
    for c in criteria:
        g = gate[c.criterion_id]
        claims = []
        for i, v in enumerate(g.used_versions[:1], 1):
            ex = _excerpt(by_v[v])
            if c.criterion_id == bad_excerpt_for:
                ex = "this sentence does not exist in the document"
            claims.append({"claim_id": f"{c.criterion_id}-{i}", "kind": "observation", "text": f"evidence for {c.title}",
                           "source_refs": [{"version_id": v, "excerpt": ex}], "supports": []})
        crit.append({"criterion_id": c.criterion_id,
                     "status": (status_override or {}).get(c.criterion_id, g.status.value),
                     "claims": claims, "contradictions": [], "missing_evidence": [],
                     "recommended_next_action": None, "responsible_owner": None})
    return ModelAssessment.model_validate({"readiness": "ready", "summary": "stub", "criteria": crit})


def _gate(fx, eid, clock):
    eng = fx.engagement(eid)
    return {c.criterion_id: evaluate_criterion(c, fx.artifacts_for(eid), clock, {eng.delivery_lead_id})
            for c in fx.criteria_for(eid)}


# --------------------------------------------------------------------------- unit: validation & critic


def test_validation_accepts_good_output(fx, clock):
    eid = "ENG-HALV-001"
    gate = _gate(fx, eid, clock)
    out = good_output(fx.criteria_for(eid), fx.artifacts_for(eid), gate)
    rep = validate(out, gate, fx.criteria_for(eid), fx.artifacts_for(eid), [])
    assert rep.defects == [] and all(rep.checks.values())


def test_validation_flags_disagreement_bad_citation_and_missing_support(fx, clock):
    eid = "ENG-BRWT-001"
    gate = _gate(fx, eid, clock)
    out = good_output(fx.criteria_for(eid), fx.artifacts_for(eid), gate, bad_excerpt_for="C01",
                      status_override={"C10": "conflicting"})
    rep = validate(out, gate, fx.criteria_for(eid), fx.artifacts_for(eid), [])
    codes = {(d.code, d.criterion_id) for d in rep.defects}
    assert ("status_disagreement", "C10") in codes
    assert ("invalid_citation", "C01") in codes
    assert ("satisfied_without_support", "C01") in codes
    assert not rep.checks["citations_resolve"] and not rep.checks["status_agrees_with_gate"]


def test_finalize_takes_status_from_gate_and_removes_bad_claims(fx, clock):
    eid = "ENG-BRWT-001"
    gate = _gate(fx, eid, clock)
    out = good_output(fx.criteria_for(eid), fx.artifacts_for(eid), gate, bad_excerpt_for="C01",
                      status_override={"C05": "satisfied", "C10": "conflicting"})
    rep = validate(out, gate, fx.criteria_for(eid), fx.artifacts_for(eid), [])
    crit, findings, blocking = finalize(out, gate, fx.criteria_for(eid), fx.artifacts_for(eid), rep, {})
    st = {c.criterion_id: c.status for c in crit}
    assert st["C05"] is CriterionStatus.unsatisfied and st["C10"] is CriterionStatus.satisfied  # gate wins both ways
    c01 = next(c for c in crit if c.criterion_id == "C01")
    assert c01.claims == [] and blocking  # removed claim leaves C01 unsupported -> blocks approval
    assert any(f["code"] == "invalid_citation" and f["action"] == "claim removed from pack" for f in findings)


def _critic_case(fx, clock, policy):
    eid = "ENG-HALV-001"
    gate = _gate(fx, eid, clock)
    out = good_output(fx.criteria_for(eid), fx.artifacts_for(eid), gate)
    rep = validate(out, gate, fx.criteria_for(eid), fx.artifacts_for(eid),
                   [CriticVerdict("C03-1", "unsupported", "excerpt says nothing about topology")])
    return finalize(out, gate, fx.criteria_for(eid), fx.artifacts_for(eid), rep, {}, policy)


def test_flag_policy_keeps_critic_doubted_claim_marked_disputed(fx, clock):
    crit, findings, blocking = _critic_case(fx, clock, "flag")
    c03 = next(c for c in crit if c.criterion_id == "C03")
    assert [cl.claim_id for cl in c03.claims] == ["C03-1"] and c03.claims[0].disputed
    assert "excerpt says nothing" in c03.claims[0].dispute_reason and not blocking
    assert any(f["action"] == "kept; marked disputed for reviewer" for f in findings)


def test_remove_policy_drops_critic_doubted_claim(fx, clock):
    crit, _f, blocking = _critic_case(fx, clock, "remove")
    assert next(c for c in crit if c.criterion_id == "C03").claims == [] and blocking


def test_flag_policy_still_removes_deterministic_failures(fx, clock):
    eid = "ENG-BRWT-001"
    gate = _gate(fx, eid, clock)
    out = good_output(fx.criteria_for(eid), fx.artifacts_for(eid), gate, bad_excerpt_for="C01")
    rep = validate(out, gate, fx.criteria_for(eid), fx.artifacts_for(eid), [])
    crit, _f, blocking = finalize(out, gate, fx.criteria_for(eid), fx.artifacts_for(eid), rep, {}, "flag")
    assert next(c for c in crit if c.criterion_id == "C01").claims == [] and blocking


def test_repair_is_not_spent_on_critic_opinions_under_flag_policy():
    from elastic_handover.validation import repair_worthy

    defects = [{"code": "critic_unsupported"}, {"code": "critic_overstated"}, {"code": "invalid_citation"}]
    assert [d["code"] for d in repair_worthy(defects, "flag")] == ["invalid_citation"]
    assert len(repair_worthy(defects, "remove")) == 3


def test_critic_choice_is_allow_listed_and_independent():
    from elastic_handover.config import ConfigError, Settings, check_critic

    s = Settings()
    assert check_critic(s, "gpt-5.4-mini") == "gpt-5.4-mini"
    assert check_critic(s, None) == s.critic_model
    for bad in ("claude-haiku-5-5", "gpt-5.4", "gpt-99"):
        with pytest.raises(ConfigError):
            check_critic(s, bad)


def test_critic_contradictions_must_reference_manifest(fx, clock):
    eid = "ENG-BRWT-001"
    out = good_output(fx.criteria_for(eid), fx.artifacts_for(eid), _gate(fx, eid, clock))
    report = CriticReport.model_validate({"claim_verdicts": [
        {"claim_id": "C01-1", "verdict": "supported", "reason": "ok"},
        {"claim_id": "ghost-1", "verdict": "unsupported", "reason": "?"}],
        "missed_contradictions": [
            {"criterion_id": "C05", "version_ids": ["ENG-BRWT-001-NOTE-2@1", "ENG-BRWT-001-TST-SEARCH@1"],
             "description": "note says all passed; suite failed 3"},
            {"criterion_id": "C05", "version_ids": ["ENG-KEST-002-RUN@1", "ENG-BRWT-001-TST-SEARCH@1"],
             "description": "foreign"}]})
    verdicts, accepted, rejected = interpret(report, out, {a.version_id for a in fx.artifacts_for(eid)})
    assert [v.claim_id for v in verdicts] == ["C01-1"]
    assert len(accepted["C05"]) == 1 and "NOTE-2" in accepted["C05"][0]
    assert {r["kind"] for r in rejected} == {"verdict_for_unknown_claim", "unverifiable_contradiction"}


def test_pack_rendering_is_deterministic(fx, clock):
    eid = "ENG-HALV-001"
    gate = _gate(fx, eid, clock)
    out = good_output(fx.criteria_for(eid), fx.artifacts_for(eid), gate)
    rep = validate(out, gate, fx.criteria_for(eid), fx.artifacts_for(eid), [])
    crit, _f, _b = finalize(out, gate, fx.criteria_for(eid), fx.artifacts_for(eid), rep, {})
    from elastic_handover.models import Readiness
    kw = dict(engagement=fx.engagement(eid), criteria=crit, titles={c.criterion_id: c.title for c in fx.criteria_for(eid)},
              readiness=Readiness.ready, revision=1, manifest_hash="sha256:x", policy_id="p", policy_version="1",
              template_dir=fx.root / "templates")
    t1, h1 = render_pack(**kw)
    t2, h2 = render_pack(**kw)
    assert t1 == t2 and h1 == h2 and "SYNTHETIC DEMONSTRATION PACK" in t1 and "not customer acceptance" in t1


# --------------------------------------------------------------------------- integration (Elasticsearch)


@pytest.fixture(scope="module")
def es():
    from elastic_handover.es.client import es_client
    try:
        c = es_client("app")
        c.info()
        return c
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"Elasticsearch unavailable: {exc}")


@pytest.fixture(scope="module")
def setup_es(es):
    from elastic_handover.es.client import es_client
    return es_client("setup")


@pytest.fixture
def clone(setup_es, fx):
    from elastic_handover.evaluation import _clone_engagement, _drop_clone
    eid = _clone_engagement(setup_es, fx, "ENG-HALV-001")
    yield eid
    _drop_clone(setup_es, eid)


@pytest.fixture(scope="module")
def users():
    from elastic_handover.auth import load_users
    from elastic_handover.config import get_settings
    return load_users(get_settings().fixtures_dir / "team.json")


class Stub:
    """Scripted assessor/critic. `assess` is a list of callables(state_criteria, artifacts, gate) or errors."""

    def __init__(self, es, eid, assess=None, critic_error=False, critic_verdicts=None):
        self.es, self.eid, self.assess, self.critic_error = es, eid, list(assess or []), critic_error
        self.critic_verdicts = critic_verdicts or []
        self.calls: list[str] = []
        self.specs: list[str] = []

    def __call__(self, spec, system, user, model, settings=None):
        from elastic_handover.config import get_settings
        from elastic_handover.es.retrieval import EvidenceRetrieval
        self.calls.append(model.__name__)
        self.specs.append(spec.key)
        if model is CriticReport:
            if self.critic_error:
                raise ModelCallError("provider_unreachable", "critic down")
            out = CriticReport(claim_verdicts=self.critic_verdicts, missed_contradictions=[])
        else:
            r = EvidenceRetrieval(self.es)
            eng = r.get_engagement(self.eid)
            arts, crits = r.artifacts(eng.scope), r.criteria(eng.scope)
            gate = {c.criterion_id: evaluate_criterion(c, arts, get_settings().clock, {eng.delivery_lead_id}) for c in crits}
            make = self.assess.pop(0) if len(self.assess) > 1 else (self.assess[0] if self.assess else None)
            out = make(crits, arts, gate) if make else good_output(crits, arts, gate)
        return CallResult(output=out, spec=spec, served_model=spec.model_id, request_id="stub",
                          input_tokens=100, output_tokens=100, latency_ms=1)


def _deps(es, users, tmp_path):
    from elastic_handover.config import get_settings
    return hmod.Deps(es=es, users=users, settings=get_settings())


def _ck(tmp_path):
    import sqlite3

    from langgraph.checkpoint.sqlite import SqliteSaver
    return SqliteSaver(sqlite3.connect(tmp_path / "ck.sqlite", check_same_thread=False))


def _run(es, users, tmp_path, eid, monkeypatch, user="u-ada", **stub_kw):
    stub = Stub(es, eid, **stub_kw)
    monkeypatch.setattr(hmod, "structured_call", stub)
    ck = _ck(tmp_path)
    state = hmod.run_hardened(_deps(es, users, tmp_path), engagement_id=eid, user_id=user, model_key="claude-haiku-5-5",
                              critic_key="gpt-5.4-nano", checkpointer=ck)
    return state, stub, ck


def _lc(es, aid):
    return es.get(index="ehr-assessments", id=aid)["_source"]["lifecycle"]


@pytest.mark.es
def test_ready_pack_pauses_for_review_then_approve_and_export(es, users, clone, monkeypatch, tmp_path):
    from elastic_handover.review import ReviewError, decide, export

    state, stub, ck = _run(es, users, tmp_path, clone, monkeypatch)
    aid = state["assessment_id"]
    assert state["__interrupt__"] and _lc(es, aid) == "awaiting_approval"
    assert stub.calls == ["ModelAssessment", "CriticReport"]  # no repair needed
    with pytest.raises(ReviewError):
        decide(es, users["u-rui"], clone, aid, "approve", "consultant cannot approve")
    with pytest.raises(ReviewError, match="reason"):
        decide(es, users["u-mara"], clone, aid, "approve", " ")
    with pytest.raises(ReviewError):
        export(es, users["u-mara"], clone, aid, tmp_path)  # nothing approved yet
    rec = decide(es, users["u-mara"], clone, aid, "approve", "complete and supported")
    assert rec["output_hash"] == state["pack_hash"] and rec["manifest_hash"] == state["manifest"]["manifest_hash"]
    final = hmod.resume_hardened(_deps(es, users, tmp_path), state["run_id"], checkpointer=ck)
    assert final["outcome"] == "approve" and _lc(es, aid) == "approved"
    out = export(es, users["u-mara"], clone, aid, tmp_path)
    assert _lc(es, aid) == "exported" and (tmp_path / f"{aid}.md").read_text() == state["pack_text"]
    assert out["export_hash"].startswith("sha256:")
    with pytest.raises(ReviewError, match="already exported"):
        export(es, users["u-tomas"], clone, aid, tmp_path)


@pytest.mark.es
def test_submitter_cannot_review_own_pack(es, users, clone, monkeypatch, tmp_path):
    from elastic_handover.review import ReviewError, decide

    state, _s, _ck = _run(es, users, tmp_path, clone, monkeypatch, user="u-tomas")  # consultant + lead
    with pytest.raises(ReviewError, match="different person"):
        decide(es, users["u-tomas"], clone, state["assessment_id"], "approve", "self-approval")


@pytest.mark.es
def test_concurrent_decisions_exactly_one_wins(es, users, clone, monkeypatch, tmp_path):
    from elastic_handover.review import ReviewError, decide

    state, _s, _ck = _run(es, users, tmp_path, clone, monkeypatch)
    aid, results = state["assessment_id"], []
    barrier = threading.Barrier(2)

    def go(user, decision):
        barrier.wait()
        try:
            results.append(("ok", decide(es, users[user], clone, aid, decision, f"{decision} race")["decision"]))
        except ReviewError as exc:
            results.append(("refused", str(exc)))

    ts = [threading.Thread(target=go, args=a) for a in (("u-mara", "approve"), ("u-tomas", "reject"))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(r[0] for r in results) == ["ok", "refused"]
    winner = next(r[1] for r in results if r[0] == "ok")
    assert _lc(es, aid) == {"approve": "approved", "reject": "rejected"}[winner]


@pytest.mark.es
def test_request_changes_creates_new_revision_and_pauses_again(es, users, clone, monkeypatch, tmp_path):
    from elastic_handover.review import decide

    state, _stub, ck = _run(es, users, tmp_path, clone, monkeypatch)
    decide(es, users["u-mara"], clone, state["assessment_id"], "request_changes", "Add the KT attendee names")
    s2 = hmod.resume_hardened(_deps(es, users, tmp_path), state["run_id"], checkpointer=ck)
    assert _lc(es, state["assessment_id"]) == "changes_requested"
    assert s2["assessment_id"] == f"asm-{state['run_id']}-r2" and s2["__interrupt__"]
    assert _lc(es, s2["assessment_id"]) == "awaiting_approval"
    doc = es.get(index="ehr-assessments", id=s2["assessment_id"])["_source"]
    assert doc["revision"] == 2 and doc["payload"]["reviewer_feedback"] == "Add the KT attendee names"


@pytest.mark.es
def test_bounded_repair_fixes_bad_citation(es, users, clone, monkeypatch, tmp_path):
    bad = lambda c, a, g: good_output(c, a, g, bad_excerpt_for="C03")  # noqa: E731
    good = lambda c, a, g: good_output(c, a, g)  # noqa: E731
    state, stub, _ck = _run(es, users, tmp_path, clone, monkeypatch, assess=[bad, good])
    assert stub.calls == ["ModelAssessment", "CriticReport", "ModelAssessment", "CriticReport"]
    assert [v["attempt"] for v in state["validations"]] == [0, 1]
    assert any(d["code"] == "invalid_citation" for d in state["validations"][0]["defects"])
    assert state["validations"][1]["defects"] == [] and state["__interrupt__"]


@pytest.mark.es
def test_repair_budget_exhausted_blocks_and_stays_draft(es, users, clone, monkeypatch, tmp_path):
    bad = lambda c, a, g: good_output(c, a, g, bad_excerpt_for="C03")  # noqa: E731
    state, stub, _ck = _run(es, users, tmp_path, clone, monkeypatch, assess=[bad])
    assert stub.calls.count("ModelAssessment") == 2  # one repair only
    assert not state.get("__interrupt__") and _lc(es, state["assessment_id"]) == "draft"
    assert state["final"]["readiness"] == "ready" and not state["final"]["checks_passed"]
    assert any(f["code"] == "satisfied_without_support" for f in state["final"]["findings"])


@pytest.mark.es
def test_critic_outage_fails_closed(es, users, clone, monkeypatch, tmp_path):
    state, _s, _ck = _run(es, users, tmp_path, clone, monkeypatch, critic_error=True)
    assert not state.get("__interrupt__") and _lc(es, state["assessment_id"]) == "draft"
    assert any(f["code"] == "critic_unavailable" for f in state["final"]["findings"])


@pytest.mark.es
def test_assessor_outage_is_recoverable_error(es, users, clone, monkeypatch, tmp_path):
    def down(*a, **k):
        raise ModelCallError("provider_unreachable", "down")
    monkeypatch.setattr(hmod, "structured_call", down)
    state = hmod.run_hardened(_deps(es, users, tmp_path), engagement_id=clone, user_id="u-ada",
                              model_key="claude-haiku-5-5", critic_key="gpt-5.4-nano", checkpointer=_ck(tmp_path))
    assert state["outcome"] == "error" and not state.get("assessment_id")


@pytest.mark.es
def test_new_evidence_invalidates_and_blocks_export(es, users, clone, monkeypatch, tmp_path):
    from elastic_handover.ingest import ArtifactSubmission, ingest_version
    from elastic_handover.review import ReviewError, decide, export

    state, _s, _ck = _run(es, users, tmp_path, clone, monkeypatch)
    aid = state["assessment_id"]
    decide(es, users["u-mara"], clone, aid, "approve", "ok")
    ingest_version(es, users["u-ada"], clone, ArtifactSubmission(
        artifact_id=f"{clone}-NOTE-9", evidence_type="note", authority="informal", title="late note",
        content="# late note\n\n## Notes\nCustomer asked a question.\n", effective_at=datetime(2026, 6, 29, tzinfo=UTC)))
    assert _lc(es, aid) == "invalidated"
    with pytest.raises(ReviewError):
        export(es, users["u-mara"], clone, aid, tmp_path)


@pytest.mark.es
def test_approval_refused_when_evidence_changed_while_awaiting(es, users, clone, monkeypatch, tmp_path, setup_es):
    from elastic_handover.review import ReviewError, decide

    state, _s, _ck = _run(es, users, tmp_path, clone, monkeypatch)
    aid = state["assessment_id"]
    # out-of-band change (bypassing ingestion hooks): revoke the runbook directly
    vid = f"{clone}-RUN@1"
    src = setup_es.get(index="ehr-artifacts", id=vid)["_source"]
    setup_es.index(index="ehr-artifacts", id=vid, document={**src, "status": "revoked"}, refresh="wait_for")
    with pytest.raises(ReviewError, match="invalidated"):
        decide(es, users["u-mara"], clone, aid, "approve", "ok")
    assert _lc(es, aid) == "invalidated"


@pytest.mark.es
def test_reconcile_applies_crashed_transition_and_fails_closed_on_conflict(es, users, clone, monkeypatch, tmp_path, setup_es):
    from elastic_handover.es.retrieval import EvidenceRetrieval
    from elastic_handover.review import Inconsistent, ReviewError, decide, export, reconcile

    state, _s, _ck = _run(es, users, tmp_path, clone, monkeypatch)
    aid = state["assessment_id"]
    scope = EvidenceRetrieval(es).get_engagement(clone).scope
    doc = es.get(index="ehr-assessments", id=aid)["_source"]
    # crash after the decision record was written but before the lifecycle moved
    setup_es.index(index="ehr-reviews", id=f"{aid}:review", refresh="wait_for", document={
        "review_id": f"{aid}:review", "assessment_id": aid, "revision": 1, "run_id": doc["run_id"],
        "team_id": doc["team_id"], "customer_id": doc["customer_id"], "engagement_id": clone, "actor_id": "u-mara",
        "actor_role": "delivery_lead", "decision": "approve", "from_lifecycle": "awaiting_approval",
        "to_lifecycle": "approved", "reason": "crash test", "output_hash": doc["output_hash"],
        "manifest_hash": doc["manifest_hash"], "policy_version": doc["policy_version"],
        "decided_at": "2026-06-30T12:00:00Z", "synthetic": True})
    assert reconcile(es, aid, scope).doc["lifecycle"] == "approved"
    # now corrupt: lifecycle says rejected while the authoritative record says approved
    cur = es.get(index="ehr-assessments", id=aid)["_source"]
    setup_es.index(index="ehr-assessments", id=aid, document={**cur, "lifecycle": "rejected"}, refresh="wait_for")
    with pytest.raises(Inconsistent):
        reconcile(es, aid, scope)
    with pytest.raises((Inconsistent, ReviewError)):
        export(es, users["u-mara"], clone, aid, tmp_path)
    with pytest.raises((Inconsistent, ReviewError)):
        decide(es, users["u-tomas"], clone, aid, "reject", "x")


@pytest.mark.es
def test_knowledge_candidates_curation_and_revocation(es, users):
    import uuid

    from elastic_handover.es.retrieval import EvidenceRetrieval
    from elastic_handover.review import ReviewError, approve_knowledge, propose_knowledge_candidate, revoke_knowledge
    rec = {"review_id": f"it-{uuid.uuid4().hex[:8]}:review", "decision": "request_changes",
           "reason": "Halvorsen Freight runbook lacked restore timings; ask for measured restore duration."}
    kid = propose_knowledge_candidate(es, "T-PSE-1", rec)
    r = EvidenceRetrieval(es)
    now = datetime(2026, 6, 30, tzinfo=UTC)
    assert kid not in {k.knowledge_id for k in r.approved_knowledge("T-PSE-1", now, "restore duration", 20)}
    from elastic_handover.es.client import es_client
    es_client("setup").indices.refresh(index="ehr-knowledge")
    markers = ["Halvorsen Freight", "C-HALV", "ENG-"]
    with pytest.raises(ReviewError, match="curator"):
        approve_knowledge(es, users["u-mara"], kid, "t", "c", [], "2026-12-01", "2027-06-01", markers)
    with pytest.raises(ReviewError, match="not sanitized"):
        approve_knowledge(es, users["u-ines"], kid, "Restore timings", rec["reason"], [], "2026-12-01", "2027-06-01", markers)
    approve_knowledge(es, users["u-ines"], kid, "Record measured snapshot restore duration in runbooks",
                      "Runbooks should state the measured restore duration from the acceptance test.",
                      ["operational_runbook"], "2026-12-01", "2027-06-01", markers)
    got = {k.version_id for k in r.approved_knowledge("T-PSE-1", now, "measured restore duration runbooks", 20)}
    assert f"{kid}@2" in got
    assert f"{kid}@2" not in {k.version_id for k in r.approved_knowledge("T-PSE-2", now, "measured restore", 20)}
    revoke_knowledge(es, users["u-ines"], kid, "superseded by K-001")
    got = {k.knowledge_id for k in r.approved_knowledge("T-PSE-1", now, "measured restore duration runbooks", 20)}
    assert kid not in got


@pytest.mark.es
def test_api_review_and_export_authorization(es, users, clone, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from elastic_handover.web.app import app, sign

    state, _s, _ck = _run(es, users, tmp_path, clone, monkeypatch)
    aid, c = state["assessment_id"], TestClient(app)

    def h(u):
        return {"Authorization": f"Bearer {sign(u)}"}

    base = f"/api/engagements/{clone}/assessments/{aid}"
    assert c.post(f"{base}/review", json={"decision": "approve", "reason": "x"}).status_code == 401
    assert c.post(f"{base}/review", json={"decision": "approve", "reason": "x"}, headers=h("u-rui")).status_code == 403
    assert c.post(f"{base}/review", json={"decision": "approve", "reason": "x"}, headers=h("u-kai")).status_code == 404
    assert c.post(f"{base}/export", headers=h("u-mara")).status_code == 403
    page = c.get(f"/engagements/{clone}/assessments/{aid}", headers=h("u-mara")).text
    assert page.index("Unresolved findings") < page.index("Approve this exact pack")  # findings before approve control
    ok = c.post(f"{base}/review", json={"decision": "approve", "reason": "supported"},
                headers={**h("u-mara"), "Idempotency-Key": "k1"})
    again = c.post(f"{base}/review", json={"decision": "approve", "reason": "supported"},
                   headers={**h("u-mara"), "Idempotency-Key": "k1"})
    assert ok.status_code == 200 and again.status_code == 200 and again.json() == ok.json()


@pytest.mark.es
def test_unparseable_assessor_output_uses_the_single_retry(es, users, clone, monkeypatch, tmp_path):
    def garbled(c, a, g):
        raise ModelCallError("unparseable", "structured output did not validate: ValidationError")

    good = lambda c, a, g: good_output(c, a, g)  # noqa: E731
    state, stub, _ck = _run(es, users, tmp_path, clone, monkeypatch, assess=[garbled, good])
    assert stub.calls == ["ModelAssessment", "ModelAssessment", "CriticReport"] and state["__interrupt__"]
    state2, stub2, _ck2 = _run(es, users, tmp_path, clone, monkeypatch, assess=[garbled, garbled, garbled])
    assert stub2.calls == ["ModelAssessment", "ModelAssessment"] and state2["outcome"] == "error"
