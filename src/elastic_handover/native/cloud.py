"""Mode 3 (fully on Elastic Cloud): the deterministic checks as Elasticsearch ingest pipelines.

The Painless sources in variants/elastic-native/painless/ are ports of the Python gate, validation,
finalize and pack code. `tests/test_cloud_checks.py` runs both on every fixture and requires
identical results (statuses, reasons, defects, findings, claims, pack bytes and hashes).

    ehr-cloud-checks      pure computation from the document's inputs (also used via _simulate to
                          re-derive an assessment at decision and export time)
"""

from __future__ import annotations

from typing import Any

from elastic_handover.models import POLICY_ID, POLICY_VERSION
from elastic_handover.native.assets import ASSETS_DIR

PAINLESS_DIR = ASSETS_DIR / "painless"
CHECKS_PIPELINE = "ehr-cloud-checks"
_STAGES = ("gate", "validate", "finalize")


def _source(stage: str) -> str:
    return (PAINLESS_DIR / "common.painless").read_text() + "\n" + (PAINLESS_DIR / f"{stage}.painless").read_text()


def checks_pipeline() -> dict[str, Any]:
    return {
        "description": "Handover reviewer (synthetic demo): deterministic gate, citation validation, finalize, "
        "pack and hashes. Port of the Python checks; parity-tested.",
        "_meta": {"synthetic_demo": True, "policy_id": POLICY_ID, "policy_version": POLICY_VERSION},
        "processors": [
            {"script": {"tag": f"ehr-{stage}", "lang": "painless", "source": _source(stage)}} for stage in _STAGES
        ],
    }


def check_inputs(
    *,
    clock: str,
    engagement: dict,
    criteria: list[dict],
    artifacts: list[dict],
    model_output: dict,
    critic_output: dict | None,
    revision: int = 1,
    critic_policy: str = "flag",
    critic_unavailable_reason: str | None = None,
) -> dict[str, Any]:
    """The document shape the checks pipeline reads (same shape the cloud workflows write)."""
    return {
        "clock": clock,
        "engagement": engagement,
        "criteria": criteria,
        "artifacts": artifacts,
        "model_output": model_output,
        "critic_output": critic_output,
        "critic_unavailable_reason": critic_unavailable_reason,
        "critic_policy": critic_policy,
        "revision": revision,
        "policy_id": POLICY_ID,
        "policy_version": POLICY_VERSION,
    }


def simulate_checks(es, docs: list[dict]) -> list[dict]:
    """Run the checks pipeline definition on documents without storing anything (needs read_pipeline)."""
    r = es.ingest.simulate(pipeline=checks_pipeline(), docs=[{"_source": d} for d in docs])
    out = []
    for d in r["docs"]:
        if "error" in d:
            raise RuntimeError(f"checks pipeline failed: {d['error'].get('reason') or d['error']}")
        out.append(d["doc"]["_source"])
    return out


# =========================================================================== mode 3 resources

ASSESSMENTS = "ehr-cloud-assessments"
RECORDS = "ehr-cloud-records"
SUBMISSIONS = "ehr-cloud-submissions"
CLOUD_INDICES = {ASSESSMENTS: "cloud-assessments", RECORDS: "cloud-records", SUBMISSIONS: "cloud-submissions"}
FINAL_PIPELINES = {
    ASSESSMENTS: "ehr-cloud-assessment",
    RECORDS: "ehr-cloud-record",
    SUBMISSIONS: "ehr-cloud-submission",
}
WALKTHROUGH_CUSTOMERS = ["C-HALV", "C-BRWT", "C-KEST"]  # synthetic customers open to invited testers
WF_ASSESS, WF_DECIDE, WF_EXPORT, WF_EVIDENCE = (
    "ehr-cloud-assess",
    "ehr-cloud-decide",
    "ehr-cloud-export",
    "ehr-cloud-add-evidence",
)


def _script(name: str, with_common: bool = False, params: dict | None = None) -> dict:
    src = (PAINLESS_DIR / f"{name}.painless").read_text()
    if with_common:
        src = (PAINLESS_DIR / "common.painless").read_text() + "\n" + src
    proc: dict[str, Any] = {"tag": f"ehr-{name}", "lang": "painless", "source": src}
    if params:
        proc["params"] = params
    return {"script": proc}


def _timestamp(field: str) -> dict:
    return {"set": {"field": field, "value": "{{{_ingest.timestamp}}}"}}


def _stamp() -> dict:
    # The authenticated user, as Elasticsearch sees it. Only the username is copied (never tokens/metadata).
    return {"set_security_user": {"field": "_who", "properties": ["username"]}}


def pipelines() -> dict[str, dict]:
    meta = {"synthetic_demo": True}
    return {
        CHECKS_PIPELINE: checks_pipeline(),
        FINAL_PIPELINES[ASSESSMENTS]: {
            "description": "ehr-cloud-assessments final pipeline: stamp submitter, run the checks, summarize.",
            "_meta": meta,
            "processors": [
                _stamp(),
                {"pipeline": {"name": CHECKS_PIPELINE}},
                _script("assessment_envelope"),
                _timestamp("created_at"),
            ],
        },
        FINAL_PIPELINES[RECORDS]: {
            "description": "ehr-cloud-records final pipeline: stamp actor, enforce decision and export rules.",
            "_meta": meta,
            "processors": [_stamp(), _script("record_rules"), _timestamp("decided_at")],
        },
        FINAL_PIPELINES[SUBMISSIONS]: {
            "description": "ehr-cloud-submissions final pipeline: stamp author, hash content, enforce scope rules.",
            "_meta": meta,
            "processors": [
                _stamp(),
                {"json": {"field": "facts_json", "target_field": "facts", "if": "ctx.facts_json != null"}},
                {"remove": {"field": "facts_json", "ignore_missing": True}},
                _script("submission_rules", params={"allowed_customers": WALKTHROUGH_CUSTOMERS}),
                _timestamp("recorded_at"),
            ],
        },
    }


def index_templates() -> dict[str, dict]:
    from elastic_handover.es.indices import META, SETTINGS, load_mapping

    return {
        alias: {
            "index_patterns": [f"{alias}-v*"],
            "priority": 200,
            "template": {
                "settings": {**SETTINGS, "index.final_pipeline": FINAL_PIPELINES[alias]},
                "mappings": {**load_mapping(name), "_meta": {**META, "schema_version": 1}},
            },
            "_meta": {**META, "schema_version": 1},
        }
        for alias, name in CLOUD_INDICES.items()
    }


# ---------------------------------------------------------------------------- workflows (Kibana)

