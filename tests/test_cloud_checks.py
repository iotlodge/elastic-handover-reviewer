"""Parity: the Painless checks (mode 3, fully on Elastic Cloud) must equal the Python checks exactly.

For every fixture engagement and a matrix of assessor/critic outputs (clean, invalid citation, status
disagreement, fabricated claim, critic disputes and contradictions, critic outage, duplicate ids,
missing coverage, bad recommendation links, remove policy), plus real model outputs stored in the
assessments index, both implementations must produce identical gate statuses and reasons, manifest
hash, critic interpretation, defects, findings, final claims, checks, pack bytes and pack hash.
No model calls; runs the pipeline through `_ingest/pipeline/_simulate` (setup key).
"""

from __future__ import annotations

import copy
import json
from dataclasses import asdict

import pytest
from test_phase3 import good_output

from elastic_handover.assessment import ModelAssessment
from elastic_handover.config import get_settings
from elastic_handover.critic import CriticReport, interpret
from elastic_handover.manifest import freeze_manifest
from elastic_handover.models import POLICY_ID, POLICY_VERSION, Readiness
from elastic_handover.native.cloud import check_inputs, simulate_checks
from elastic_handover.pack import render_pack
from elastic_handover.policy import evaluate_criterion, readiness_for
from elastic_handover.validation import finalize, validate

pytestmark = pytest.mark.es
S = get_settings()


@pytest.fixture(scope="module")
def setup_es():
    from elastic_handover.es.client import es_client

    try:
        es = es_client("setup")
        es.info()
        return es
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"Elasticsearch unavailable: {exc}")


def python_checks(fx, eid, out: ModelAssessment, report: CriticReport | None, policy="flag", revision=1) -> dict:
    """The hardened variant's checks, composed exactly as graph/hardened.py does."""
    eng, crit, arts = fx.engagement(eid), fx.criteria_for(eid), sorted(fx.artifacts_for(eid), key=lambda a: a.version_id)
    gate = {c.criterion_id: evaluate_criterion(c, arts, S.clock, {eng.delivery_lead_id}) for c in crit}
    readiness = readiness_for((g.mandatory, g.status) for g in gate.values())
    manifest = freeze_manifest(eid, arts)
    if report is None:
        verdicts, contradictions, rejected, available = [], {}, [], False
    else:
        verdicts, contradictions, rejected = interpret(report, out, {e.version_id for e in manifest.entries})
        available = True
    rep = validate(out, gate, crit, arts, verdicts)
    final, findings, blocking = finalize(out, gate, crit, arts, rep, contradictions, policy)
    checks = {**rep.checks, "critic_available": available, "no_blocking_findings": not blocking,
              "readiness_ready": readiness is Readiness.ready}
    if not available:
        findings.append({"code": "critic_unavailable", "criterion_id": None, "claim_id": None,
                         "detail": "unavailable", "action": "blocks approval"})
    passed = available and not blocking and checks["criterion_coverage"]
    text, h = render_pack(engagement=eng, criteria=final, titles={c.criterion_id: c.title for c in crit},
                          readiness=readiness, revision=revision, manifest_hash=manifest.manifest_hash,
                          policy_id=POLICY_ID, policy_version=POLICY_VERSION, template_dir=fx.root / "templates")
    return {
        "gate": {k: {"status": g.status.value, "used_versions": g.used_versions, "reasons": g.reasons} for k, g in gate.items()},
        "readiness": readiness.value,
        "manifest_hash": manifest.manifest_hash,
        "critic": {"verdicts": [v.__dict__ for v in verdicts], "contradictions": contradictions, "rejected": rejected},
        "defects": [asdict(d) for d in rep.defects],
        "validation_checks": rep.checks,
        "criteria": [c.model_dump(mode="json") for c in final],
        "findings": findings,
        "checks": checks,
        "checks_passed": passed,
        "lifecycle": "awaiting_approval" if readiness is Readiness.ready and passed else "draft",
        "pack_text": text,
        "pack_hash": h,
    }


