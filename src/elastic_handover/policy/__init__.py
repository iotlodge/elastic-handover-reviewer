"""Deterministic readiness policy: predicate evaluation, evidence gate and readiness mapping."""

from elastic_handover.policy.gate import CriterionResult, evaluate_criterion, readiness_for
from elastic_handover.policy.predicates import PolicyConfigError, evaluate_predicate

__all__ = [
    "CriterionResult",
    "PolicyConfigError",
    "evaluate_criterion",
    "evaluate_predicate",
    "readiness_for",
]
