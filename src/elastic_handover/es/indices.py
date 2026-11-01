"""Versioned index templates, concrete indices, aliases and the run-events data stream (§7).

Layout per collection `c` (schema version N):
  index template  ehr-c          -> pattern ehr-c-v*
  concrete index  ehr-c-vN
  alias           ehr-c          (is_write_index on the current version)
Artifacts additionally get one filtered alias per customer, ehr-artifacts-scope-<customer>,
as defense in depth beneath the application-side scope filter (D4).
Run events use a data stream (ehr-runs-events), which only accepts `create` operations.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

from elasticsearch import Elasticsearch, NotFoundError

from elastic_handover.config import ROOT

SCHEMA_VERSION = 1
PREFIX = "ehr"
MAPPINGS_DIR = ROOT / "schemas" / "elasticsearch" / "mappings"

COLLECTIONS = (
    "engagements",
    "artifacts",
    "criteria",
    "assessments",
    "reviews",
    "knowledge",
    "evaluations",
)
DATA_STREAM = "runs-events"

META = {"managed_by": "elastic-handover-reviewer", "synthetic_demo": True}

SETTINGS = {"number_of_shards": 1, "auto_expand_replicas": "0-1"}


def alias(collection: str) -> str:
    return f"{PREFIX}-{collection}"


def concrete(collection: str, version: int = SCHEMA_VERSION) -> str:
    return f"{PREFIX}-{collection}-v{version}"


def data_stream_name() -> str:
    return f"{PREFIX}-{DATA_STREAM}"


def scope_alias(customer_id: str) -> str:
    return f"{PREFIX}-artifacts-scope-{customer_id.lower()}"


def load_mapping(name: str, mappings_dir: Path = MAPPINGS_DIR) -> dict:
    return json.loads((mappings_dir / f"{name}.json").read_text())


def _with_meta(mapping: dict) -> dict:
    return {**mapping, "_meta": {**META, "schema_version": SCHEMA_VERSION}}


def is_demo_index(es: Elasticsearch, index: str) -> bool:
    mappings = es.indices.get_mapping(index=index)
    return all(m["mappings"].get("_meta", {}).get("synthetic_demo") is True for m in mappings.values())


def install_templates(es: Elasticsearch) -> list[str]:
    installed = []
    for c in COLLECTIONS:
        es.indices.put_index_template(
            name=alias(c),
            index_patterns=[f"{alias(c)}-v*"],
            priority=200,
            template={"settings": SETTINGS, "mappings": _with_meta(load_mapping(c))},
            meta={**META, "schema_version": SCHEMA_VERSION},
        )
        installed.append(alias(c))
    es.indices.put_index_template(
        name=data_stream_name(),
        index_patterns=[data_stream_name()],
        data_stream={},
        priority=200,
        template={"settings": SETTINGS, "mappings": _with_meta(load_mapping(DATA_STREAM))},
        meta={**META, "schema_version": SCHEMA_VERSION},
    )
    installed.append(data_stream_name())
    return installed


def create_indices(es: Elasticsearch) -> list[str]:
    created = []
    for c in COLLECTIONS:
        if not es.indices.exists(index=concrete(c)):
            es.indices.create(index=concrete(c), aliases={alias(c): {"is_write_index": True}})
            created.append(concrete(c))
    try:
        es.indices.get_data_stream(name=data_stream_name())
    except NotFoundError:
        es.indices.create_data_stream(name=data_stream_name())
        created.append(data_stream_name())
    return created


def update_mappings(es: Elasticsearch) -> list[str]:
    """Apply additive mapping changes (new fields) to the existing schema-version indices."""
    updated = []
    for c in COLLECTIONS:
        if es.indices.exists(index=concrete(c)):
            es.indices.put_mapping(index=concrete(c), properties=load_mapping(c)["properties"])
            updated.append(concrete(c))
    return updated


def ensure_scope_aliases(es: Elasticsearch, customer_ids: Iterable[str]) -> list[str]:
    actions = [
        {
            "add": {
                "index": concrete("artifacts"),
                "alias": scope_alias(cid),
                "filter": {"term": {"customer_id": cid}},
            }
        }
        for cid in sorted(set(customer_ids))
    ]
    if actions:
        es.indices.update_aliases(actions=actions)
    return [a["add"]["alias"] for a in actions]


def reset_demo(es: Elasticsearch) -> list[str]:
    """Delete ONLY this project's synthetic demo resources (ehr-* indices/templates/stream)."""
    removed = []
    try:
        es.indices.get_data_stream(name=data_stream_name())
        backing = f".ds-{data_stream_name()}-*"
        if not is_demo_index(es, backing):
            raise RuntimeError(f"{data_stream_name()} is not marked synthetic_demo; refusing to delete")
        es.indices.delete_data_stream(name=data_stream_name())
        removed.append(data_stream_name())
    except NotFoundError:
        pass
    for c in COLLECTIONS:
        if es.indices.exists(index=concrete(c)):
            if not is_demo_index(es, concrete(c)):
                raise RuntimeError(f"{concrete(c)} is not marked synthetic_demo; refusing to delete")
            es.indices.delete(index=concrete(c))
            removed.append(concrete(c))
    return removed
