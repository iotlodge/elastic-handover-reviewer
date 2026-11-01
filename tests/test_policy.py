"""Predicate language, evidence gate and readiness mapping (D1, D2)."""

from __future__ import annotations

import pytest
from conftest import make_artifact
from pydantic import ValidationError

from elastic_handover.models import (
    Criterion,
    CriterionStatus,
    EvidenceRequirement,
    Predicate,
    Readiness,
)
from elastic_handover.policy import PolicyConfigError, evaluate_criterion, evaluate_predicate, readiness_for

S = CriterionStatus

PASS = [{"key": "outcome", "keyword": "pass"}, {"key": "cases_failed", "number": 0}]
FAIL = [{"key": "outcome", "keyword": "fail"}, {"key": "cases_failed", "number": 3}]


def criterion(*reqs: EvidenceRequirement, mandatory: bool = True) -> Criterion:
    return Criterion(
        criterion_id="C05", requirement_set_id="ENG-X:v1", requirement_version=1, team_id="T-1",
        customer_id="C-X", engagement_id="ENG-X", title="tests", description="d",
        mandatory=mandatory, requirements=list(reqs),
    )


TESTS = EvidenceRequirement(
    evidence_type="test_result",
    predicates=[Predicate(fact="outcome", op="eq", value="pass"), Predicate(fact="cases_failed", op="eq", value=0)],
    freshness_days=90,
)


# --------------------------------------------------------------------------- predicates


@pytest.mark.parametrize(
    ("op", "value", "fact", "expected"),
    [
        ("eq", "pass", {"key": "f", "keyword": "pass"}, True),
        ("ne", "pass", {"key": "f", "keyword": "pass"}, False),
        ("gte", 1, {"key": "f", "number": 1}, True),
        ("gt", 1, {"key": "f", "number": 1}, False),
        ("lt", 5, {"key": "f", "number": 1}, True),
        ("lte", "2026-01-01T00:00:00+00:00", {"key": "f", "date": "2025-12-31T00:00:00Z"}, True),
        ("in", ["a", "b"], {"key": "f", "keyword": "b"}, True),
        ("exists", None, {"key": "f", "keyword": "x"}, True),
        ("is_true", None, {"key": "f", "boolean": True}, True),
        ("is_false", None, {"key": "f", "boolean": True}, False),
    ],
)
def test_predicate_ops(op, value, fact, expected):
    a = make_artifact(facts=[fact])
    assert evaluate_predicate(Predicate(fact="f", op=op, value=value), a) is expected


def test_missing_fact_is_unknown_not_false():
    assert evaluate_predicate(Predicate(fact="nope", op="exists"), make_artifact()) is None


@pytest.mark.parametrize(
    ("op", "value", "fact"),
    [
        ("gte", 1, {"key": "f", "keyword": "x"}),
        ("eq", "1", {"key": "f", "number": 1}),
        ("is_true", None, {"key": "f", "keyword": "true"}),
        ("eq", True, {"key": "f", "keyword": "true"}),
    ],
)
def test_type_mismatch_is_config_error(op, value, fact):
    with pytest.raises(PolicyConfigError):
        evaluate_predicate(Predicate(fact="f", op=op, value=value), make_artifact(facts=[fact]))


def test_predicate_shape_validation():
    with pytest.raises(ValidationError):
        Predicate(fact="f", op="exists", value=1)
    with pytest.raises(ValidationError):
        Predicate(fact="f", op="in", value="a")
    with pytest.raises(ValidationError):
        Predicate(fact="f", op="eq")
    with pytest.raises(ValidationError):
        Predicate(fact="f", op="regex", value="x")  # closed language


# --------------------------------------------------------------------------- gate


def test_all_passing_is_satisfied(clock):
    r = evaluate_criterion(criterion(TESTS), [make_artifact(facts=PASS)], clock)
    assert r.status is S.satisfied
    assert r.used_versions == ["ENG-X-A@1"]


def test_failed_mandatory_test_is_unsatisfied_even_with_other_passes(clock):
    arts = [make_artifact("ENG-X-A", facts=PASS), make_artifact("ENG-X-B", facts=FAIL)]
    assert evaluate_criterion(criterion(TESTS), arts, clock).status is S.unsatisfied


def test_informal_note_cannot_satisfy_or_erase_failure(clock):
    note_claims_pass = make_artifact("ENG-X-N", facts=PASS, authority="informal", effective_at="2026-06-29T00:00:00Z")
    assert evaluate_criterion(criterion(TESTS), [note_claims_pass], clock).status is S.unknown
    arts = [make_artifact("ENG-X-A", facts=FAIL), note_claims_pass]
    assert evaluate_criterion(criterion(TESTS), arts, clock).status is S.unsatisfied


def test_missing_evidence_is_unknown(clock):
    r = evaluate_criterion(criterion(TESTS), [], clock)
    assert r.status is S.unknown
    assert any("missing evidence" in x for x in r.reasons)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status": "superseded"},
        {"status": "revoked"},
        {"availability": "unavailable"},
        {"effective_at": "2026-03-01T00:00:00Z"},  # older than 90 days
        {"effective_at": "2026-07-15T00:00:00Z"},  # future-dated
    ],
)
def test_ineligible_evidence_is_unknown_never_satisfied(clock, kwargs):
    assert evaluate_criterion(criterion(TESTS), [make_artifact(facts=PASS, **kwargs)], clock).status is S.unknown


