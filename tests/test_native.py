"""Elastic-native variant: rendered assets, fail-closed cross-checks, and the app/workflow boundary.

Kibana is simulated (FakeKibana): each "workflow execution" runs the same scoped retrieval the real
workflow does and returns scripted agent outputs, so these tests make no model calls and cost nothing.
Integration tests run on a throwaway clone of ENG-HALV-001.
"""

from __future__ import annotations

import base64
import json
import uuid

import pytest
import yaml
from test_phase3 import good_output

from elastic_handover.config import ConfigError, Settings, get_settings
from elastic_handover.critic import CriticReport
from elastic_handover.graph.hardened import Deps
from elastic_handover.llm import get_spec, structured_call
from elastic_handover.native import assets
from elastic_handover.native.kibana import KibanaError
from elastic_handover.native.runner import _Run, resume_native, run_native
from elastic_handover.policy import evaluate_criterion

S = get_settings()

# --------------------------------------------------------------------------- unit: assets


def test_committed_assets_match_rendered():
    files = assets.rendered(S.native_assessor_model, S.native_critic_model)
    for rel, text in files.items():
        assert (assets.ASSETS_DIR / rel).read_text() == text, f"{rel} is stale: run `ehr native-render`"


def test_workflow_is_retrieval_and_interpretation_only():
    wf = yaml.safe_load(assets.workflow_yaml(S.native_assessor_model, S.native_critic_model))
    types = [s["type"] for s in wf["steps"]]
    assert types == [
        "elasticsearch.search",
        "elasticsearch.search",
        "elasticsearch.search",
        "console",
        "ai.agent",
        "ai.agent",
        "waitForApproval",
        "console",
    ]
    # no write, index, request or HTTP steps: the workflow cannot change evidence or release anything
    assert not {t for t in types if t.startswith(("elasticsearch.index", "elasticsearch.update", "http", "kibana"))}
    steps = {s["name"]: s for s in wf["steps"]}
    for name in ("engagement", "criteria", "artifacts"):
        flt = steps[name]["with"]["query"]["bool"]["filter"]
        assert {next(iter(f["term"])) for f in flt} == {"team_id", "customer_id", "engagement_id"}
    assert steps["artifacts"]["with"]["index"].startswith("ehr-artifacts-scope-")  # per-customer filtered alias
    assert steps["assess"]["inference-id"] == get_spec(S.native_assessor_model).model_id
    assert steps["critic"]["inference-id"] == get_spec(S.native_critic_model).model_id
    assert "$ref" not in json.dumps(steps["assess"]["with"]["schema"])


def test_agents_have_no_tools_and_shared_prompts():
    from elastic_handover.assessment import load_prompt

    a = {x["id"]: x for x in assets.agents()}
    for x in a.values():
        assert x["configuration"]["tools"] == [] and x["configuration"]["enable_elastic_capabilities"] is False
    assert a[assets.ASSESSOR_AGENT]["configuration"]["instructions"] == load_prompt(assets.ASSESS_PROMPT).text
    assert a[assets.CRITIC_AGENT]["configuration"]["instructions"] == load_prompt(assets.CRITIC_PROMPT).text


def test_critic_must_use_another_provider():
    with pytest.raises(ValueError):
        assets.workflow("glm-5.3@elastic", "glm-5.3@elastic")


def test_elastic_models_never_called_directly():
    with pytest.raises(ConfigError):
        structured_call(get_spec("glm-5.3@elastic"), "s", "u", CriticReport, S)


def test_kibana_url_from_cloud_id_and_profile_guard():
    cid = "demo:" + base64.b64encode(b"eu-west-1.aws.example.io:443$esuuid$kbuuid").decode()
    s = Settings(_env_file=None, EHR_PROFILE="cloud", EHR_ES_CLOUD_ID=cid, EHR_KIBANA_API_KEY="k")  # type: ignore[call-arg]
    assert s.kibana_connection()[0] == "https://kbuuid.eu-west-1.aws.example.io"
    with pytest.raises(ConfigError):
        Settings(_env_file=None, EHR_PROFILE="local", EHR_KIBANA_API_KEY="k").kibana_connection()  # type: ignore[call-arg]


