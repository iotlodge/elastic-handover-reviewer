"""Append-only run events (ehr-runs-events data stream). Auditable, not tamper-proof (D10).

Detail payloads are stored unindexed and must never contain secrets or full prompts.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from elasticsearch import Elasticsearch

from elastic_handover.es.indices import data_stream_name
from elastic_handover.models import Scope
from elastic_handover.provenance import code_revision


class RunEvents:
    def __init__(self, es: Elasticsearch, run_id: str, scope: Scope | None, variant: str):
        self.es, self.run_id, self.scope, self.variant = es, run_id, scope, variant

    def emit(
        self,
        stage: str,
        event: str,
        status: str = "ok",
        *,
        message: str | None = None,
        detail: dict[str, Any] | None = None,
        **fields: Any,
    ) -> str:
        event_id = uuid.uuid4().hex
        doc: dict[str, Any] = {
            "@timestamp": datetime.now(UTC).isoformat(),
            "run_id": self.run_id,
            "event_id": event_id,
            "stage": stage,
            "event": event,
            "status": status,
            "variant": self.variant,
            "code_revision": code_revision(),
            "synthetic": True,
            **{k: v for k, v in fields.items() if v is not None},
        }
        if self.scope:
            doc.update(
                team_id=self.scope.team_id, customer_id=self.scope.customer_id, engagement_id=self.scope.engagement_id
            )
        if message:
            doc["message"] = message[:2000]
        if detail:
            doc["detail"] = detail
        self.es.create(index=data_stream_name(), id=event_id, document=doc)
        return event_id

    def stages(self) -> list[dict[str, Any]]:
        resp = self.es.search(
            index=data_stream_name(),
            query={"term": {"run_id": self.run_id}},
            sort=[{"@timestamp": "asc"}],
            size=200,
            source_excludes=["detail"],
        )
        return [h["_source"] for h in resp["hits"]["hits"]]
