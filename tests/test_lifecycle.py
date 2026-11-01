"""Review lifecycle transition table (D3)."""

from __future__ import annotations

import itertools

import pytest

from elastic_handover.lifecycle import (
    RULES,
    SYSTEM,
    TERMINAL,
    TransitionContext,
    TransitionError,
    allowed_targets,
    check_transition,
)
from elastic_handover.models import Lifecycle as L
from elastic_handover.models import Readiness, Role

LEAD = frozenset({Role.delivery_lead})
CONSULTANT = frozenset({Role.consultant})


def ctx(**kw) -> TransitionContext:
    base = dict(actor_id="u-mara", actor_roles=LEAD, reason="looks good", readiness=Readiness.ready,
                checks_passed=True, submitter_id="u-ada", packet_persisted=True, freshness_ok=True)
    base.update(kw)
    return TransitionContext(**base)


def test_table_matches_spec():
    edges = {(s, r.target, str(r.actor)) for r in RULES for s in r.source}
    assert edges == {
        (L.draft, L.awaiting_approval, "consultant"),
        (L.draft, L.awaiting_approval, SYSTEM),
        (L.draft, L.changes_requested, "delivery_lead"),
        (L.draft, L.rejected, "delivery_lead"),
        (L.awaiting_approval, L.approved, "delivery_lead"),
        (L.awaiting_approval, L.changes_requested, "delivery_lead"),
        (L.awaiting_approval, L.rejected, "delivery_lead"),
        (L.awaiting_approval, L.invalidated, SYSTEM),
        (L.approved, L.invalidated, SYSTEM),
        (L.approved, L.exported, "delivery_lead"),
    }


def test_terminal_states_have_no_exits():
    for t in TERMINAL:
        assert allowed_targets(t) == set()
        with pytest.raises(TransitionError, match="terminal"):
            check_transition(t, L.approved, ctx())


@pytest.mark.parametrize(("src", "dst"), list(itertools.product(L, L)))
def test_undefined_transitions_rejected(src, dst):
    if dst in allowed_targets(src):
        return
    with pytest.raises(TransitionError):
        check_transition(src, dst, ctx(actor_roles=frozenset(Role)))


@pytest.mark.parametrize("readiness", [Readiness.not_ready, Readiness.insufficient_evidence])
def test_not_ready_draft_can_never_await_approval(readiness):
    with pytest.raises(TransitionError, match="only ready"):
        check_transition(L.draft, L.awaiting_approval,
                         ctx(actor_id="u-ada", actor_roles=CONSULTANT, readiness=readiness))


def test_not_ready_draft_can_be_reviewed_internally():
    check_transition(L.draft, L.changes_requested, ctx(readiness=Readiness.not_ready))
    check_transition(L.draft, L.rejected, ctx(readiness=Readiness.not_ready))


def test_submit_requires_checks_and_persisted_packet():
    c = dict(actor_id="u-ada", actor_roles=CONSULTANT)
    with pytest.raises(TransitionError, match="checks"):
        check_transition(L.draft, L.awaiting_approval, ctx(**c, checks_passed=False))
    with pytest.raises(TransitionError, match="persisted"):
        check_transition(L.draft, L.awaiting_approval, ctx(**c, packet_persisted=False))
    check_transition(L.draft, L.awaiting_approval, ctx(**c))


def test_happy_path_and_self_approval_blocked():
    check_transition(L.awaiting_approval, L.approved, ctx())
    both = frozenset({Role.consultant, Role.delivery_lead})
    with pytest.raises(TransitionError, match="different person"):
        check_transition(L.awaiting_approval, L.approved, ctx(actor_id="u-tomas", actor_roles=both, submitter_id="u-tomas"))
    with pytest.raises(TransitionError, match="different person"):
        check_transition(L.awaiting_approval, L.approved, ctx(submitter_id=None))


def test_consultant_cannot_approve_or_export():
    with pytest.raises(TransitionError, match="lacks the role"):
        check_transition(L.awaiting_approval, L.approved, ctx(actor_id="u-rui", actor_roles=CONSULTANT))
    with pytest.raises(TransitionError, match="lacks the role"):
        check_transition(L.approved, L.exported, ctx(actor_id="u-rui", actor_roles=CONSULTANT))


def test_only_system_invalidates():
    with pytest.raises(TransitionError, match="lacks the role"):
        check_transition(L.approved, L.invalidated, ctx())
    check_transition(L.approved, L.invalidated, ctx(actor_id=SYSTEM, actor_roles=frozenset()))


def test_reason_required():
    with pytest.raises(TransitionError, match="reason"):
        check_transition(L.awaiting_approval, L.rejected, ctx(reason="  "))


def test_approval_blocked_when_checks_fail():
    with pytest.raises(TransitionError, match="blocked"):
        check_transition(L.awaiting_approval, L.approved, ctx(checks_passed=False))


def test_export_requires_freshness():
    with pytest.raises(TransitionError, match="freshness"):
        check_transition(L.approved, L.exported, ctx(freshness_ok=False))
    check_transition(L.approved, L.exported, ctx())
