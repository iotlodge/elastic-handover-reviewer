"""Evidence retrieval service (§5 responsibility 1). A deterministic service, not an LLM agent.

Rules enforced here:
- Every query is built from an authorized `Scope`; callers (and models) never supply DSL,
  index names or scope values.
- Completeness comes from exact filtered queries with full pagination, never from top-k.
- Relevance search goes through the customer's filtered alias AND the explicit scope filter.
- Results are re-checked against the scope after retrieval; a mismatch fails closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from elasticsearch import Elasticsearch, NotFoundError

from elastic_handover.es.indices import alias, scope_alias
from elastic_handover.models import Artifact, Criterion, Engagement, Knowledge, Scope

PAGE_SIZE = 200
MAX_PASSAGES = 20


class ScopeViolation(RuntimeError):
    """Elasticsearch returned a record outside the requested scope. Never shown to models."""


@dataclass(frozen=True)
class Passage:
    version_id: str
    artifact_id: str
    version: int
    evidence_type: str
    title: str
    score: float
    highlights: list[str]


def _scope_filter(scope: Scope) -> list[dict[str, Any]]:
    return [
        {"term": {"team_id": scope.team_id}},
        {"term": {"customer_id": scope.customer_id}},
        {"term": {"engagement_id": scope.engagement_id}},
    ]


def _check(scope: Scope, src: dict[str, Any]) -> None:
    if (src.get("team_id"), src.get("customer_id"), src.get("engagement_id")) != (
        scope.team_id,
        scope.customer_id,
        scope.engagement_id,
    ):
        raise ScopeViolation("retrieved record outside the authorized scope")


class EvidenceRetrieval:
    def __init__(self, es: Elasticsearch):
        self.es = es

    # -- exact lookups -----------------------------------------------------------------------

    def get_engagement(self, engagement_id: str) -> Engagement | None:
        """Exact lookup used *before* authorization; the caller authorizes the result."""
        try:
            doc = self.es.get(index=alias("engagements"), id=engagement_id)
        except NotFoundError:
            return None
        return Engagement.model_validate(doc["_source"])

    def list_engagements(self, team_id: str, customer_ids: list[str]) -> list[Engagement]:
        """Engagements a user may see; filter built from the authenticated user's record only."""
        if not customer_ids:
            return []
        resp = self.es.search(
            index=alias("engagements"),
            query={"bool": {"filter": [{"term": {"team_id": team_id}}, {"terms": {"customer_id": customer_ids}}]}},
            sort=[{"engagement_id": "asc"}],
            size=PAGE_SIZE,
        )
        return [Engagement.model_validate(h["_source"]) for h in resp["hits"]["hits"]]

    def get_artifact_version(self, scope: Scope, version_id: str) -> Artifact | None:
        """Exact lookup; returns None (not an error) when the version is outside the scope."""
        try:
            doc = self.es.get(index=alias("artifacts"), id=version_id)
        except NotFoundError:
            return None
        src = doc["_source"]
        try:
            _check(scope, src)
        except ScopeViolation:
            return None
        return Artifact.model_validate(src)

    def _scan(self, index: str, scope: Scope, sort_field: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        search_after: list[Any] | None = None
        while True:
            kwargs: dict[str, Any] = {
                "index": index,
                "query": {"bool": {"filter": _scope_filter(scope)}},
                "sort": [{sort_field: "asc"}],
                "size": PAGE_SIZE,
                "track_total_hits": True,
            }
            if search_after is not None:
                kwargs["search_after"] = search_after
            resp = self.es.search(**kwargs)
            hits = resp["hits"]["hits"]
            for h in hits:
                _check(scope, h["_source"])
                out.append(h["_source"])
            if len(hits) < PAGE_SIZE:
                break
            search_after = hits[-1]["sort"]
        total = resp["hits"]["total"]["value"]
        if total != len(out):
            raise RuntimeError(f"pagination incomplete for {index}: {len(out)} of {total}")
        return out

    def artifacts(self, scope: Scope) -> list[Artifact]:
        """All artifact versions of the engagement (the basis for the frozen manifest)."""
        return [Artifact.model_validate(s) for s in self._scan(alias("artifacts"), scope, "version_id")]

    def criteria(self, scope: Scope) -> list[Criterion]:
        return [Criterion.model_validate(s) for s in self._scan(alias("criteria"), scope, "criterion_id")]

    # -- relevance search --------------------------------------------------------------------

    def search_passages(self, scope: Scope, text: str, k: int = 5) -> list[Passage]:
        """Lexical passage search. `text` is treated as plain query text, never as DSL."""
        if not isinstance(text, str) or not text.strip():
            return []
        resp = self.es.search(
            index=scope_alias(scope.customer_id),
            query={
                "bool": {
                    "filter": [*_scope_filter(scope), {"term": {"availability": "available"}}],
                    "must": [
                        {
                            "multi_match": {
                                "query": text[:500],
                                "fields": ["title^2", "content", "content.english"],
                            }
                        }
                    ],
                }
            },
            highlight={"fields": {"content": {"number_of_fragments": 3, "fragment_size": 200}}},
            size=min(max(k, 1), MAX_PASSAGES),
            source_excludes=["content"],
        )
        passages = []
        for h in resp["hits"]["hits"]:
            src = h["_source"]
            _check(scope, src)
            passages.append(
                Passage(
                    version_id=src["version_id"],
                    artifact_id=src["artifact_id"],
                    version=src["version"],
                    evidence_type=src["evidence_type"],
                    title=src["title"],
                    score=h["_score"],
                    highlights=h.get("highlight", {}).get("content", []),
                )
            )
        return passages

    # -- team knowledge ----------------------------------------------------------------------

    def approved_knowledge(self, team_id: str, now: datetime, text: str | None = None, k: int = 5) -> list[Knowledge]:
        """Approved, unexpired, team-scoped guidance only. Candidates and revoked records never return."""
        query: dict[str, Any] = {
            "bool": {
                "filter": [
                    {"term": {"team_id": team_id}},
                    {"term": {"status": "approved"}},
                    {
                        "bool": {
                            "should": [
                                {"bool": {"must_not": {"exists": {"field": "expires_at"}}}},
                                {"range": {"expires_at": {"gt": now.isoformat()}}},
                            ],
                            "minimum_should_match": 1,
                        }
                    },
                ]
            }
        }
        if text and text.strip():
            query["bool"]["must"] = [
                {"multi_match": {"query": text[:500], "fields": ["title^2", "content", "content.english"]}}
            ]
        resp = self.es.search(index=alias("knowledge"), query=query, size=min(max(k, 1), MAX_PASSAGES))
        hits = [Knowledge.model_validate(h["_source"]) for h in resp["hits"]["hits"]]
        if any(kn.team_id != team_id for kn in hits):
            raise ScopeViolation("knowledge record outside team scope")
        if not hits:
            return []
        # Only the latest version of a record counts: a later candidate edit or revocation hides it.
        latest: dict[str, int] = {}
        versions = self.es.search(
            index=alias("knowledge"),
            size=PAGE_SIZE,
            source_includes=["knowledge_id", "version"],
            query={
                "bool": {
                    "filter": [
                        {"term": {"team_id": team_id}},
                        {"terms": {"knowledge_id": sorted({kn.knowledge_id for kn in hits})}},
                    ]
                }
            },
        )
        for h in versions["hits"]["hits"]:
            kid, v = h["_source"]["knowledge_id"], h["_source"]["version"]
            latest[kid] = max(latest.get(kid, 0), v)
        return [kn for kn in hits if latest.get(kn.knowledge_id) == kn.version]