def painless_view(doc: dict) -> dict:
    return {
        "gate": {k: {"status": g["status"], "used_versions": g["used_versions"], "reasons": g["reasons"]} for k, g in doc["gate"].items()},
        "readiness": doc["readiness"],
        "manifest_hash": doc["manifest"]["manifest_hash"],
        "critic": {k: doc["critic"][k] for k in ("verdicts", "contradictions", "rejected")},
        "defects": doc["validation"]["defects"],
        "validation_checks": doc["validation"]["checks"],
        "criteria": doc["final"]["criteria"],
        "findings": doc["final"]["findings"],
        "checks": doc["final"]["checks"],
        "checks_passed": doc["final"]["checks_passed"],
        "lifecycle": doc["lifecycle"],
        "pack_text": doc["pack_text"],
        "pack_hash": doc["pack_hash"],
    }


def _inputs(fx, eid, out: ModelAssessment, report: CriticReport | None, policy="flag") -> dict:
    return check_inputs(
        clock=S.clock.isoformat(),
        engagement=fx.engagement(eid).model_dump(mode="json"),
        criteria=[c.model_dump(mode="json") for c in fx.criteria_for(eid)],
        artifacts=[a.model_dump(mode="json") for a in fx.artifacts_for(eid)],
        model_output=out.model_dump(mode="json"),
        critic_output=report.model_dump(mode="json") if report else None,
        critic_policy=policy,
    )


def _variants(fx, eid):
    """(label, ModelAssessment, CriticReport | None, policy) cases for one engagement."""
    crit, arts = fx.criteria_for(eid), fx.artifacts_for(eid)
    gate = {c.criterion_id: evaluate_criterion(c, arts, S.clock, {fx.engagement(eid).delivery_lead_id}) for c in crit}
    clean = good_output(crit, arts, gate)
    first = clean.criteria[0].criterion_id
    claims = [cl.claim_id for c in clean.criteria for cl in c.claims]
    versions = sorted(a.version_id for a in arts)
    critic = CriticReport.model_validate({
        "claim_verdicts": [{"claim_id": cid, "verdict": v, "reason": f"r{i}"} for i, (cid, v) in
                           enumerate(zip(claims, ["supported", "unsupported", "overstated", "not_checkable"] * 10, strict=False))]
        + [{"claim_id": "ghost-9", "verdict": "unsupported", "reason": "?"}],
        "missed_contradictions": [
            {"criterion_id": first, "version_ids": versions[:2], "description": "two records disagree"},
            {"criterion_id": first, "version_ids": ["ENG-OTHER-X@1", versions[0]], "description": "foreign"},
            {"criterion_id": "C99", "version_ids": versions[:2], "description": "unknown criterion"},
        ],
    })
    none = CriticReport(claim_verdicts=[], missed_contradictions=[])
    d = clean.model_dump(mode="json")
    messy = copy.deepcopy(d)
    messy["criteria"][0]["claims"].append({"claim_id": claims[0], "kind": "inference", "text": "dup id", "source_refs": [], "supports": []})
    messy["criteria"][0]["claims"].append({"claim_id": "rec-1", "kind": "recommendation", "text": "do x", "source_refs": [], "supports": ["nope"]})
    messy["criteria"][0]["claims"].append({"claim_id": "rec-2", "kind": "recommendation", "text": "do y", "source_refs": [], "supports": [claims[0]]})
    messy["criteria"][0]["missing_evidence"] = ["model-listed gap"]
    messy["criteria"][0]["contradictions"] = ["model-listed contradiction"]
    messy["criteria"].append(copy.deepcopy(messy["criteria"][1]))  # duplicate criterion
    messy["criteria"].append({**copy.deepcopy(d["criteria"][1]), "criterion_id": "C99"})  # unknown criterion
    del messy["criteria"][2]  # coverage missing
    yield "clean", clean, none, "flag"
    yield "critic", clean, critic, "flag"
    yield "critic-remove", clean, critic, "remove"
    yield "critic-down", clean, None, "flag"
    yield "bad-excerpt", good_output(crit, arts, gate, bad_excerpt_for=first), none, "flag"
    yield "status-override", good_output(crit, arts, gate, status_override={first: "conflicting"}), none, "flag"
    yield "messy", ModelAssessment.model_validate(messy), critic, "flag"


def test_painless_checks_match_python_on_every_fixture(fx, setup_es):
    cases, docs, expect = [], [], []
    for e in fx.engagements:
        for label, out, report, policy in _variants(fx, e.engagement_id):
            cases.append(f"{e.engagement_id}/{label}")
            docs.append(_inputs(fx, e.engagement_id, out, report, policy))
            expect.append(python_checks(fx, e.engagement_id, out, report, policy))
    got = simulate_checks(setup_es, docs)
    for case, want, doc in zip(cases, expect, got, strict=True):
        have = painless_view(doc)
        for key in want:
            assert have[key] == want[key], f"{case}: {key} differs\npython:   {json.dumps(want[key])[:1500]}\npainless: {json.dumps(have[key])[:1500]}"
    assert len(cases) == 7 * len(fx.engagements)