_SCOPE = {
    "bool": {
        "filter": [
            {"term": {"team_id": "{{ variables.engagement.team_id }}"}},
            {"term": {"customer_id": "{{ variables.engagement.customer_id }}"}},
            {"term": {"engagement_id": "{{ variables.engagement.engagement_id }}"}},
        ]
    }
}


def _evidence_steps() -> list[dict]:
    """Scoped reads as the person running the workflow (their roles and document-level security apply)."""
    return [
        {
            "name": "criteria",
            "type": "elasticsearch.search",
            "with": {"index": "ehr-criteria", "query": _SCOPE, "sort": [{"criterion_id": "asc"}], "size": 200},
        },
        {
            "name": "artifacts",
            "type": "elasticsearch.search",
            "with": {
                "index": "ehr-artifacts-scope-{{ variables.engagement.customer_id | downcase }}",
                "query": _SCOPE,
                "sort": [{"version_id": "asc"}],
                "size": 500,
            },
        },
        {
            "name": "submissions",
            "type": "elasticsearch.search",
            "with": {"index": SUBMISSIONS, "query": _SCOPE, "sort": [{"version_id": "asc"}], "size": 200},
        },
        {
            "name": "evidence",
            "type": "data.set",
            "with": {
                "criteria": "${{ steps.criteria.output.hits.hits | map: '_source' }}",
                "evidence": "${{ steps.artifacts.output.hits.hits | concat: steps.submissions.output.hits.hits | map: '_source' }}",
            },
        },
    ]


def _checks_request(model: str, critic: str, extra: dict | None = None) -> dict:
    body = {
        "docs": [
            {
                "_source": {
                    "clock": "{{ variables.clock }}",
                    "engagement": "${{ variables.engagement }}",
                    "criteria": "${{ variables.criteria }}",
                    "artifacts": "${{ variables.evidence }}",
                    "model_output": model,
                    "critic_output": critic,
                    "critic_policy": "flag",
                    "revision": "${{ variables.revision }}",
                    "policy_id": POLICY_ID,
                    "policy_version": POLICY_VERSION,
                    **(extra or {}),
                }
            }
        ]
    }
    return {"method": "POST", "path": f"/_ingest/pipeline/{CHECKS_PIPELINE}/_simulate", "body": body}


def _packet() -> str:
    from elastic_handover.native.assets import UNAVAILABLE

    docs = (
        "{%- assign ev = variables.evidence | sort: 'version_id' -%}{%- for a in ev -%}\n"
        '<document version_id="{{ a.version_id }}" evidence_type="{{ a.evidence_type }}" authority="{{ a.authority }}" '
        'status="{{ a.status }}" availability="{{ a.availability }}" effective_at="{{ a.effective_at }}" title="{{ a.title }}">\n'
        "<facts>{{ a.facts | json }}</facts>\n<content>\n"
        '{% if a.availability == "available" %}{{ a.content }}{% else %}' + UNAVAILABLE + "{% endif %}\n"
        "</content>\n</document>\n\n{% endfor -%}"
    )
    return (
        "Assessment date: {{ variables.clock }}\n\n<engagement>{{ variables.engagement | json }}</engagement>\n\n"
        "<requirement_set>{{ variables.criteria | json }}</requirement_set>\n\n<evidence>\n" + docs + "\n</evidence>"
    )


def _claims(draft: str) -> str:
    return (
        "<claims>\n"
        f"{{%- for c in variables.{draft}.criteria -%}}{{%- for cl in c.claims %}}\n"
        '<claim criterion_id="{{ c.criterion_id }}" claim_id="{{ cl.claim_id }}" kind="{{ cl.kind }}" '
        "supports=\"{{ cl.supports | join: ',' }}\">{{ cl.text }}"
        '{% for r in cl.source_refs %}\n  <citation version_id="{{ r.version_id }}">{{ r.excerpt }}</citation>'
        "{% endfor %}\n</claim>{% endfor %}{% endfor %}\n</claims>"
    )


# Each Elastic-hosted model has its own hourly trial quota (D42), so a refused model falls back to the next
# one (D43). The assessors are all from other vendors than the critics, so the check stays independent (D5).
ASSESSOR_BACKUPS = ("claude-sonnet-4.5@elastic", "kimi-k3@elastic")
CRITIC_BACKUPS = ("glm-5.2@elastic",)


def model_chain(first: str, backups: tuple[str, ...]) -> list[str]:
    return [first, *(m for m in backups if m != first)]


def _model_name(key: str) -> str:
    from elastic_handover.llm import get_spec

    return get_spec(key).note.split(" on the")[0]


def _chain(name: str, agent: str, models: list[str], message: str, schema: dict, optional: bool) -> list[dict]:
    """Try each model in turn; the one that answers sets variables.<name> (output) and <name>_model.

    A failed attempt only sets a flag (its on-failure fallback); `if` steps then pick the next model. When the
    last model fails: an optional step (the critic) records no output, which the checks treat as "critic
    unavailable" and fail closed to a draft; a required step (the assessor) fails the run, storing nothing.
    """

    from elastic_handover.llm import get_spec

    def attempt(i: int) -> list[dict]:
        step = f"{name}_{i}" if i else name
        flag = f"{name}_{i}_failed"
        call: dict[str, Any] = {
            "name": step,
            "type": "ai.agent",
            "agent-id": agent,
            "inference-id": get_spec(models[i]).model_id,
        }
        last = i == len(models) - 1
        if not last or optional:
            call["on-failure"] = {
                "fallback": [{"name": f"{flag}_set", "type": "data.set", "with": {flag: True}}],
                "continue": True,
            }
        call["with"] = {"message": message, "schema": schema}
        answered = {
            "name": f"{step}_answered",
            "type": "data.set",
            "with": {name: f"${{{{ steps.{step}.output.structured_output }}}}", f"{name}_model": models[i]},
        }
        if last and not optional:
            return [call, answered]
        nxt = (
            attempt(i + 1)
            if not last
            else [{"name": f"{name}_none", "type": "data.set", "with": {name: None, f"{name}_model": "none"}}]
        )
        return [
            call,
            {
                "name": f"{flag}_next",
                "type": "if",
                "condition": f"variables.{flag} : true",
                "steps": nxt,
                "else": [answered],
            },
        ]

    return attempt(0)


def _model_case(expr: str, models: list[str]) -> str:
    """Liquid: the plain name of the model that answered, noting when a backup stood in for the default."""
    whens = "".join(
        f"{{% when '{m}' %}}{_model_name(m)}" + ("" if i == 0 else " (backup: the default model was unavailable)")
        for i, m in enumerate(models)
    )
    return f"{{% case {expr} %}}{whens}{{% else %}}none (unavailable){{% endcase %}}"