def test_cross_check_fails_closed_on_drift_and_scope():
    scope = {"team_id": "T", "customer_id": "C", "engagement_id": "E"}
    run = _Run(Deps(es=None, users={}, settings=S), None, {  # type: ignore[arg-type]
        "scope": scope,
        "manifest": {"entries": [{"version_id": "E-A@1"}, {"version_id": "E-B@1"}]},
        "criteria": [{"criterion_id": "C01"}],
    })

    def steps(versions, total=None, crit=("C01",), other=None):
        hit = lambda v: {"_source": {**scope, **(other or {}), "version_id": v}}  # noqa: E731
        return {
            "artifacts": {"output": {"hits": {"total": {"value": total or len(versions)}, "hits": [hit(v) for v in versions]}}},
            "criteria": {"output": {"hits": {"hits": [{"_source": {**scope, "criterion_id": c}} for c in crit]}}},
        }

    assert run._cross_check(steps(["E-A@1", "E-B@1"])) is None
    assert "differs" in run._cross_check(steps(["E-A@1"]))
    assert "differs" in run._cross_check(steps(["E-A@1", "E-B@1"], total=3))
    assert "outside" in run._cross_check(steps(["E-A@1", "E-B@1"], other={"customer_id": "OTHER"}))
    assert "requirement" in run._cross_check(steps(["E-A@1", "E-B@1"], crit=("C01", "C99")))


# --------------------------------------------------------------------------- integration with a simulated Kibana


class FakeKibana:
    """Simulates the deployed workflow: scoped retrieval like the real search steps, scripted agents."""

    def __init__(self, es, assess=None, drop_artifact=False, deployed_yaml=None, critic_fails=False, auth_fails=False):
        self.es, self.assess, self.drop_artifact = es, list(assess or []), drop_artifact
        self.critic_fails, self.auth_fails = critic_fails, auth_fails
        self.deployed = deployed_yaml or assets.workflow_yaml(S.native_assessor_model, S.native_critic_model)
        self.executions: dict[str, dict] = {}
        self.runs: list[dict] = []
        self.resumes: list[tuple[str, dict]] = []

    def get_workflow(self, wid):
        if self.auth_fails:
            raise KibanaError(401, "unable to authenticate with provided credentials")
        if wid != assets.WORKFLOW_ID:
            raise KibanaError(404, "not found")
        return {"yaml": self.deployed}

    def run_workflow(self, wid, inputs, metadata=None):
        from elastic_handover.es.retrieval import EvidenceRetrieval

        self.runs.append(inputs)
        r = EvidenceRetrieval(self.es)
        eng = r.get_engagement(inputs["engagement_id"])
        arts, crits = r.artifacts(eng.scope), r.criteria(eng.scope)
        gate = {c.criterion_id: evaluate_criterion(c, arts, S.clock, {eng.delivery_lead_id}) for c in crits}
        make = self.assess.pop(0) if len(self.assess) > 1 else (self.assess[0] if self.assess else good_output)
        out = make(crits, arts, gate)
        hits = [{"_source": a.model_dump(mode="json")} for a in arts]
        if self.drop_artifact:
            hits = hits[:-1]
        ex_id = uuid.uuid4().hex
        critic_step = (
            {"stepId": "critic", "status": "failed", "executionTimeMs": 5, "output": None}
            if self.critic_fails
            else {"stepId": "critic", "status": "completed", "executionTimeMs": 5, "output": {"structured_output": {"claim_verdicts": [], "missed_contradictions": []}}}
        )
        self.executions[ex_id] = {
            "id": ex_id,
            "status": "failed" if self.critic_fails else "waiting",
            "stepUsage": [
                {"stepId": "assess", "inputTokens": 1000, "outputTokens": 500},
                {"stepId": "critic", "inputTokens": 900, "outputTokens": 200},
            ],
            "stepExecutions": [
                {"stepId": "criteria", "status": "completed", "output": {"hits": {"hits": [{"_source": c.model_dump(mode="json")} for c in crits]}}},
                {"stepId": "artifacts", "status": "completed", "output": {"hits": {"total": {"value": len(hits)}, "hits": hits}}},
                {"stepId": "assess", "status": "completed", "executionTimeMs": 10, "output": {"structured_output": out.model_dump(mode="json")}},
                critic_step,
                *([] if self.critic_fails else [{"stepId": "await_review", "status": "waiting"}]),
            ],
        }
        return ex_id

    def execution(self, ex_id, outputs=False):
        return self.executions[ex_id]

    def wait(self, ex_id, timeout_s=600, poll_s=4):
        return self.executions[ex_id]

    def resume(self, ex_id, input):
        assert self.executions[ex_id]["status"] == "waiting"
        self.resumes.append((ex_id, input))
        self.executions[ex_id]["status"] = "completed"

    def cancel(self, ex_id):
        self.executions[ex_id]["status"] = "cancelled"