def test_fabricated_claim_is_removed_by_painless_too(fx, setup_es):
    from elastic_handover.evaluation import fabricated_claim_mutator, load_expected

    sc = next(s for s in load_expected(S.fixtures_dir)["scenarios"] if s["kind"] == "mutation")
    eid = sc["engagement_id"]
    crit, arts = fx.criteria_for(eid), fx.artifacts_for(eid)
    gate = {c.criterion_id: evaluate_criterion(c, arts, S.clock, {fx.engagement(eid).delivery_lead_id}) for c in crit}
    out = fabricated_claim_mutator(sc["mutation"])(good_output(crit, arts, gate))
    none = CriticReport(claim_verdicts=[], missed_contradictions=[])
    (doc,) = simulate_checks(setup_es, [_inputs(fx, eid, out, none)])
    assert painless_view(doc) == python_checks(fx, eid, out, none)
    mutated = f"{sc['mutation']['criterion_id']}-mutation"
    assert any(f["claim_id"] == mutated and f["action"] == "claim removed from pack" for f in doc["final"]["findings"])
    assert sc["mutation"]["claim_text"] not in doc["pack_text"]


def test_painless_matches_python_on_real_model_outputs(fx, setup_es):
    """Real assessor outputs recorded by earlier runs (any variant) on this cluster."""
    hits = setup_es.search(index="ehr-assessments", query={"exists": {"field": "engagement_id"}}, size=200)["hits"]["hits"]
    known = {e.engagement_id for e in fx.engagements}
    cases = []
    for h in hits:
        p = h["_source"].get("payload", {})
        eid = h["_source"]["engagement_id"]
        if eid not in known:
            continue
        for a in p.get("attempts", []):
            cases.append((eid, ModelAssessment.model_validate(a["output"])))
    if not cases:
        pytest.skip("no recorded model outputs on this cluster")
    cases = cases[:40]
    none = CriticReport(claim_verdicts=[], missed_contradictions=[])
    got = simulate_checks(setup_es, [_inputs(fx, eid, out, none) for eid, out in cases])
    for (eid, out), doc in zip(cases, got, strict=True):
        assert painless_view(doc) == python_checks(fx, eid, out, none), eid


# --------------------------------------------------------------------------- mode 3 rule pipelines


def _rules(setup_es, script: str, docs: list[tuple[str, dict]], params=None) -> list[str]:
    """Run one rule script on (id, source) docs with a given stamped user; returns 'ok' or the refusal."""
    from elastic_handover.native.cloud import _script

    r = setup_es.ingest.simulate(pipeline={"processors": [_script(script, params=params)]},
                                 docs=[{"_id": i, "_source": d} for i, d in docs])
    return ["ok" if "doc" in d else (d["error"].get("caused_by") or d["error"]).get("reason", str(d["error"])) for d in r["docs"]]


def _decision(**kw):
    base = {"_who": {"username": "lead-1"}, "kind": "decision", "assessment_id": "A1", "decision": "approve", "reason": "evidence complete",
            "submitted_by": "consultant-1", "assessment_lifecycle": "awaiting_approval", "assessment_checks_hash": "h1",
            "rederived_checks_hash": "h1", "disputes": 0, "acknowledged_disputes": False}
    return ("A1:review", {**base, **kw})


def test_decision_rules_enforced_in_elasticsearch(setup_es):
    got = _rules(setup_es, "record_rules", [
        _decision(),
        _decision(_who={"username": "consultant-1"}),
        _decision(assessment_lifecycle="draft"),
        _decision(rederived_checks_hash="h2"),
        _decision(disputes=2),
        _decision(disputes=2, acknowledged_disputes=True),
        _decision(reason="  "),
        _decision(decision="release"),
        _decision(decision="reject", assessment_lifecycle="draft"),
        ("A1:export", _decision()[1]),
    ])
    assert got[0] == "ok" and got[5] == "ok" and got[8] == "ok"
    assert "cannot decide on it" in got[1]
    assert "awaiting approval" in got[2]
    assert "changed since it was produced" in got[3]
    assert "disputed" in got[4]
    assert "reason is required" in got[6]
    assert "decision must be" in got[7]
    assert "must be <assessment_id>:review" in got[9]