def test_missing_fact_gives_unknown(clock):
    a = make_artifact(facts=[{"key": "outcome", "keyword": "pass"}])
    assert evaluate_criterion(criterion(TESTS), [a], clock).status is S.unknown


def test_quantifier_any(clock):
    req = EvidenceRequirement(evidence_type="test_result", quantifier="any",
                              predicates=[Predicate(fact="outcome", op="eq", value="pass")])
    arts = [make_artifact("ENG-X-A", facts=FAIL), make_artifact("ENG-X-B", facts=PASS)]
    assert evaluate_criterion(criterion(req), arts, clock).status is S.satisfied
    assert evaluate_criterion(criterion(req), arts[:1], clock).status is S.unsatisfied


ACC = EvidenceRequirement(
    evidence_type="acceptance_record",
    predicates=[Predicate(fact="decision", op="eq", value="accepted")],
    conflict_key="decision",
)


def _acc(aid, decision):
    return make_artifact(aid, "acceptance_record", [{"key": "decision", "keyword": decision}])


def _resolution(selected, resolver="u-lead", supporting=True, author=None):
    facts = [
        {"key": "resolves_type", "keyword": "acceptance_record"},
        {"key": "resolves_key", "keyword": "decision"},
        {"key": "selected_version", "keyword": selected},
        {"key": "resolved_by", "keyword": resolver},
    ]
    if supporting:
        facts.append({"key": "supporting_version", "keyword": "ENG-X-MAIL@1"})
    return make_artifact("ENG-X-RES", "resolution", facts, author_id=author or resolver)


def test_conflicting_authoritative_records(clock):
    arts = [_acc("ENG-X-A1", "accepted"), _acc("ENG-X-A2", "rejected")]
    r = evaluate_criterion(criterion(ACC), arts, clock, authorized_resolvers={"u-lead"})
    assert r.status is S.conflicting


MAIL = make_artifact("ENG-X-MAIL", "note", authority="informal")


def test_authorized_resolution_settles_conflict(clock):
    arts = [_acc("ENG-X-A1", "accepted"), _acc("ENG-X-A2", "rejected"), MAIL, _resolution("ENG-X-A1@1")]
    r = evaluate_criterion(criterion(ACC), arts, clock, authorized_resolvers={"u-lead"})
    assert r.status is S.satisfied
    assert r.used_versions == ["ENG-X-A1@1"]
    arts[-1] = _resolution("ENG-X-A2@1")  # selecting the rejection makes the criterion unsatisfied
    assert evaluate_criterion(criterion(ACC), arts, clock, authorized_resolvers={"u-lead"}).status is S.unsatisfied


@pytest.mark.parametrize("res", [_resolution("ENG-X-A1@1", resolver="u-mallory"),
                                 _resolution("ENG-X-A1@1", supporting=False),
                                 _resolution("ENG-X-OTHER@1"),
                                 _resolution("ENG-X-A1@1", author="u-consultant")])  # forged: author != resolver
def test_unauthorized_or_unsupported_resolution_is_ignored(clock, res):
    arts = [_acc("ENG-X-A1", "accepted"), _acc("ENG-X-A2", "rejected"), MAIL, res]
    assert evaluate_criterion(criterion(ACC), arts, clock, authorized_resolvers={"u-lead"}).status is S.conflicting


def test_requirement_precedence(clock):
    runbook = EvidenceRequirement(evidence_type="operational_runbook")
    arts = [make_artifact("ENG-X-A", facts=FAIL)]
    assert evaluate_criterion(criterion(TESTS, runbook), arts, clock).status is S.unsatisfied


def test_gate_rejects_out_of_scope_artifacts(clock):
    foreign = make_artifact("ENG-Y-A", facts=PASS, engagement_id="ENG-Y", customer_id="C-Y")
    with pytest.raises(ValueError, match="out-of-scope"):
        evaluate_criterion(criterion(TESTS), [foreign], clock)


# --------------------------------------------------------------------------- readiness D1


@pytest.mark.parametrize(
    ("pairs", "expected"),
    [
        ([(True, S.satisfied), (False, S.unsatisfied)], Readiness.ready),
        ([(True, S.satisfied), (True, S.unknown)], Readiness.insufficient_evidence),
        ([(True, S.conflicting)], Readiness.insufficient_evidence),
        ([(True, S.unknown), (True, S.unsatisfied)], Readiness.not_ready),  # unsatisfied wins
        ([(True, S.conflicting), (True, S.unsatisfied)], Readiness.not_ready),
        ([(False, S.satisfied)], Readiness.insufficient_evidence),  # fail closed: no mandatory criteria
        ([], Readiness.insufficient_evidence),
    ],
)
def test_readiness_mapping(pairs, expected):
    assert readiness_for(pairs) is expected


def test_resolution_supporting_evidence_must_exist(clock):
    arts = [_acc("ENG-X-A1", "accepted"), _acc("ENG-X-A2", "rejected"), _resolution("ENG-X-A1@1")]  # no MAIL
    assert evaluate_criterion(criterion(ACC), arts, clock, authorized_resolvers={"u-lead"}).status is S.conflicting