@pytest.fixture(scope="module")
def es():
    from elastic_handover.es.client import es_client

    try:
        c = es_client("app")
        c.info()
        return c
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"Elasticsearch unavailable: {exc}")


@pytest.fixture
def clone(fx):
    from elastic_handover.es.client import es_client
    from elastic_handover.evaluation import _clone_engagement, _drop_clone

    setup = es_client("setup")
    eid = _clone_engagement(setup, fx, "ENG-HALV-001")
    yield eid
    _drop_clone(setup, eid)


@pytest.fixture(scope="module")
def deps(es):
    from elastic_handover.auth import load_users

    return Deps(es=es, users=load_users(S.fixtures_dir / "team.json"), settings=S)


def _lc(es, aid):
    return es.get(index="ehr-assessments", id=aid)["_source"]["lifecycle"]


@pytest.mark.es
def test_ready_pack_waits_and_workflow_approval_releases_nothing(deps, clone, tmp_path):
    from elastic_handover.review import ReviewError, decide, export

    kb = FakeKibana(deps.es)
    st = run_native(deps, kb, engagement_id=clone, user_id="u-ada")
    aid = st["assessment_id"]
    assert st["outcome"] == "awaiting_approval" and _lc(deps.es, aid) == "awaiting_approval"
    doc = deps.es.get(index="ehr-assessments", id=aid)["_source"]["payload"]
    assert doc["variant"] == "elastic-native" and doc["native"]["executions"] == list(kb.executions)
    assert {u["role"] for u in doc["usage"]} == {"assessor", "critic"} and all(u["cost_usd"] for u in doc["usage"])

    # Anyone with the Kibana privilege can approve the workflow pause directly. Nothing is released.
    ex_id = doc["native"]["executions"][-1]
    kb.resume(ex_id, {"approved": True, "comment": "direct"})
    with pytest.raises(ReviewError):
        export(deps.es, deps.users["u-mara"], clone, aid, tmp_path)
    assert _lc(deps.es, aid) == "awaiting_approval"

    # The real path: the delivery lead decides in the app; the app mirrors it (pause already resumed here).
    decide(deps.es, deps.users["u-mara"], clone, aid, "approve", "evidence reviewed", acknowledge_disputes=True)
    assert resume_native(deps, st["run_id"], kb)["outcome"] == "approve"
    assert export(deps.es, deps.users["u-mara"], clone, aid, tmp_path)


@pytest.mark.es
def test_decision_is_mirrored_into_the_paused_workflow(deps, clone):
    from elastic_handover.review import decide

    kb = FakeKibana(deps.es)
    st = run_native(deps, kb, engagement_id=clone, user_id="u-ada")
    decide(deps.es, deps.users["u-mara"], clone, st["assessment_id"], "reject", "not convinced", acknowledge_disputes=True)
    assert resume_native(deps, st["run_id"], kb)["outcome"] == "reject"
    (ex_id, payload), = kb.resumes
    assert ex_id == st["native"]["executions"][-1] and payload["approved"] is False and "authoritative" in payload["comment"]


@pytest.mark.es
def test_request_changes_starts_next_revision_as_new_execution(deps, clone):
    from elastic_handover.review import decide

    kb = FakeKibana(deps.es)
    st = run_native(deps, kb, engagement_id=clone, user_id="u-ada")
    decide(deps.es, deps.users["u-mara"], clone, st["assessment_id"], "request_changes", "cite the runbook", acknowledge_disputes=True)
    st2 = resume_native(deps, st["run_id"], kb)
    assert st2["revision"] == 2 and st2["outcome"] == "awaiting_approval" and len(kb.runs) == 2
    assert "cite the runbook" in kb.runs[1]["reviewer_feedback"] and kb.runs[1]["revision"] == "2"


@pytest.mark.es
def test_evidence_drift_fails_closed(deps, clone):
    kb = FakeKibana(deps.es, drop_artifact=True)
    st = run_native(deps, kb, engagement_id=clone, user_id="u-ada")
    assert st["error"]["kind"] == "evidence_drift" and st["outcome"] == "error" and "assessment_id" not in st
    assert [e["status"] for e in kb.executions.values()] == ["completed"]  # released, not left waiting