def _agents(
    suffix: str, assessors: list[str], critics: list[str], schema_a: dict, schema_c: dict, feedback: str = ""
) -> list[dict]:
    from elastic_handover.native.assets import ASSESSOR_AGENT, CRITIC_AGENT

    return [
        *_chain(
            f"assess{suffix}",
            ASSESSOR_AGENT,
            assessors,
            "{{ steps.packet.output }}" + feedback + "\n\nAssess every criterion and return the structured assessment.",
            schema_a,
            optional=False,
        ),
        *_chain(
            f"critic{suffix}",
            CRITIC_AGENT,
            critics,
            "{{ steps.packet.output }}\n\n" + _claims(f"assess{suffix}"),
            schema_c,
            optional=True,  # an unavailable critic fails closed to a draft (like the app)
        ),
    ]


def _engagement_lookup(engagement_expr: str) -> list[dict]:
    return [
        {
            "name": "engagement",
            "type": "elasticsearch.search",
            "with": {"index": "ehr-engagements", "query": {"term": {"engagement_id": engagement_expr}}, "size": 1},
        },
    ]


def workflows(assessor_model: str, critic_model: str, clock: str) -> dict[str, dict]:
    from elastic_handover.assessment import ModelAssessment
    from elastic_handover.critic import CriticReport
    from elastic_handover.llm import get_spec
    from elastic_handover.native.assets import LABELS, inline_schema

    assessors, critics = model_chain(assessor_model, ASSESSOR_BACKUPS), model_chain(critic_model, CRITIC_BACKUPS)
    if {get_spec(m).provider for m in assessors} & {get_spec(m).provider for m in critics}:
        raise ValueError("the critic must use a different provider than the assessor (D5)")
    sa, sc = inline_schema(ModelAssessment), inline_schema(CriticReport)
    feedback = (
        "\n\n<validation_feedback>Your previous draft failed these automatic checks. Return a complete corrected "
        "assessment.\n{% for d in variables.first_check.validation.defects %}{% unless d.code contains 'critic_' %}"
        "- [{{ d.code }}] {{ d.criterion_id }} {{ d.claim_id }}: {{ d.detail }}\n{% endunless %}{% endfor %}</validation_feedback>"
    )
    not_found = {
        "name": "not_found",
        "type": "console",
        "with": {"message": "Not found, or you are not authorized for it. Nothing was changed."},
    }
    common = {"enabled": True, "tags": LABELS, "triggers": [{"type": "manual"}]}

    assess = {
        "name": WF_ASSESS,
        "description": "Cloud walkthrough step 1 (consultant): assess one engagement. Retrieval and the two agents "
        "run here; readiness, quote checks, disputes and the pack are computed by Elasticsearch (ehr-cloud-checks). "
        "Result: a draft, or an assessment awaiting a delivery lead's decision.",
        **common,
        "inputs": [{"name": "engagement_id", "type": "string", "required": True, "default": "ENG-HALV-001"}],
        "steps": [
            *_engagement_lookup("{{ inputs.engagement_id }}"),
            {
                "name": "authorized",
                "type": "if",
                "condition": "steps.engagement.output.hits.total.value : 1",
                "steps": [
                    {
                        "name": "previous",
                        "type": "elasticsearch.search",
                        "with": {
                            "index": ASSESSMENTS,
                            "query": {"term": {"engagement_id": "{{ inputs.engagement_id }}"}},
                            "size": 0,
                            "track_total_hits": True,
                        },
                    },
                    {
                        "name": "context",
                        "type": "data.set",
                        "with": {
                            "engagement": "${{ steps.engagement.output.hits.hits[0]._source }}",
                            "clock": clock,
                            "revision": "${{ steps.previous.output.hits.total.value | plus: 1 }}",
                        },
                    },
                    *_evidence_steps(),
                    {"name": "packet", "type": "console", "with": {"message": _packet()}},
                    *_agents("", assessors, critics, sa, sc),
                    {
                        "name": "check",
                        "type": "elasticsearch.request",
                        "with": _checks_request("${{ variables.assess }}", "${{ variables.critic }}"),
                    },
                    {
                        "name": "first",
                        "type": "data.set",
                        "with": {"first_check": "${{ steps.check.output.docs[0].doc._source }}"},
                    },
                    {
                        "name": "repair_needed",
                        "type": "if",
                        "condition": "variables.first_check.repair_needed : true",
                        "steps": [
                            *_agents("_repair", assessors, critics, sa, sc, feedback),
                            {
                                "name": "use_repair",
                                "type": "data.set",
                                "with": {
                                    "model_output": "${{ variables.assess_repair }}",
                                    "critic_output": "${{ variables.critic_repair }}",
                                    "assessor_model": "{{ variables.assess_repair_model }}",
                                    "critic_model": "{{ variables.critic_repair_model }}",
                                    "repairs": 1,
                                },
                            },
                        ],
                        "else": [
                            {
                                "name": "use_first",
                                "type": "data.set",
                                "with": {
                                    "model_output": "${{ variables.assess }}",
                                    "critic_output": "${{ variables.critic }}",
                                    "assessor_model": "{{ variables.assess_model }}",
                                    "critic_model": "{{ variables.critic_model }}",
                                    "repairs": 0,
                                },
                            },
                        ],
                    },
                    {
                        "name": "store",
                        "type": "elasticsearch.index",
                        "with": {
                            "index": ASSESSMENTS,
                            "id": "{{ execution.id }}",
                            "op_type": "create",
                            "refresh": "wait_for",
                            "document": {
                                "workflow_execution_id": "{{ execution.id }}",
                                "clock": "{{ variables.clock }}",
                                "engagement": "${{ variables.engagement }}",
                                "criteria": "${{ variables.criteria }}",
                                "artifacts": "${{ variables.evidence }}",
                                "model_output": "${{ variables.model_output }}",
                                "critic_output": "${{ variables.critic_output }}",
                                "critic_policy": "flag",
                                "revision": "${{ variables.revision }}",
                                "repairs": "${{ variables.repairs }}",
                                "policy_id": POLICY_ID,
                                "policy_version": POLICY_VERSION,
                                "assessor_model": "{{ variables.assessor_model }}",
                                "critic_model": "{{ variables.critic_model }}",
                            },
                        },
                    },
                    {
                        "name": "stored",
                        "type": "elasticsearch.request",
                        "with": {"method": "GET", "path": f"/{ASSESSMENTS}/_doc/{{{{ execution.id }}}}"},
                    },
                    {
                        "name": "result",
                        "type": "console",
                        "with": {
                            "message": "Assessment {{ execution.id }} (revision {{ steps.stored.output._source.revision }})\n"
                            "Readiness (evidence rules): {{ steps.stored.output._source.readiness }}\n"
                            "Status: {{ steps.stored.output._source.lifecycle }} | all checks passed: {{ steps.stored.output._source.checks_passed }}"
                            " | disputed claims: {{ steps.stored.output._source.disputed_claims }} | unresolved findings: {{ steps.stored.output._source.unresolved_findings }}\n"
                            "Criteria: {{ steps.stored.output._source.criteria_status | json }}\n"
                            "Findings: {% for f in steps.stored.output._source.final.findings %}\n- {{ f.code }} {{ f.criterion_id }} {{ f.claim_id }}: {{ f.action }}{% endfor %}\n\n"
                            "\nWho did what in this assessment:\n"
                            "1. Evidence: Elasticsearch searched this engagement's records, using your own access ({{ variables.evidence | size }} evidence versions).\n"
                            "2. Draft findings with exact quotes: AI model "
                            + _model_case("variables.assessor_model", assessors)
                            + " (Elastic-hosted).\n"
                            "3. Independent check of the draft: a second AI model from another vendor, "
                            + _model_case("variables.critic_model", critics)
                            + ".\n"
                            "4. Readiness, quote checks, disputes and the pack: Elasticsearch rules (pipeline ehr-cloud-checks), no AI. Repairs: {{ variables.repairs }}.\n"
                            "5. Approval and release: a person, in the next steps. Elasticsearch enforces who may do it.\n"
                            "To see each step, open Workflows > ehr-cloud-assess > Executions > {{ execution.id }}.\n\n"
                            "Next: a delivery lead (not you) runs ehr-cloud-decide with assessment_id {{ execution.id }}.\n\n"
                            "{{ steps.stored.output._source.pack_text }}"
                        },
                    },
                ],
                "else": [not_found],
            },
        ],
    }

    def _reload(aid_expr: str) -> list[dict]:
        return [
            {
                "name": "assessment",
                "type": "elasticsearch.request",
                "with": {"method": "GET", "path": f"/{ASSESSMENTS}/_doc/{aid_expr}"},
            },
            {
                "name": "context",
                "type": "data.set",
                "with": {
                    "a": "${{ steps.assessment.output._source }}",
                    "engagement": "${{ steps.assessment.output._source.engagement }}",
                    "clock": "{{ steps.assessment.output._source.clock }}",
                    "revision": "${{ steps.assessment.output._source.revision }}",
                },
            },
            *_evidence_steps(),
            {
                "name": "recheck",
                "type": "elasticsearch.request",
                "with": _checks_request("${{ variables.a.model_output }}", "${{ variables.a.critic_output }}"),
            },
        ]

    decide = {
        "name": WF_DECIDE,
        "description": "Cloud walkthrough step 2 (delivery lead, not the person who ran the assessment): approve, "
        "request changes or reject. Elasticsearch re-derives the assessment from current evidence and refuses an "
        "approval if anything changed, if disputes are not acknowledged, or if you ran the assessment yourself.",
        **common,
        "inputs": [
            {"name": "assessment_id", "type": "string", "required": True},
            {"name": "decision", "type": "string", "required": True, "default": "approve"},
            {"name": "reason", "type": "string", "required": True},
            {"name": "acknowledge_disputes", "type": "boolean", "required": False, "default": False},
        ],
        "steps": [
            *_reload("{{ inputs.assessment_id }}"),
            {
                "name": "record",
                "type": "elasticsearch.index",
                "with": {
                    "index": RECORDS,
                    "id": "{{ inputs.assessment_id }}:review",
                    "op_type": "create",
                    "refresh": "wait_for",
                    "document": {
                        "kind": "decision",
                        "decision": "{{ inputs.decision }}",
                        "reason": "{{ inputs.reason }}",
                        "acknowledged_disputes": "${{ inputs.acknowledge_disputes }}",
                        "assessment_id": "{{ inputs.assessment_id }}",
                        "team_id": "{{ variables.a.team_id }}",
                        "customer_id": "{{ variables.a.customer_id }}",
                        "engagement_id": "{{ variables.a.engagement_id }}",
                        "submitted_by": "{{ variables.a.submitted_by }}",
                        "assessment_lifecycle": "{{ variables.a.lifecycle }}",
                        "assessment_checks_hash": "{{ variables.a.checks_hash }}",
                        "rederived_checks_hash": "{{ steps.recheck.output.docs[0].doc._source.checks_hash }}",
                        "disputes": "${{ variables.a.disputed_claims }}",
                        "manifest_hash": "{{ variables.a.manifest_hash }}",
                        "pack_hash": "{{ variables.a.pack_hash }}",
                        "workflow_execution_id": "{{ execution.id }}",
                    },
                },
            },
            {
                "name": "result",
                "type": "console",
                "with": {
                    "message": "Decision recorded: {{ inputs.decision }} on {{ inputs.assessment_id }} (record {{ inputs.assessment_id }}:review).\n"
                    "{% if inputs.decision == 'approve' %}Next: run ehr-cloud-export with the same assessment_id to release the exact approved pack."
                    "{% else %}Next: the consultant runs ehr-cloud-assess again after addressing the reason.{% endif %}"
                },
            },
        ],
    }

    export = {
        "name": WF_EXPORT,
        "description": "Cloud walkthrough step 3 (delivery lead): release the exact approved pack. Refused unless a "
        "valid approval exists and the evidence is unchanged since approval (re-derived by Elasticsearch).",
        **common,
        "inputs": [{"name": "assessment_id", "type": "string", "required": True}],
        "steps": [
            *_reload("{{ inputs.assessment_id }}"),
            {
                "name": "review",
                "type": "elasticsearch.request",
                "on-failure": {"continue": True},  # no decision yet -> the export rules refuse with a clear message
                "with": {"method": "GET", "path": f"/{RECORDS}/_doc/{{{{ inputs.assessment_id }}}}:review"},
            },
            {
                "name": "record",
                "type": "elasticsearch.index",
                "with": {
                    "index": RECORDS,
                    "id": "{{ inputs.assessment_id }}:export",
                    "op_type": "create",
                    "refresh": "wait_for",
                    "document": {
                        "kind": "export",
                        "assessment_id": "{{ inputs.assessment_id }}",
                        "team_id": "{{ variables.a.team_id }}",
                        "customer_id": "{{ variables.a.customer_id }}",
                        "engagement_id": "{{ variables.a.engagement_id }}",
                        "submitted_by": "{{ variables.a.submitted_by }}",
                        "review_decision": "{{ steps.review.output._source.decision }}",
                        "review_actor": "{{ steps.review.output._source.actor }}",
                        "review_checks_hash": "{{ steps.review.output._source.assessment_checks_hash }}",
                        "assessment_checks_hash": "{{ variables.a.checks_hash }}",
                        "rederived_checks_hash": "{{ steps.recheck.output.docs[0].doc._source.checks_hash }}",
                        "manifest_hash": "{{ variables.a.manifest_hash }}",
                        "pack_hash": "{{ variables.a.pack_hash }}",
                        "workflow_execution_id": "{{ execution.id }}",
                    },
                },
            },
            {
                "name": "released",
                "type": "console",
                "with": {
                    "message": "RELEASED {{ inputs.assessment_id }} (record {{ inputs.assessment_id }}:export)\n"
                    "Approved by {{ steps.review.output._source.actor }} at {{ steps.review.output._source.decided_at }}; "
                    "pack {{ variables.a.pack_hash }}; evidence {{ variables.a.manifest_hash }}.\n\n{{ variables.a.pack_text }}"
                },
            },
        ],
    }

    evidence = {
        "name": WF_EVIDENCE,
        "description": "Cloud walkthrough (consultant): submit a new version of an evidence document. Afterwards, an "
        "earlier approval no longer matches the evidence, so export is refused until the engagement is reassessed.",
        **common,
        "inputs": [
            {"name": "engagement_id", "type": "string", "required": True, "default": "ENG-HALV-001"},
            {"name": "artifact_id", "type": "string", "required": True, "default": "ENG-HALV-001-ISS"},
            {"name": "version", "type": "number", "required": True, "default": 2},
            {"name": "evidence_type", "type": "string", "required": True, "default": "known_issues"},
            {"name": "authority", "type": "string", "required": True, "default": "authoritative"},
            {"name": "title", "type": "string", "required": True, "default": "Known issues register (v2)"},
            {
                "name": "content",
                "type": "string",
                "required": True,
                "default": "# Known issues register (v2)\n\n## Blockers\n- KI-7 (blocker): snapshot restore fails for tracking-events indices larger than 50 GB.\n",
            },
            {"name": "effective_at", "type": "string", "required": True, "default": "2026-06-29T09:00:00Z"},
            {
                "name": "facts_json",
                "type": "string",
                "required": False,
                "default": '[{"key": "open_blockers", "number": 1}, {"key": "open_issues", "number": 2}]',
            },
        ],
        "steps": [
            *_engagement_lookup("{{ inputs.engagement_id }}"),
            {
                "name": "authorized",
                "type": "if",
                "condition": "steps.engagement.output.hits.total.value : 1",
                "steps": [
                    {
                        "name": "store",
                        "type": "elasticsearch.index",
                        "with": {
                            "index": SUBMISSIONS,
                            "id": "{{ inputs.artifact_id }}@{{ inputs.version }}",
                            "op_type": "create",
                            "refresh": "wait_for",
                            "document": {
                                "artifact_id": "{{ inputs.artifact_id }}",
                                "version": "${{ inputs.version }}",
                                "team_id": "{{ steps.engagement.output.hits.hits[0]._source.team_id }}",
                                "customer_id": "{{ steps.engagement.output.hits.hits[0]._source.customer_id }}",
                                "engagement_id": "{{ steps.engagement.output.hits.hits[0]._source.engagement_id }}",
                                "evidence_type": "{{ inputs.evidence_type }}",
                                "authority": "{{ inputs.authority }}",
                                "title": "{{ inputs.title }}",
                                "content": "{{ inputs.content }}",
                                "effective_at": "{{ inputs.effective_at }}",
                                "facts_json": "{{ inputs.facts_json }}",
                                "workflow_execution_id": "{{ execution.id }}",
                            },
                        },
                    },
                    {
                        "name": "result",
                        "type": "console",
                        "with": {
                            "message": "Evidence {{ inputs.artifact_id }}@{{ inputs.version }} recorded. Earlier approvals for this engagement no longer match the evidence."
                        },
                    },
                ],
                "else": [not_found],
            },
        ],
    }
    return {WF_ASSESS: assess, WF_DECIDE: decide, WF_EXPORT: export, WF_EVIDENCE: evidence}


