"""Review lifecycle transition table (PROJECT.md D3), enforced in server code.

Guards that need stored state (review packet persisted, OCC on the assessment document,
freshness recheck at export) are evaluated by the caller and passed in as `TransitionContext`;
this module is the single place that decides whether a transition is permitted at all.
"""

from __future__ import annotations

from dataclasses import dataclass

from elastic_handover.models import Lifecycle, Readiness, Role

L = Lifecycle

SYSTEM = "system"

TERMINAL: frozenset[Lifecycle] = frozenset({L.changes_requested, L.rejected, L.invalidated, L.exported})


class TransitionError(PermissionError):
    """Requested lifecycle transition is not allowed. Message is safe to show to the user."""


@dataclass(frozen=True)
class TransitionContext:
    actor_id: str
    actor_roles: frozenset[Role] | frozenset[str]
    reason: str
    readiness: Readiness
    checks_passed: bool
    submitter_id: str | None = None
    packet_persisted: bool = False
    freshness_ok: bool = False


@dataclass(frozen=True)
class Rule:
    source: frozenset[Lifecycle]
    target: Lifecycle
    actor: str  # a Role value, or SYSTEM


# One row per (sources -> target, actor) permission. Order is irrelevant.
RULES: tuple[Rule, ...] = (
    Rule(frozenset({L.draft}), L.awaiting_approval, Role.consultant),
    Rule(frozenset({L.draft}), L.awaiting_approval, SYSTEM),
    Rule(frozenset({L.draft}), L.changes_requested, Role.delivery_lead),
    Rule(frozenset({L.draft}), L.rejected, Role.delivery_lead),
    Rule(frozenset({L.awaiting_approval}), L.approved, Role.delivery_lead),
    Rule(frozenset({L.awaiting_approval}), L.changes_requested, Role.delivery_lead),
    Rule(frozenset({L.awaiting_approval}), L.rejected, Role.delivery_lead),
    Rule(frozenset({L.awaiting_approval, L.approved}), L.invalidated, SYSTEM),
    Rule(frozenset({L.approved}), L.exported, Role.delivery_lead),
)


def allowed_targets(current: Lifecycle) -> set[Lifecycle]:
    return {r.target for r in RULES if current in r.source}


def check_transition(current: Lifecycle, target: Lifecycle, ctx: TransitionContext) -> None:
    """Raise TransitionError unless `current -> target` is permitted for this actor and context."""
    if not ctx.reason or not ctx.reason.strip():
        raise TransitionError("a reason is required for every lifecycle transition")
    if current in TERMINAL:
        raise TransitionError(f"{current.value} is terminal; create a new assessment revision")

    actor_kinds = {SYSTEM} if ctx.actor_id == SYSTEM else {str(r) for r in ctx.actor_roles}
    matching = [r for r in RULES if current in r.source and r.target is target]
    if not matching:
        raise TransitionError(f"transition {current.value} -> {target.value} is not defined")
    if not any(str(r.actor) in actor_kinds for r in matching):
        raise TransitionError(f"actor {ctx.actor_id} lacks the role for {current.value} -> {target.value}")

    if target is L.awaiting_approval:
        if ctx.readiness is not Readiness.ready:
            raise TransitionError(f"readiness is {ctx.readiness.value}; only ready drafts await approval")
        if not ctx.checks_passed:
            raise TransitionError("mandatory checks have not passed")
        if not ctx.packet_persisted:
            raise TransitionError("review packet must be persisted before awaiting approval")

    if current is L.awaiting_approval and target in {L.approved, L.changes_requested, L.rejected}:
        if ctx.submitter_id is None or ctx.actor_id == ctx.submitter_id:
            raise TransitionError("the reviewer must be a different person from the submitter")

    if target is L.approved:
        if ctx.readiness is not Readiness.ready or not ctx.checks_passed:
            raise TransitionError("approval is blocked while readiness is not ready or checks fail")

    if target is L.exported and not ctx.freshness_ok:
        raise TransitionError("export freshness recheck failed; approval must be invalidated")