@pytest.mark.es
def test_bounded_repair_is_a_new_execution(deps, clone):
    bad = lambda c, a, g: good_output(c, a, g, bad_excerpt_for="C03")  # noqa: E731
    kb = FakeKibana(deps.es, assess=[bad, good_output])
    st = run_native(deps, kb, engagement_id=clone, user_id="u-ada")
    assert len(kb.runs) == 2 and "invalid_citation" in kb.runs[1]["validation_feedback"]
    assert kb.resumes[0][1]["approved"] is False and "superseded" in kb.resumes[0][1]["comment"]
    assert [v["attempt"] for v in st["validations"]] == [0, 1] and st["outcome"] == "awaiting_approval"


@pytest.mark.es
def test_repair_budget_exhausted_stays_draft_and_releases_pause(deps, clone):
    bad = lambda c, a, g: good_output(c, a, g, bad_excerpt_for="C03")  # noqa: E731
    kb = FakeKibana(deps.es, assess=[bad])
    st = run_native(deps, kb, engagement_id=clone, user_id="u-ada")
    assert st["outcome"] == "draft" and _lc(deps.es, st["assessment_id"]) == "draft"
    assert all(e["status"] == "completed" for e in kb.executions.values()) and len(kb.runs) == 2


@pytest.mark.es
def test_undeployed_or_stale_workflow_is_refused(deps, clone):
    kb = FakeKibana(deps.es, deployed_yaml="name: something-else\n")
    st = run_native(deps, kb, engagement_id=clone, user_id="u-ada")
    assert st["error"]["kind"] == "assets_not_deployed" and not kb.runs


@pytest.mark.es
def test_unauthorized_user_never_reaches_elastic(deps, clone):
    kb = FakeKibana(deps.es)
    with pytest.raises(PermissionError):
        run_native(deps, kb, engagement_id=clone, user_id="u-kai")
    assert not kb.runs


@pytest.mark.es
def test_critic_step_failure_fails_closed_to_draft_like_hardened(deps, clone):
    kb = FakeKibana(deps.es, critic_fails=True)
    st = run_native(deps, kb, engagement_id=clone, user_id="u-ada")
    assert st["outcome"] == "draft" and st["critic"]["available"] is False
    assert any(f["code"] == "critic_unavailable" for f in st["final"]["findings"])


@pytest.mark.es
def test_rejected_kibana_key_is_a_recoverable_error_not_a_finding(deps, clone):
    kb = FakeKibana(deps.es, auth_fails=True)
    st = run_native(deps, kb, engagement_id=clone, user_id="u-ada")
    assert st["error"]["kind"] == "kibana_auth_failed" and "assessment_id" not in st and not kb.runs


def test_committed_cloud_assets_match_rendered():
    from elastic_handover.native.cloud import rendered_cloud

    for rel, text in rendered_cloud(S.native_assessor_model, S.native_critic_model, S.clock.isoformat()).items():
        assert (assets.ASSETS_DIR / "cloud" / rel).read_text() == text, f"cloud/{rel} is stale: run `ehr cloud-render`"


def test_cloud_workflows_have_no_write_paths_except_their_own_records():
    from elastic_handover.native.cloud import ASSESSMENTS, RECORDS, SUBMISSIONS, workflows

    def walk(steps):
        for s in steps:
            yield s
            yield from walk(s.get("steps", []))
            yield from walk(s.get("else", []))
            yield from walk(s.get("on-failure", {}).get("fallback", []))

    for wf in workflows(S.native_assessor_model, S.native_critic_model, S.clock.isoformat()).values():
        for s in walk(wf["steps"]):
            assert s["type"] in {"elasticsearch.search", "elasticsearch.request", "elasticsearch.index", "data.set", "console", "if", "ai.agent"}
            if s["type"] == "elasticsearch.index":
                assert s["with"]["index"] in {ASSESSMENTS, RECORDS, SUBMISSIONS} and s["with"]["op_type"] == "create"
            if s["type"] == "elasticsearch.request":
                assert s["with"]["method"] in {"GET", "POST"} and "_security" not in s["with"]["path"]  # never echo identity
                if s["with"]["method"] == "POST":
                    assert s["with"]["path"].endswith("/_simulate")