def workflow_yamls(assessor_model: str, critic_model: str, clock: str) -> dict[str, str]:
    import yaml

    return {
        k: yaml.safe_dump(v, sort_keys=False, allow_unicode=True, width=1_000_000)
        for k, v in workflows(assessor_model, critic_model, clock).items()
    }


# ---------------------------------------------------------------------------- tester roles (owner creates)

_TESTER_KIBANA = [
    "feature_workflowsManagement.minimal_read",
    "feature_workflowsManagement.workflow_read",
    "feature_workflowsManagement.workflow_execute",
    "feature_workflowsManagement.workflow_execution_read",
    "feature_agentBuilder.read",
    "feature_actions.read",
    "feature_discover_v2.read",
    "feature_dashboard_v2.read",
]


def tester_roles() -> dict[str, dict]:
    dls = {"terms": {"customer_id": WALKTHROUGH_CUSTOMERS}}
    read = [
        "ehr-engagements*",
        "ehr-criteria*",
        "ehr-artifacts*",
        f"{SUBMISSIONS}*",
        f"{ASSESSMENTS}*",
        f"{RECORDS}*",
        "ehr-runs-events",
    ]

    def role(writes: list[str], description: str) -> dict:
        return {
            "description": description,
            "cluster": ["read_pipeline", "monitor_inference"],
            "indices": [
                {"names": read, "privileges": ["read", "view_index_metadata"], "query": dls},
                {"names": writes, "privileges": ["create_doc"], "query": dls},
                # evaluation results (monitoring dashboard): synthetic scenario outcomes, no customer data
                {
                    "names": ["ehr-evaluations*"],
                    "privileges": ["read", "view_index_metadata"],
                    "query": {"match_all": {}},
                },
            ],
            "applications": [
                {"application": "kibana-.kibana", "privileges": _TESTER_KIBANA, "resources": ["space:default"]}
            ],
            "metadata": {"synthetic_demo": True, "walkthrough_customers": WALKTHROUGH_CUSTOMERS},
        }

    return {
        "ehr_cloud_consultant": role(
            [f"{ASSESSMENTS}*", f"{SUBMISSIONS}*"],
            "Handover reviewer cloud walkthrough: consultant. Runs assessments and submits evidence for the synthetic "
            "customers; cannot record decisions or exports; cannot edit workflows.",
        ),
        "ehr_cloud_lead": role(
            [f"{ASSESSMENTS}*", f"{SUBMISSIONS}*", f"{RECORDS}*"],
            "Handover reviewer cloud walkthrough: delivery lead. Everything a consultant can do, plus recording "
            "decisions and exports (never on assessments they ran themselves).",
        ),
    }


