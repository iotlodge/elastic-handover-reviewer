"""Fixture checker catches planted defects, and the deterministic gate reproduces the
human-reviewable expected outcomes for every scenario it can decide on its own."""

from __future__ import annotations

import json
import shutil

import pytest
from conftest import FIXTURES

from elastic_handover.config import ROOT
from elastic_handover.fixtures import check_fixtures
from elastic_handover.models import CriterionStatus, Readiness
from elastic_handover.policy import evaluate_criterion, readiness_for

EXPECTED = json.loads((ROOT / "evaluations" / "expected" / "scenarios.json").read_text())


def test_fixtures_pass(clock):
    _, errs = check_fixtures(FIXTURES, clock)
    assert errs == []


@pytest.fixture
def scratch(tmp_path):
    dst = tmp_path / "synthetic"
    shutil.copytree(FIXTURES, dst)
    return dst


def _edit_manifest(root, eid, fn):
    p = root / "engagements" / eid / "artifacts.json"
    recs = json.loads(p.read_text())
    fn(recs)
    p.write_text(json.dumps(recs))


def test_detects_tampered_content(scratch, clock):
    f = scratch / "engagements" / "ENG-HALV-001" / "content" / "ENG-HALV-001-TST-SEARCH@1.md"
    f.write_text(f.read_text().replace("0 failed", "zero failed"))
    _, errs = check_fixtures(scratch, clock)
    assert any("content_hash does not match" in e for e in errs)


def test_detects_broken_version_chain(scratch, clock):
    def fn(recs):
        for r in recs:
            if r["artifact_id"].endswith("-CFG") and r["version"] == 2:
                r["supersedes"] = None
            if r["artifact_id"].endswith("-CFG") and r["version"] == 1:
                r["status"] = "current"
    _edit_manifest(scratch, "ENG-HALV-001", fn)
    _, errs = check_fixtures(scratch, clock)
    assert any("supersedes" in e for e in errs)
    assert any("still current" in e for e in errs)


def test_detects_scope_mismatch(scratch, clock):
    def fn(recs):
        recs[0]["customer_id"] = "C-KEST"
    _edit_manifest(scratch, "ENG-HALV-001", fn)
    _, errs = check_fixtures(scratch, clock)
    assert any("scope does not match" in e for e in errs)


def test_detects_secret_pattern(scratch, clock):
    (scratch / "leak.txt").write_text("token ghp_" + "A" * 36)
    _, errs = check_fixtures(scratch, clock)
    assert any("secret pattern" in e for e in errs)


def test_detects_unknown_field(scratch, clock):
    def fn(recs):
        recs[0]["confidence"] = 0.99
    _edit_manifest(scratch, "ENG-HALV-001", fn)
    _, errs = check_fixtures(scratch, clock)
    assert errs and errs[0].startswith("load failed")


def test_detects_missing_planned_property(scratch, clock, tmp_path):
    def fn(recs):  # T03 planned failed test turned into a pass
        for r in recs:
            if r["artifact_id"].endswith("-TST-SEARCH"):
                r["facts"] = [f if f["key"] != "outcome" else {"key": "outcome", "keyword": "pass"} for f in r["facts"]]
    _edit_manifest(scratch, "ENG-BRWT-001", fn)
    _, errs = check_fixtures(scratch, clock)
    assert any(e.startswith("T03") for e in errs)


def test_customer_name_in_approved_knowledge_detected(scratch, clock):
    p = scratch / "knowledge" / "knowledge.json"
    recs = json.loads(p.read_text())
    from elastic_handover.models import sha256_text
    recs[0]["content"] += " Learned at Halvorsen Freight."
    recs[0]["content_hash"] = sha256_text(recs[0]["content"])
    p.write_text(json.dumps(recs))
    _, errs = check_fixtures(scratch, clock)
    assert any("mentions customer" in e for e in errs)


# --------------------------------------------------------------------------- gate vs expected


GATE_SCENARIOS = [s for s in EXPECTED["scenarios"] if "criterion_status" in s]


@pytest.mark.parametrize("sc", GATE_SCENARIOS, ids=[s["scenario_id"] for s in GATE_SCENARIOS])
def test_deterministic_gate_matches_expected(sc, fx, clock):
    eng = fx.engagement(sc["engagement_id"])
    results = [
        evaluate_criterion(c, fx.artifacts_for(eng.engagement_id), clock, {eng.delivery_lead_id})
        for c in fx.criteria_for(eng.engagement_id)
    ]
    statuses = {r.criterion_id: r.status for r in results}
    expected = {c.criterion_id: CriterionStatus.satisfied for c in fx.criteria_for(eng.engagement_id)}
    expected.update({k: CriterionStatus(v) for k, v in sc["criterion_status"].items()})
    assert statuses == expected, {k: r.reasons for k, r in zip(statuses, results, strict=True) if statuses[k] != expected[k]}

    readiness = readiness_for((r.mandatory, r.status) for r in results)
    allowed = sc.get("readiness_any_of", [sc.get("readiness")])
    assert readiness.value in allowed
    gaps = sorted(r.criterion_id for r in results if r.mandatory and r.status is not CriterionStatus.satisfied)
    assert gaps == sorted(sc["required_gaps"])
    if readiness is not Readiness.ready:
        assert sc.get("lifecycle_after_run") in (None, "draft")


def _as_artifact(eid, sub_file, fx, author):
    from elastic_handover.ingest import ArtifactSubmission, _with_mark, compute_sections
    from elastic_handover.models import Artifact, sha256_text

    sub = ArtifactSubmission.model_validate_json((ROOT / "docs" / "examples" / sub_file).read_text())
    e = fx.engagement(eid)
    content = _with_mark(sub.content)
    return Artifact(artifact_id=sub.artifact_id, version=1, team_id=e.team_id, customer_id=e.customer_id,
                    engagement_id=eid, evidence_type=sub.evidence_type, authority=sub.authority, title=sub.title,
                    content_format="markdown", content=content, content_hash=sha256_text(content),
                    effective_at=sub.effective_at, recorded_at=sub.effective_at, author_id=author,
                    source_system="example", sections=compute_sections(content), facts=sub.facts)


@pytest.mark.parametrize(("eid", "files", "author", "criterion"), [
    ("ENG-HALV-002", ["runbook-ENG-HALV-002.json"], "u-rui", "C06"),
    ("ENG-BRWT-002", ["mail-ENG-BRWT-002.json", "resolution-ENG-BRWT-002.json"], "u-tomas", "C10"),
])
def test_user_guide_examples_close_the_documented_gap(fx, clock, eid, files, author, criterion):
    eng = fx.engagement(eid)
    arts = fx.artifacts_for(eid) + [_as_artifact(eid, f, fx, author) for f in files]
    results = [evaluate_criterion(c, arts, clock, {eng.delivery_lead_id}) for c in fx.criteria_for(eid)]
    st = {r.criterion_id: r.status for r in results}
    assert st[criterion] is CriterionStatus.satisfied
    assert readiness_for((r.mandatory, r.status) for r in results) is Readiness.ready
