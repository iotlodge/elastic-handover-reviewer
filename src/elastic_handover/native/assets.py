"""Agent Builder agents and the Elastic Workflow, rendered from the shared prompts and output contracts.

One source of truth: the agents' instructions are the same versioned prompts the hardened variant
uses, and the structured-output schemas are generated from the same Pydantic contracts. The rendered
files are committed under variants/elastic-native/ so reviewers can read exactly what is deployed;
a test fails if they drift from this module.

Workflow `ehr-native-assess`:
  engagement, criteria, artifacts   elasticsearch.search; fixed scoped queries, inputs from the app
  packet                            the evidence packet (Liquid), shared by both agents
  assess                            ai.agent, tool-less assessor, structured output (ModelAssessment)
  critic                            ai.agent, tool-less critic on another provider (CriticReport)
  await_review                      waitForApproval; mirrors the decision recorded by the app
  record_outcome                    console; logs the mirrored decision

Models never choose what is retrieved: the agents have no tools, and every query is a template filled
only from inputs the application supplies after authorizing the user.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import yaml
from pydantic import BaseModel

from elastic_handover.assessment import UNAVAILABLE, ModelAssessment, load_prompt
from elastic_handover.config import ROOT
from elastic_handover.critic import CriticReport
from elastic_handover.llm import get_spec

ASSETS_DIR = ROOT / "variants" / "elastic-native"
WORKFLOW_ID = "ehr-native-assess"
ASSESSOR_AGENT = "ehr-native-assessor"
CRITIC_AGENT = "ehr-native-critic"
ASSESS_PROMPT = "assess_hardened.v1"
CRITIC_PROMPT = "critic.v1"
LABELS = ["ehr", "synthetic-demo"]


def inline_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema with $defs inlined and titles dropped (workflow `schema` takes a plain schema)."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def r(o: Any) -> Any:
        if isinstance(o, dict):
            if "$ref" in o:
                return r(dict(defs[o["$ref"].rsplit("/", 1)[-1]]))
            return {k: r(v) for k, v in o.items() if k != "title"}
        if isinstance(o, list):
            return [r(x) for x in o]
        return o

    return r(schema)


def agents() -> list[dict]:
    common = {"labels": LABELS, "access_control": {"access_mode": "shared"}}
    return [
        {
            "id": ASSESSOR_AGENT,
            "name": "Handover assessor (synthetic demo)",
            "description": "Drafts the explanation part of a handover assessment from supplied evidence. No tools; "
            "output is checked by code, a critic and a delivery lead.",
            "configuration": {
                "instructions": load_prompt(ASSESS_PROMPT).text,
                "tools": [],
                "enable_elastic_capabilities": False,
            },
            **common,
        },
        {
            "id": CRITIC_AGENT,
            "name": "Handover critic (synthetic demo)",
            "description": "Independently checks a draft's claims against the original evidence. No tools; advisory.",
            "configuration": {
                "instructions": load_prompt(CRITIC_PROMPT).text,
                "tools": [],
                "enable_elastic_capabilities": False,
            },
            **common,
        },
    ]


_SCOPE = {
    "bool": {
        "filter": [
            {"term": {"team_id": "{{ inputs.team_id }}"}},
            {"term": {"customer_id": "{{ inputs.customer_id }}"}},
            {"term": {"engagement_id": "{{ inputs.engagement_id }}"}},
        ]
    }
}

# Mirrors assessment.render_evidence_packet (same tags and attributes). Differences, recorded in
# docs/DECISIONS.md D34: facts are rendered as stored (typed) and the requirement set as stored.
_DOCS = (
    "{%- for h in steps.artifacts.output.hits.hits -%}\n"
    '<document version_id="{{ h._source.version_id }}" evidence_type="{{ h._source.evidence_type }}" '
    'authority="{{ h._source.authority }}" status="{{ h._source.status }}" '
    'availability="{{ h._source.availability }}" effective_at="{{ h._source.effective_at }}" '
    'title="{{ h._source.title }}">\n'
    "<facts>{{ h._source.facts | json }}</facts>\n<content>\n"
    '{% if h._source.availability == "available" %}{{ h._source.content }}{% else %}' + UNAVAILABLE + "{% endif %}\n"
    "</content>\n</document>\n\n{% endfor -%}"
)
_PACKET = (
    "Assessment date: {{ inputs.clock }}\n\n"
    "<engagement>{{ steps.engagement.output.hits.hits[0]._source | json }}</engagement>\n\n"
    "<requirement_set>{{ steps.criteria.output.hits.hits | map: '_source' | json }}</requirement_set>\n\n"
    "<evidence>\n" + _DOCS + "\n</evidence>"
)
_CLAIMS = (
    "<claims>\n"
    "{%- for c in steps.assess.output.structured_output.criteria -%}{%- for cl in c.claims %}\n"
    '<claim criterion_id="{{ c.criterion_id }}" claim_id="{{ cl.claim_id }}" kind="{{ cl.kind }}" '
    "supports=\"{{ cl.supports | join: ',' }}\">{{ cl.text }}"
    '{% for r in cl.source_refs %}\n  <citation version_id="{{ r.version_id }}">{{ r.excerpt }}</citation>'
    "{% endfor %}\n</claim>{% endfor %}{% endfor %}\n</claims>\n\n"
    "<draft_listed_contradictions>\n"
    "{%- for c in steps.assess.output.structured_output.criteria -%}{% if c.contradictions.size > 0 %}\n"
    "{{ c.criterion_id }}: {{ c.contradictions | json }}{% endif %}{% endfor %}\n"
    "</draft_listed_contradictions>"
)


def workflow(assessor_model: str, critic_model: str) -> dict:
    assessor, critic = get_spec(assessor_model), get_spec(critic_model)
    if assessor.provider == critic.provider:
        raise ValueError("the critic must use a different provider than the assessor (D5)")
    return {
        "name": WORKFLOW_ID,
        "enabled": True,
        "description": "Engagement handover assessment (synthetic demo). Retrieval and interpretation only: the "
        "handover reviewer app sets statuses, validates citations, and records approval and export.",
        "tags": LABELS,
        "triggers": [{"type": "manual"}],
        "inputs": [
            {"name": n, "type": "string", "required": True}
            for n in ("run_id", "revision", "engagement_id", "customer_id", "team_id", "clock")
        ]
        + [
            {"name": n, "type": "string", "required": False, "default": ""}
            for n in ("guidance", "reviewer_feedback", "validation_feedback")
        ],
        "steps": [
            {
                "name": "engagement",
                "type": "elasticsearch.search",
                "with": {"index": "ehr-engagements", "query": _SCOPE, "size": 1},
            },
            {
                "name": "criteria",
                "type": "elasticsearch.search",
                "with": {
                    "index": "ehr-criteria",
                    "query": _SCOPE,
                    "sort": [{"criterion_id": "asc"}],
                    "size": 200,
                    "track_total_hits": True,
                },
            },
            {
                "name": "artifacts",
                "type": "elasticsearch.search",
                "with": {
                    "index": "ehr-artifacts-scope-{{ inputs.customer_id | downcase }}",
                    "query": _SCOPE,
                    "sort": [{"version_id": "asc"}],
                    "size": 500,
                    "track_total_hits": True,
                },
            },
            {"name": "packet", "type": "console", "with": {"message": _PACKET}},
            {
                "name": "assess",
                "type": "ai.agent",
                "agent-id": ASSESSOR_AGENT,
                "inference-id": assessor.model_id,
                "with": {
                    "message": "{{ steps.packet.output }}{{ inputs.guidance }}{{ inputs.reviewer_feedback }}"
                    "{{ inputs.validation_feedback }}\n\nAssess every criterion and return the structured assessment.",
                    "schema": inline_schema(ModelAssessment),
                },
            },
            {
                "name": "critic",
                "type": "ai.agent",
                "agent-id": CRITIC_AGENT,
                "inference-id": critic.model_id,
                "with": {"message": "{{ steps.packet.output }}\n\n" + _CLAIMS, "schema": inline_schema(CriticReport)},
            },
            {
                "name": "await_review",
                "type": "waitForApproval",
                "timeout": "7d",
                "with": {
                    "message": "Handover assessment {{ inputs.run_id }} revision {{ inputs.revision }}: decide in the "
                    "handover reviewer app. This pause mirrors that decision; it releases nothing.",
                    "approveLabel": "Mirror approval",
                    "rejectLabel": "Mirror rejection",
                },
            },
            {
                "name": "record_outcome",
                "type": "console",
                "with": {
                    "message": "Mirrored decision for {{ inputs.run_id }}: {{ steps.await_review.output | json }}"
                },
            },
        ],
    }


def workflow_yaml(assessor_model: str, critic_model: str) -> str:
    return yaml.safe_dump(workflow(assessor_model, critic_model), sort_keys=False, allow_unicode=True, width=1_000_000)


def rendered(assessor_model: str, critic_model: str) -> dict[str, str]:
    """Relative path -> file content, exactly as committed under variants/elastic-native/."""
    files = {f"agents/{a['id']}.json": json.dumps(a, indent=2, ensure_ascii=False) + "\n" for a in agents()}
    files[f"workflows/{WORKFLOW_ID}.yaml"] = workflow_yaml(assessor_model, critic_model)
    return files


def assets_version(files: dict[str, str]) -> str:
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(path.encode() + b"\0" + files[path].encode() + b"\0")
    return "sha256:" + h.hexdigest()[:16]
