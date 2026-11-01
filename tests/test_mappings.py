"""Strict mappings stay aligned with the Pydantic contracts and use the required field types (§7)."""

from __future__ import annotations

import json

import pytest

from elastic_handover.config import ROOT
from elastic_handover.es.indices import COLLECTIONS, DATA_STREAM, load_mapping
from elastic_handover.models import Artifact, Criterion, Engagement, Knowledge

MODELS = {"engagements": Engagement, "artifacts": Artifact, "criteria": Criterion, "knowledge": Knowledge}


@pytest.mark.parametrize("name", [*COLLECTIONS, DATA_STREAM])
def test_mappings_are_strict(name):
    m = load_mapping(name)
    assert m["dynamic"] == "strict"
    assert m["properties"]["synthetic"]["type"] == "boolean"


@pytest.mark.parametrize("name", list(MODELS))
def test_model_fields_match_mapping(name, fx):
    props = set(load_mapping(name)["properties"])
    sample = {
        "engagements": fx.engagements[0],
        "artifacts": fx.artifacts[0],
        "criteria": fx.criteria[0],
        "knowledge": fx.knowledge[0],
    }[name]
    assert set(sample.model_dump(mode="json")) == props


def test_identifier_and_scope_fields_are_keywords():
    for name in COLLECTIONS:
        props = load_mapping(name)["properties"]
        for f in ("team_id", "customer_id", "engagement_id", "status", "content_hash"):
            if f in props:
                assert props[f]["type"] == "keyword", (name, f)


def test_artifact_predicate_facts_are_typed():
    facts = load_mapping("artifacts")["properties"]["facts"]
    assert facts["type"] == "nested"
    assert {k: v["type"] for k, v in facts["properties"].items()} == {
        "key": "keyword", "keyword": "keyword", "number": "double", "boolean": "boolean", "date": "date",
    }


def test_app_role_cannot_delete_or_manage():
    role = json.loads((ROOT / "schemas" / "elasticsearch" / "app-role.json").read_text())["ehr_app"]
    assert set(role["cluster"]) == {"monitor"}
    for entry in role["indices"]:
        assert not {"delete", "all", "manage", "delete_index", "write"} & set(entry["privileges"])
    events = next(e for e in role["indices"] if e["names"] == ["ehr-runs-events"])
    assert set(events["privileges"]) == {"read", "create_doc", "view_index_metadata"}
