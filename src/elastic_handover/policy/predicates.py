"""Closed predicate language (PROJECT.md D2), evaluated in Python over typed artifact facts.

Returns True / False, or None when the fact is absent (absence means `unknown`, never `failed`).
A type mismatch between predicate and fact is a policy configuration error, not a silent False.
"""

from __future__ import annotations

from datetime import datetime

from elastic_handover.models import Artifact, Fact, Predicate


class PolicyConfigError(ValueError):
    """A criterion predicate does not fit the facts it is evaluated against."""


def _coerce(fact: Fact, value: object) -> object:
    if fact.date is not None:
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value)
            except ValueError as exc:
                raise PolicyConfigError(f"fact {fact.key!r} is a date; bad value {value!r}") from exc
        raise PolicyConfigError(f"fact {fact.key!r} is a date; value must be ISO-8601")
    if fact.number is not None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise PolicyConfigError(f"fact {fact.key!r} is a number; got {value!r}")
        return float(value)
    if fact.boolean is not None:
        if not isinstance(value, bool):
            raise PolicyConfigError(f"fact {fact.key!r} is a boolean; got {value!r}")
        return value
    if not isinstance(value, str):
        raise PolicyConfigError(f"fact {fact.key!r} is a keyword; got {value!r}")
    return value


def evaluate_predicate(predicate: Predicate, artifact: Artifact) -> bool | None:
    fact = artifact.fact_map().get(predicate.fact)
    if fact is None:
        return None
    op = predicate.op
    actual = fact.value

    if op == "exists":
        return True
    if op in ("is_true", "is_false"):
        if fact.boolean is None:
            raise PolicyConfigError(f"{op} requires boolean fact; {fact.key!r} is not")
        return fact.boolean is (op == "is_true")
    if op == "in":
        if fact.keyword is None:
            raise PolicyConfigError(f"in requires keyword fact; {fact.key!r} is not")
        return fact.keyword in predicate.value  # type: ignore[operator]

    expected = _coerce(fact, predicate.value)
    if op == "eq":
        return actual == expected
    if op == "ne":
        return actual != expected
    if fact.keyword is not None or fact.boolean is not None:
        raise PolicyConfigError(f"{op} requires number or date fact; {fact.key!r} is not")
    match op:
        case "gt":
            return actual > expected  # type: ignore[operator]
        case "gte":
            return actual >= expected  # type: ignore[operator]
        case "lt":
            return actual < expected  # type: ignore[operator]
        case "lte":
            return actual <= expected  # type: ignore[operator]
    raise PolicyConfigError(f"unsupported op {op!r}")