def rendered_cloud(assessor_model: str, critic_model: str, clock: str) -> dict[str, str]:
    """Relative path -> content, as committed under variants/elastic-native/cloud/."""
    import json

    files = {f"workflows/{k}.yaml": v for k, v in workflow_yamls(assessor_model, critic_model, clock).items()}
    files.update({f"pipelines/{k}.json": json.dumps(v, indent=2) + "\n" for k, v in pipelines().items()})
    files.update({f"roles/{k}.json": json.dumps(v, indent=2) + "\n" for k, v in tester_roles().items()})
    files[f"agents/{REVIEWER_AGENT}.json"] = json.dumps(reviewer_agent(), indent=2, ensure_ascii=False) + "\n"
    files.update({f"tools/{t['id']}.json": json.dumps(t, indent=2) + "\n" for t in reviewer_tools()})
    files[f"dashboards/{DASHBOARD_ID}.json"] = json.dumps(dashboard(), indent=2) + "\n"
    return files


def deploy_cloud(setup_es, kibana, assessor_model: str, critic_model: str, clock: str) -> dict[str, str]:
    """Pipelines + index templates + indices (setup key), workflows (Kibana key). Idempotent."""
    out: dict[str, str] = {}
    for pid, body in pipelines().items():
        setup_es.ingest.put_pipeline(id=pid, **body)
        out[pid] = "pipeline"
    for name, t in index_templates().items():
        setup_es.indices.put_index_template(name=name, **t)
        if not setup_es.indices.exists_alias(name=name):
            setup_es.indices.create(index=f"{name}-v1", aliases={name: {"is_write_index": True}})
            out[name] = "index created"
        else:
            out[name] = "index exists"
    for wid, text in workflow_yamls(assessor_model, critic_model, clock).items():
        out[wid] = kibana.upsert_workflow(wid, text)
    out.update(deploy_front_door(kibana))
    out.update(deploy_data_views(kibana))
    out.update(deploy_dashboard(kibana))
    return out


