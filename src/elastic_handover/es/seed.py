"""Load validated synthetic fixtures into Elasticsearch.

Writes use `create` with deterministic IDs, so re-running is idempotent and an existing version
can never be silently overwritten: a conflicting ID with different content is a version-identity
violation and fails the seed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from elasticsearch import Elasticsearch, helpers

from elastic_handover.es.indices import alias, ensure_scope_aliases
from elastic_handover.fixtures import FixtureSet


class VersionIdentityError(RuntimeError):
    pass


@dataclass
class SeedReport:
    created: dict[str, int] = field(default_factory=dict)
    unchanged: dict[str, int] = field(default_factory=dict)
    scope_aliases: list[str] = field(default_factory=list)


def _docs(fx: FixtureSet) -> dict[str, list[tuple[str, dict]]]:
    return {
        "engagements": [(e.engagement_id, e.model_dump(mode="json")) for e in fx.engagements],
        "criteria": [
            (f"{c.engagement_id}:{c.criterion_id}:v{c.requirement_version}", c.model_dump(mode="json"))
            for c in fx.criteria
        ],
        "artifacts": [(a.version_id, a.model_dump(mode="json")) for a in fx.artifacts],
        "knowledge": [(k.version_id, k.model_dump(mode="json")) for k in fx.knowledge],
    }


def seed(es: Elasticsearch, fx: FixtureSet) -> SeedReport:
    report = SeedReport()
    report.scope_aliases = ensure_scope_aliases(es, [c["customer_id"] for c in fx.customers])
    for collection, docs in _docs(fx).items():
        index = alias(collection)
        by_id = dict(docs)
        conflicts: list[str] = []
        created = 0
        for ok, item in helpers.streaming_bulk(
            es,
            ({"_op_type": "create", "_index": index, "_id": _id, "_source": src} for _id, src in docs),
            raise_on_error=False,
            refresh="wait_for",
        ):
            result = item["create"]
            if ok:
                created += 1
            elif result.get("status") == 409:
                conflicts.append(result["_id"])
            else:
                raise RuntimeError(f"{collection}/{result.get('_id')}: {result.get('error')}")
        for chunk_start in range(0, len(conflicts), 200):
            chunk = conflicts[chunk_start : chunk_start + 200]
            for d in es.mget(index=index, ids=chunk)["docs"]:
                if d["_source"] != by_id[d["_id"]]:
                    raise VersionIdentityError(f"{collection}/{d['_id']} already exists with different content")
        report.created[collection] = created
        report.unchanged[collection] = len(conflicts)
    return report