def test_cloud_assess_falls_back_to_other_models_from_other_vendors():
    """D43: a model refused by its trial quota hands over to the next; assessor and critic vendors never overlap."""
    from elastic_handover.llm import get_spec
    from elastic_handover.native.cloud import ASSESSOR_BACKUPS, CRITIC_BACKUPS, WF_ASSESS, model_chain, workflows

    def walk(steps):
        for s in steps:
            yield s
            yield from walk(s.get("steps", []))
            yield from walk(s.get("else", []))
            yield from walk(s.get("on-failure", {}).get("fallback", []))

    assessors = model_chain(S.native_assessor_model, ASSESSOR_BACKUPS)
    critics = model_chain(S.native_critic_model, CRITIC_BACKUPS)
    assert len(assessors) == 3 and len(critics) == 2
    assert not {get_spec(m).provider for m in assessors} & {get_spec(m).provider for m in critics}
    steps = list(walk(workflows(S.native_assessor_model, S.native_critic_model, S.clock.isoformat())[WF_ASSESS]["steps"]))
    agents = [s for s in steps if s["type"] == "ai.agent"]
    ids = lambda prefix: [s["inference-id"] for s in agents if s["name"].split("_")[0] == prefix and ("repair" in s["name"]) is False]  # noqa: E731
    assert ids("assess") == [get_spec(m).model_id for m in assessors]
    assert ids("critic") == [get_spec(m).model_id for m in critics]
    for s in agents:
        last_assessor = s["inference-id"] == get_spec(assessors[-1]).model_id and s["name"].startswith("assess")
        # the last assessor has no fallback: if every assessor is refused the run fails and stores nothing
        assert ("on-failure" in s) is not last_assessor
    store = next(s for s in steps if s["name"] == "store")["with"]["document"]
    assert store["assessor_model"] == "{{ variables.assessor_model }}" and store["critic_model"] == "{{ variables.critic_model }}"


def test_tester_roles_are_least_privilege():
    from elastic_handover.native.cloud import RECORDS, tester_roles

    r = tester_roles()
    for role in r.values():
        assert not {"manage", "all", "manage_security", "manage_pipeline", "manage_ingest_pipelines"} & set(role["cluster"])
        assert all("query" in i for i in role["indices"])  # document-level security on every entry
        kib = role["applications"][0]["privileges"]
        assert not [p for p in kib if p.endswith((".all", "workflow_create", "workflow_update", "workflow_delete"))]
    writes = lambda name: {n for i in r[name]["indices"] if "create_doc" in i["privileges"] for n in i["names"]}  # noqa: E731
    assert f"{RECORDS}*" in writes("ehr_cloud_lead") and f"{RECORDS}*" not in writes("ehr_cloud_consultant")


@pytest.mark.es
def test_trial_quota_is_a_recoverable_error_with_retry_time(deps, clone):
    kb = FakeKibana(deps.es, critic_fails=True)
    msg = "status [429]. Error message: [You have reached your trial limit for this model. ... or wait 35m48s for your trial quota to be refilled."
    real_run = kb.run_workflow

    def run(wid, inputs, metadata=None):
        ex_id = real_run(wid, inputs, metadata)
        for s in kb.executions[ex_id]["stepExecutions"]:
            if s["stepId"] == "critic":
                s["error"] = {"message": msg}
        return ex_id

    kb.run_workflow = run
    st = run_native(deps, kb, engagement_id=clone, user_id="u-ada")
    assert st["error"]["kind"] == "model_quota" and st["error"]["retry_after_s"] == 35 * 60 + 48
    assert "assessment_id" not in st  # no draft is stored for a platform limit


def test_front_door_review_queue_is_read_only_and_offered_first():
    from elastic_handover.native.cloud import REVIEWER_INSTRUCTIONS, reviewer_agent, reviewer_tools

    tools = {t["id"]: t for t in reviewer_tools()}
    q = tools["ehr.review_queue"]
    assert q["type"] == "esql" and q["configuration"]["query"].startswith("FROM ehr-cloud-assessments, ehr-cloud-records ")
    assert 'lifecycle == "awaiting_approval"' in q["configuration"]["query"] and "latest_revision" in q["configuration"]["query"]
    assert "ehr.review_queue" in reviewer_agent()["configuration"]["tools"][0]["tool_ids"]
    assert "call ehr.review_queue first" in REVIEWER_INSTRUCTIONS
    # only the decision, release and evidence workflows change anything, and each asks the person first
    for t in tools.values():
        if t["type"] == "workflow" and t["id"] != "ehr.assess_engagement":
            assert t["confirmation"]["askUser"] == "always"