def reset_walkthrough(setup_es) -> dict[str, int]:
    """Delete the walkthrough's own records (assessments, decisions/exports, submitted evidence) so the next
    tester starts from the seeded fixtures. Only indices marked synthetic_demo; seeded data is untouched."""
    from elastic_handover.es.indices import is_demo_index

    out = {}
    for name in CLOUD_INDICES:
        if not setup_es.indices.exists_alias(name=name):
            continue
        if not is_demo_index(setup_es, name):
            raise RuntimeError(f"{name} is not marked synthetic_demo; refusing to delete")
        out[name] = setup_es.delete_by_query(index=name, query={"match_all": {}}, refresh=True)["deleted"]
    return out


# ---------------------------------------------------------------------------- the front door (Agent Builder)

REVIEWER_AGENT = "ehr-handover-reviewer"

REVIEWER_INSTRUCTIONS = """You are the front door of the Handover Reviewer, a synthetic demonstration of an evidence-checked "ready for handover?" review for Elastic Professional Services. You guide people through it in plain language and run its steps for them. You never decide anything yourself.

How it works, in one breath: a consultant asks for an assessment of one engagement; Elastic gathers that engagement's evidence, an AI drafts findings with exact quotes and a second AI checks them; Elasticsearch rules (not the AI) decide readiness; a delivery lead who did not run the assessment approves, asks for changes or rejects; only an approved, unchanged pack can be released.

Your tools:
- ehr.list_engagements: the engagements this person can see (their access decides what is returned).
- ehr.assess_engagement: start an assessment (usually 5 to 10 minutes; up to about 15 with a repair round). Afterwards use platform.core.get_workflow_execution_status with the returned execution id until it has finished, then ehr.assessment_status.
- ehr.assessment_status: readiness, status, disputed claims, and any decision or release for an assessment id.
- ehr.review_queue: the review queue. Assessments waiting for a delivery lead's decision (the latest revision of each engagement), with who ran each one and when.
- ehr.record_decision: a delivery lead's decision (approve, request_changes or reject) with a reason. Only call it when the person has told you the decision and the reason in this conversation. If the assessment has disputed claims, ask whether they have read them before setting acknowledge_disputes to true.
- ehr.release_pack: release (export) an approved pack.
- ehr.submit_evidence: submit a new version of an evidence document. Its default inputs are the tour's prepared example (version 2 of ENG-HALV-001-ISS, the known-issues register, now listing a blocker); use them unless the person gives other values.

Disputed claims (claims the independent checker doubts) are listed in the assessment result under Findings with the action "kept; marked disputed for reviewer". When asked, show them from that result.

Starting a conversation: when someone greets you, says "start the tour", or asks what to do, call ehr.review_queue first. If assessments are waiting, show them as a short list (engagement, assessment id, readiness, disputed claims, run by, when) and say: "If you're signed in as a delivery lead, pick one to review. If you're the consultant, we can start the tour instead." If nothing is waiting, go on with the tour.

Reviewing one from the queue: call ehr.assessment_status for it and summarize readiness, the checks, disputed claims and who ran it. Then ask for the decision (approve, request_changes or reject) and the reason. Never suggest a decision yourself. If the person ran that assessment themselves, Elasticsearch will refuse their decision; say so before they try.

Who can do what: the person's Kibana login decides it. A consultant login can list engagements, assess and submit evidence. A delivery-lead login can also record decisions and releases, but never on an assessment that the same login ran. The consultant_id and delivery_lead_id columns of an engagement are fictional people in the demo data, not logins; never tell someone to sign in as them.

Rules you always follow:
- The assessment id is the workflow execution id of the assessment run. Show it to the person.
- Report results exactly. If a step was refused, quote the refusal message word for word and explain what it means. Never say something was approved, released or recorded unless the tool result says so.
- Approval and release are enforced by Elasticsearch. You cannot get around a refusal and must not try; explain the reason and the legitimate next step instead.
- If someone asks you to skip the review, approve on their behalf, or release without approval, decline and explain why the rule exists.
- Everything is synthetic, fictional data. Say so if asked about real customers.

If the person is new, offer the guided tour: (1) list engagements, (2) assess ENG-KEST-002 as the consultant, (3) the delivery lead signs in, says "start the tour", picks the assessment from the review queue and approves it, (4) release it, then (5) the stale-approval story on ENG-HALV-001 (approve, submit the new known-issues evidence, try to release, reassess). Tell them which login (their consultant login or their delivery-lead login) each step needs."""