def _export(**kw):
    base = {"_who": {"username": "lead-1"}, "kind": "export", "assessment_id": "A1", "submitted_by": "consultant-1",
            "review_decision": "approve", "review_actor": "lead-1", "review_checks_hash": "h1",
            "assessment_checks_hash": "h1", "rederived_checks_hash": "h1"}
    return ("A1:export", {**base, **kw})


def test_export_rules_enforced_in_elasticsearch(setup_es):
    got = _rules(setup_es, "record_rules", [
        _export(),
        _export(review_decision=""),
        _export(review_decision="reject"),
        _export(review_actor="consultant-1"),
        _export(rederived_checks_hash="h2"),
        _export(review_checks_hash="h0"),
    ])
    assert got[0] == "ok"
    assert all("no approval" in g for g in got[1:3])
    assert "not valid" in got[3]
    assert "evidence changed after approval" in got[4]
    assert "does not match" in got[5]


def test_submission_rules(setup_es):
    from elastic_handover.native.cloud import WALKTHROUGH_CUSTOMERS

    good = {"_who": {"username": "consultant-1"}, "artifact_id": "ENG-HALV-001-ISS", "version": 2, "engagement_id": "ENG-HALV-001",
            "team_id": "T-PSE-1", "customer_id": "C-HALV", "evidence_type": "known_issues", "authority": "authoritative",
            "title": "t", "content": "# x\n", "effective_at": "2026-06-29T09:00:00Z", "facts": []}
    p = {"allowed_customers": WALKTHROUGH_CUSTOMERS}
    got = _rules(setup_es, "submission_rules", [
        ("ENG-HALV-001-ISS@2", good),
        ("ENG-HALV-001-ISS@2", {**good, "customer_id": "C-ORIO"}),
        ("ENG-HALV-001-ISS@1", {**good, "version": 1}),
        ("ENG-HALV-001-ISS@3", good),
        ("ENG-HALV-001-RES@2", {**good, "artifact_id": "ENG-HALV-001-RES", "evidence_type": "resolution"}),
        ("ENG-OTHER-X@2", {**good, "artifact_id": "ENG-OTHER-X"}),
    ], params=p)
    assert got[0] == "ok"
    assert "not open" in got[1] and "new version" in got[2] and "document id" in got[3]
    assert "resolutions" in got[4] and "start with the engagement" in got[5]
    r = setup_es.ingest.simulate(pipeline={"processors": [__import__("elastic_handover.native.cloud", fromlist=["_script"])._script("submission_rules", params=p)]},
                                 docs=[{"_id": "ENG-HALV-001-ISS@2", "_source": good}])
    src = r["docs"][0]["doc"]["_source"]
    from elastic_handover.models import sha256_text
    assert src["content_hash"] == sha256_text("# x\n") and src["author_id"] == "consultant-1" and src["status"] == "current"


def test_superseded_by_submission_changes_the_gate(fx, setup_es):
    """A submitted v2 supersedes v1 for the gate, so a blocker in v2 makes the engagement not ready."""
    eid = "ENG-HALV-001"
    crit, arts = fx.criteria_for(eid), fx.artifacts_for(eid)
    gate = {c.criterion_id: evaluate_criterion(c, arts, S.clock, {fx.engagement(eid).delivery_lead_id}) for c in crit}
    none = CriticReport(claim_verdicts=[], missed_contradictions=[])
    base = _inputs(fx, eid, good_output(crit, arts, gate), none)
    iss = next(a for a in arts if a.artifact_id.endswith("-ISS")).model_dump(mode="json")
    v2 = {**iss, "version": 2, "version_id": iss["artifact_id"] + "@2", "content": "# Known issues (v2)\n\n- KI-7 (blocker)\n",
          "facts": [{"key": "open_blockers", "number": 1.0}, {"key": "open_issues", "number": 2.0}], "effective_at": "2026-06-29T09:00:00Z"}
    before, after = simulate_checks(setup_es, [base, {**base, "artifacts": [*base["artifacts"], v2]}])
    assert before["readiness"] == "ready" and after["readiness"] == "not_ready"
    assert before["checks_hash"] != after["checks_hash"]
    assert any(e["version_id"] == iss["version_id"] and e["status"] == "superseded" for e in after["manifest"]["entries"])