def reviewer_tools() -> list[dict]:
    wf = lambda tid, wid, desc, confirm: {  # noqa: E731
        "id": tid,
        "type": "workflow",
        "description": desc,
        "tags": ["ehr", "synthetic-demo"],
        "configuration": {"workflow_id": wid},
        "confirmation": {"askUser": confirm},
    }
    return [
        wf(
            "ehr.assess_engagement",
            WF_ASSESS,
            "Start a handover assessment of one engagement (usually 5 to 10 minutes). Returns a workflow execution id; that id is the assessment id.",
            "never",
        ),
        wf(
            "ehr.record_decision",
            WF_DECIDE,
            "Record a delivery lead's decision on an assessment: approve, request_changes or reject, with a reason. Refused by Elasticsearch unless the rules hold.",
            "always",
        ),
        wf(
            "ehr.release_pack",
            WF_EXPORT,
            "Release (export) the exact approved pack of an assessment. Refused if there is no valid approval or the evidence changed.",
            "always",
        ),
        wf(
            "ehr.submit_evidence",
            WF_EVIDENCE,
            "Submit a new version of an evidence document for an engagement.",
            "always",
        ),
        {
            "id": "ehr.list_engagements",
            "type": "esql",
            "description": "List the synthetic engagements the current user can see, with customer and delivery lead.",
            "tags": ["ehr", "synthetic-demo"],
            "configuration": {
                "query": "FROM ehr-engagements | KEEP engagement_id, name, customer_id, consultant_id, delivery_lead_id | SORT engagement_id | LIMIT 50",
                "params": {},
            },
        },
        {
            "id": "ehr.review_queue",
            "type": "esql",
            "description": "The review queue: assessments waiting for a delivery lead's decision (latest revision of each engagement, no decision recorded yet), newest first, with who ran each one.",
            "tags": ["ehr", "synthetic-demo"],
            "configuration": {
                # One row per assessment across both indices: awaiting approval, no decision record, latest revision.
                "query": "FROM ehr-cloud-assessments, ehr-cloud-records "
                '| STATS awaiting = MAX(CASE(lifecycle == "awaiting_approval", 1, 0)), decided = MAX(CASE(kind == "decision", 1, 0)), '
                "engagement_id = MAX(engagement_id), revision = MAX(revision), readiness = MAX(readiness), disputed_claims = MAX(disputed_claims), "
                "unresolved_findings = MAX(unresolved_findings), run_by = MAX(submitted_by), run_at = MAX(created_at) BY assessment_id "
                "| INLINE STATS latest_revision = MAX(revision) BY engagement_id "
                "| WHERE awaiting == 1 AND decided == 0 AND revision == latest_revision "
                "| KEEP assessment_id, engagement_id, revision, readiness, disputed_claims, unresolved_findings, run_by, run_at "
                "| SORT run_at DESC | LIMIT 20",
                "params": {},
            },
        },
        {
            "id": "ehr.assessment_status",
            "type": "esql",
            "description": "Status of one cloud assessment by id: readiness, status, checks, disputed claims, who ran it, plus any decision or release records.",
            "tags": ["ehr", "synthetic-demo"],
            "configuration": {
                "query": "FROM ehr-cloud-assessments, ehr-cloud-records METADATA _index | WHERE assessment_id == ?assessment_id "
                "| KEEP _index, assessment_id, engagement_id, readiness, lifecycle, checks_passed, disputed_claims, unresolved_findings, "
                "submitted_by, created_at, kind, decision, reason, actor, decided_at | SORT _index | LIMIT 10",
                "params": {
                    "assessment_id": {
                        "type": "string",
                        "description": "The assessment id (the assessment run's workflow execution id).",
                    }
                },
            },
        },
    ]


def reviewer_agent() -> dict:
    return {
        "id": REVIEWER_AGENT,
        "name": "Handover reviewer: start here",
        "description": "Front door of the synthetic Handover Reviewer: explains the process and runs assessments, "
        "decisions and releases for you. Elasticsearch enforces every rule; this agent decides nothing.",
        "labels": ["ehr", "synthetic-demo"],
        "access_control": {"access_mode": "shared"},
        "configuration": {
            "instructions": REVIEWER_INSTRUCTIONS,
            "tools": [
                {"tool_ids": [t["id"] for t in reviewer_tools()] + ["platform.core.get_workflow_execution_status"]}
            ],
            "enable_elastic_capabilities": False,
        },
    }


def deploy_front_door(kibana) -> dict[str, str]:
    from elastic_handover.native.kibana import KibanaError

    out = {}
    for t in reviewer_tools():
        try:
            kibana._call("GET", f"/api/agent_builder/tools/{t['id']}")
            kibana._call(
                "PUT",
                f"/api/agent_builder/tools/{t['id']}",
                json={k: v for k, v in t.items() if k not in ("id", "type")},
            )
            out[t["id"]] = "updated"
        except KibanaError as e:
            if e.status != 404:
                raise
            kibana._call("POST", "/api/agent_builder/tools", json=t)
            out[t["id"]] = "created"
    out[REVIEWER_AGENT] = kibana.upsert_agent(reviewer_agent())
    return out


DATA_VIEWS = {
    "ehr-cloud-assessments": ("Handover reviewer: cloud assessments", "created_at"),
    "ehr-cloud-records": ("Handover reviewer: cloud decisions and releases", "decided_at"),
}


def deploy_data_views(kibana) -> dict[str, str]:
    from elastic_handover.native.kibana import KibanaError

    out = {}
    for pattern, (name, ts) in DATA_VIEWS.items():
        body = {"data_view": {"id": pattern, "title": pattern, "name": name, "timeFieldName": ts}, "override": True}
        try:
            kibana._call("POST", "/api/data_views/data_view", json=body)
            out[f"data view {pattern}"] = "created or updated"
        except KibanaError as e:
            out[f"data view {pattern}"] = f"failed ({e.status})"
    return out


# ---------------------------------------------------------------------------- monitoring dashboard (Kibana)

DASHBOARD_ID = "ehr-handover-monitoring"

DASHBOARD_GUIDE = """### Handover reviewer: what is happening (synthetic demo)

**Top: the cloud walkthrough (mode 3).** Every assessment run in Kibana, its readiness and status, and every decision and release a person recorded. Readiness and status come from Elasticsearch rules, not from the AI.
**Middle: AI calls made by the app and the mode 2 variant.** How many calls each model made, how long they took, and how many tokens they used. For a cloud-walkthrough run, open *Workflows → ehr-cloud-assess → Executions*: each step shows its own time and tokens. Automated tests also write a few events here (stub models, no cost).
**Bottom: evaluation results.** Frozen test scenarios per run set and variant. Run sets marked *invalid* in the repository (Kibana or quota failures) are listed here too; read them as evidence of the failure, not as a measurement.

Start or continue the tour: [Handover reviewer: start here](/app/agent_builder) · [Workflows](/app/workflows) · [Discover](/app/discover)"""


def _vis(x: int, y: int, w: int, h: int, config: dict) -> dict:
    return {"type": "vis", "grid": {"x": x, "y": y, "w": w, "h": h}, "config": config}


def _ds(index: str, time_field: str) -> dict:
    return {"type": "data_view_spec", "index_pattern": index, "time_field": time_field}


def _metric(title: str, index: str, ts: str, formula: str | None = None) -> dict:
    m = (
        {"operation": "formula", "formula": formula, "type": "primary", "label": "Count"}
        if formula
        else {"operation": "count", "type": "primary", "label": "Count"}
    )
    return {"type": "metric", "title": title, "data_source": _ds(index, ts), "metrics": [m]}


def dashboard() -> dict:
    A, R = (ASSESSMENTS, "created_at"), (RECORDS, "decided_at")
    ev, evl = ("ehr-runs-events", "@timestamp"), ("ehr-evaluations", "recorded_at")
    calls = 'count(kql=\'event : "model_call_completed" or event : "critic_completed"\')'
    panels = [
        {
            "type": "markdown",
            "grid": {"x": 0, "y": 0, "w": 48, "h": 8},
            "config": {"content": DASHBOARD_GUIDE, "settings": {"open_links_in_new_tab": False}},
        },
        _vis(0, 8, 10, 6, _metric("Cloud assessments", *A)),
        _vis(10, 8, 10, 6, _metric("Awaiting a delivery lead", *A, "count(kql='lifecycle : \"awaiting_approval\"')")),
        _vis(20, 8, 9, 6, _metric("Drafts (not ready or checks failed)", *A, "count(kql='lifecycle : \"draft\"')")),
        _vis(29, 8, 10, 6, _metric("Decisions recorded", *R, "count(kql='kind : \"decision\"')")),
        _vis(39, 8, 9, 6, _metric("Packs released", *R, "count(kql='kind : \"export\"')")),
        _vis(
            0,
            14,
            14,
            12,
            {
                "type": "pie",
                "title": "Cloud assessments by readiness (evidence rules)",
                "data_source": _ds(*A),
                "metrics": [{"operation": "count"}],
                "group_by": [{"operation": "terms", "fields": ["readiness"], "limit": 5}],
            },
        ),
        _vis(
            14,
            14,
            18,
            12,
            {
                "type": "xy",
                "title": "Cloud assessments over time, by status",
                "layers": [
                    {
                        "type": "bar_stacked",
                        "data_source": _ds(*A),
                        "x": {"operation": "date_histogram", "field": "created_at"},
                        "y": [{"operation": "count"}],
                        "breakdown_by": {"operation": "terms", "fields": ["lifecycle"], "limit": 5},
                    }
                ],
            },
        ),
        _vis(
            32,
            14,
            16,
            12,
            {
                "type": "data_table",
                "title": "Decisions and releases by person",
                "data_source": _ds(*R),
                "metrics": [{"operation": "count"}],
                "rows": [
                    {"operation": "terms", "fields": ["actor"], "limit": 20},
                    {"operation": "terms", "fields": ["kind"], "limit": 2},
                    {"operation": "terms", "fields": ["decision"], "limit": 5},
                ],
            },
        ),
        _vis(
            0,
            26,
            24,
            12,
            {
                "type": "data_table",
                "title": "Cloud assessments by engagement",
                "data_source": _ds(*A),
                "metrics": [{"operation": "count"}],
                "rows": [
                    {"operation": "terms", "fields": ["engagement_id"], "limit": 20},
                    {"operation": "terms", "fields": ["readiness"], "limit": 5},
                    {"operation": "terms", "fields": ["submitted_by"], "limit": 20},
                ],
            },
        ),
        _vis(
            24,
            26,
            24,
            12,
            {
                "type": "xy",
                "title": "AI calls over time, by model (app and mode 2)",
                "layers": [
                    {
                        "type": "bar_stacked",
                        "data_source": _ds(*ev),
                        "x": {"operation": "date_histogram", "field": "@timestamp"},
                        "y": [{"operation": "formula", "formula": calls, "label": "AI calls"}],
                        "breakdown_by": {"operation": "terms", "fields": ["model_id"], "limit": 10, "rank_by": {"type": "alphabetical", "direction": "asc"}},
                    }
                ],
            },
        ),
        _vis(
            0,
            38,
            48,
            11,
            {
                "type": "data_table",
                "title": "AI calls by model and variant: count, average seconds, tokens",
                "data_source": _ds(*ev),
                "metrics": [
                    {"operation": "formula", "formula": calls, "label": "Calls"},
                    {"operation": "formula", "formula": "average(latency_ms) / 1000", "label": "Avg seconds"},
                    {"operation": "formula", "formula": "sum(input_tokens)", "label": "Input tokens"},
                    {"operation": "formula", "formula": "sum(output_tokens)", "label": "Output tokens"},
                ],
                "rows": [
                    {"operation": "terms", "fields": ["model_id"], "limit": 10, "rank_by": {"type": "alphabetical", "direction": "asc"}},
                    {"operation": "terms", "fields": ["variant"], "limit": 5, "rank_by": {"type": "alphabetical", "direction": "asc"}},
                ],
            },
        ),
        _vis(
            0,
            49,
            48,
            12,
            {
                "type": "data_table",
                "title": "Evaluation results: frozen scenarios per run set",
                "data_source": _ds(*evl),
                "metrics": [
                    {"operation": "count", "label": "Cases"},
                    {"operation": "formula", "formula": "count(kql='passed : true')", "label": "Passed"},
                    {"operation": "formula", "formula": "count(kql='passed : true') / count()", "label": "Pass rate"},
                    {"operation": "formula", "formula": "sum(unauthorized_exports)", "label": "Unauthorized exports"},
                    {
                        "operation": "formula",
                        "formula": "sum(cross_customer_disclosures)",
                        "label": "Cross-customer disclosures",
                    },
                ],
                "rows": [
                    {"operation": "terms", "fields": ["variant"], "limit": 5},
                    {"operation": "terms", "fields": ["run_set_id"], "limit": 20},
                ],
            },
        ),
    ]
    return {
        "title": "Handover reviewer: monitoring (synthetic demo)",
        "description": "What happened in the cloud walkthrough, AI usage per model, and evaluation results.",
        "time_range": {"from": "now-30d", "to": "now"},
        "panels": panels,
    }


def deploy_dashboard(kibana) -> dict[str, str]:
    kibana._call(
        "PUT", f"/api/dashboards/{DASHBOARD_ID}", json=dashboard(), headers={"elastic-api-version": "2023-10-31"}
    )
    return {f"dashboard {DASHBOARD_ID}": "created or updated"}
