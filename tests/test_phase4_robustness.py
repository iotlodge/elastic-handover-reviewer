"""Phase 4 verification: restart/resume across processes, replay safety, concurrency, outages and a
direct-API authorization matrix. Models are stubbed; runs use throwaway engagement clones.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
import threading
from datetime import UTC, datetime

import pytest
from elasticsearch import Elasticsearch
from test_phase3 import Stub, _ck, _deps, _lc

import elastic_handover.graph.hardened as hmod
from elastic_handover.config import ROOT

pytestmark = pytest.mark.es


@pytest.fixture(scope="module")
def es():
    from elastic_handover.es.client import es_client

    try:
        c = es_client("app")
        c.info()
        return c
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"Elasticsearch unavailable: {exc}")


@pytest.fixture(scope="module")
def setup_es(es):
    from elastic_handover.es.client import es_client

    return es_client("setup")


@pytest.fixture
def clone(setup_es, fx):
    from elastic_handover.evaluation import _clone_engagement, _drop_clone

    eid = _clone_engagement(setup_es, fx, "ENG-HALV-001")
    yield eid
    _drop_clone(setup_es, eid)


@pytest.fixture(scope="module")
def users():
    from elastic_handover.auth import load_users
    from elastic_handover.config import get_settings

    return load_users(get_settings().fixtures_dir / "team.json")


def _start(es, users, tmp_path, eid, monkeypatch, ck=None, **kw):
    monkeypatch.setattr(hmod, "structured_call", Stub(es, eid, **kw))
    ck = ck or _ck(tmp_path)
    return hmod.run_hardened(
        _deps(es, users, tmp_path),
        engagement_id=eid,
        user_id="u-ada",
        model_key="claude-haiku-5-5",
        critic_key="gpt-5.4-nano",
        checkpointer=ck,
    ), ck


# --------------------------------------------------------------------------- restart / resume


CHILD = textwrap.dedent("""
    import json, sqlite3, sys
    sys.path.insert(0, {tests!r})
    import elastic_handover.graph.hardened as hmod
    from langgraph.checkpoint.sqlite import SqliteSaver
    from elastic_handover.auth import load_users
    from elastic_handover.config import get_settings
    from elastic_handover.es.client import es_client
    from test_phase3 import Stub
    es, s = es_client("app"), get_settings()
    hmod.structured_call = Stub(es, {eid!r})
    deps = hmod.Deps(es=es, users=load_users(s.fixtures_dir / "team.json"), settings=s)
    ck = SqliteSaver(sqlite3.connect({db!r}, check_same_thread=False))
    st = hmod.run_hardened(deps, engagement_id={eid!r}, user_id="u-ada", model_key="claude-haiku-5-5",
                           critic_key="gpt-5.4-nano", checkpointer=ck)
    print(json.dumps({{"run_id": st["run_id"], "assessment_id": st["assessment_id"],
                      "interrupted": bool(st.get("__interrupt__"))}}))
""")


def test_pause_survives_process_restart(es, users, clone, tmp_path):
    """A run pauses in one process; a different process (fresh checkpointer connection) resumes it."""
    import sqlite3

    from langgraph.checkpoint.sqlite import SqliteSaver

    from elastic_handover.review import decide

    db = str(tmp_path / "ck.sqlite")
    out = subprocess.run(  # noqa: S603 - fixed test script, no external input
        [sys.executable, "-c", CHILD.format(tests=str(ROOT / "tests"), eid=clone, db=db)],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=300,
        check=True,
    )
    child = json.loads(out.stdout.strip().splitlines()[-1])
    assert child["interrupted"] and _lc(es, child["assessment_id"]) == "awaiting_approval"

    ck = SqliteSaver(sqlite3.connect(db, check_same_thread=False))  # "restarted" server
    graph = hmod.build_graph(_deps(es, users, tmp_path), checkpointer=ck)
    snap = graph.get_state(hmod.config_for(child["run_id"]))
    assert snap.next == ("human_review",)
    decide(es, users["u-mara"], clone, child["assessment_id"], "approve", "approved after restart")
    final = hmod.resume_hardened(_deps(es, users, tmp_path), child["run_id"], checkpointer=ck)
    assert final["outcome"] == "approve" and _lc(es, child["assessment_id"]) == "approved"


def test_crash_inside_persist_is_replay_safe(es, users, clone, monkeypatch, tmp_path):
    """Crash after the packet document is written but before the lifecycle moves; re-invoking the
    thread resumes the failed node without duplicating records."""
    real = hmod.check_transition
    calls = {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated crash between write and transition")
        return real(*a, **k)

    monkeypatch.setattr(hmod, "check_transition", flaky)
    monkeypatch.setattr(hmod, "structured_call", Stub(es, clone))
    ck = _ck(tmp_path)
    deps = _deps(es, users, tmp_path)
    run_id = "run-crashtest" + datetime.now(UTC).strftime("%H%M%S%f")
    graph = hmod.build_graph(deps, checkpointer=ck)
    init = {
        "run_id": run_id,
        "engagement_id": clone,
        "user_id": "u-ada",
        "model_key": "claude-haiku-5-5",
        "critic_key": "gpt-5.4-nano",
        "clock": deps.settings.clock.isoformat(),
        "revision": 1,
    }
    with pytest.raises(RuntimeError, match="simulated crash"):
        graph.invoke(init, hmod.config_for(run_id))
    aid = f"asm-{run_id}-r1"
    assert _lc(es, aid) == "draft"  # written, not yet promoted
    state = graph.invoke(None, hmod.config_for(run_id))  # resume the thread from its checkpoint
    assert state["__interrupt__"] and _lc(es, aid) == "awaiting_approval"
    n = es.count(index="ehr-assessments", query={"term": {"run_id": run_id}})["count"]
    assert n == 1


def test_spurious_and_duplicate_wakeups_are_harmless(es, users, clone, monkeypatch, tmp_path):
    from elastic_handover.review import decide

    state, ck = _start(es, users, tmp_path, clone, monkeypatch)
    aid, run_id = state["assessment_id"], state["run_id"]
    again = hmod.resume_hardened(_deps(es, users, tmp_path), run_id, checkpointer=ck)  # no decision yet
    assert again["__interrupt__"] and _lc(es, aid) == "awaiting_approval"
    decide(es, users["u-mara"], clone, aid, "approve", "ok")
    first = hmod.resume_hardened(_deps(es, users, tmp_path), run_id, checkpointer=ck)
    assert first["outcome"] == "approve"
    try:  # waking a finished thread must not create anything new
        hmod.resume_hardened(_deps(es, users, tmp_path), run_id, checkpointer=ck)
    except Exception:  # noqa: S110 - LangGraph may reject resuming a finished thread; either way nothing changes
        pass
    assert es.count(index="ehr-assessments", query={"term": {"run_id": run_id}})["count"] == 1
    assert _lc(es, aid) == "approved"


# --------------------------------------------------------------------------- concurrency


def _race(fns):
    barrier, results = threading.Barrier(len(fns)), []

    def go(fn):
        barrier.wait()
        try:
            results.append(("ok", fn()))
        except Exception as exc:
            results.append(("refused", f"{type(exc).__name__}: {exc}"))

    ts = [threading.Thread(target=go, args=(f,)) for f in fns]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return results


def test_concurrent_exports_exactly_one(es, users, clone, monkeypatch, tmp_path):
    from elastic_handover.review import decide, export

    state, _ck2 = _start(es, users, tmp_path, clone, monkeypatch)
    aid = state["assessment_id"]
    decide(es, users["u-mara"], clone, aid, "approve", "ok")
    res = _race(
        [
            lambda: export(es, users["u-mara"], clone, aid, tmp_path / "a"),
            lambda: export(es, users["u-tomas"], clone, aid, tmp_path / "b"),
        ]
    )
    assert sorted(r[0] for r in res) == ["ok", "refused"]
    assert (
        es.count(
            index="ehr-reviews",
            query={"bool": {"filter": [{"term": {"assessment_id": aid}}, {"term": {"decision": "export"}}]}},
        )["count"]
        == 1
    )


def test_concurrent_ingestion_of_same_artifact(es, users, clone):
    from elastic_handover.ingest import ArtifactSubmission, ingest_version

    def sub(text):
        return ArtifactSubmission(
            artifact_id=f"{clone}-ISS",
            evidence_type="known_issues",
            authority="authoritative",
            title="Known issues",
            content=f"# Known issues\n\n## Blockers\n{text}\n",
            effective_at=datetime(2026, 6, 29, tzinfo=UTC),
            facts=[{"key": "open_blockers", "number": 0}],
        )

    res = _race(
        [
            lambda: ingest_version(es, users["u-ada"], clone, sub("None (writer A).")),
            lambda: ingest_version(es, users["u-rui"], clone, sub("None (writer B).")),
        ]
    )
    assert sorted(r[0] for r in res) == ["ok", "refused"]
    from elastic_handover.es.client import es_client

    es_client("setup").indices.refresh(index="ehr-artifacts")
    vers = es.search(index="ehr-artifacts", query={"term": {"artifact_id": f"{clone}-ISS"}}, size=10)["hits"]["hits"]
    statuses = sorted((h["_source"]["version"], h["_source"]["status"]) for h in vers)
    assert statuses == [(1, "superseded"), (2, "current")]


def test_approval_racing_new_evidence_never_leaves_a_fresh_looking_approval(es, users, clone, monkeypatch, tmp_path):
    from elastic_handover.ingest import ArtifactSubmission, ingest_version
    from elastic_handover.review import ReviewError, decide, export

    state, _c = _start(es, users, tmp_path, clone, monkeypatch)
    aid = state["assessment_id"]
    _race(
        [
            lambda: decide(es, users["u-mara"], clone, aid, "approve", "race"),
            lambda: ingest_version(
                es,
                users["u-ada"],
                clone,
                ArtifactSubmission(
                    artifact_id=f"{clone}-NOTE-R",
                    evidence_type="note",
                    authority="informal",
                    title="racing note",
                    content="# racing note\n\n## Notes\nlate.\n",
                    effective_at=datetime(2026, 6, 29, tzinfo=UTC),
                ),
            ),
        ]
    )
    # Whatever the interleaving, the evidence changed, so the pack must not be exportable.
    with pytest.raises(ReviewError):
        export(es, users["u-mara"], clone, aid, tmp_path)
    assert _lc(es, aid) in ("invalidated", "awaiting_approval")


# --------------------------------------------------------------------------- outages


def test_elasticsearch_outage_fails_closed(users, tmp_path):
    from elastic_handover.config import get_settings
    from elastic_handover.review import decide

    dead = Elasticsearch("http://127.0.0.1:9", request_timeout=1, max_retries=0)
    deps = hmod.Deps(es=dead, users=users, settings=get_settings())
    with pytest.raises(Exception, match=r"(?i)connect"):
        hmod.run_hardened(
            deps,
            engagement_id="ENG-HALV-001",
            user_id="u-ada",
            model_key="claude-haiku-5-5",
            critic_key="gpt-5.4-nano",
            checkpointer=_ck(tmp_path),
        )
    with pytest.raises(Exception, match=r"(?i)connect"):
        decide(dead, users["u-mara"], "ENG-HALV-001", "asm-x-r1", "approve", "x")


def test_api_reports_storage_outage_as_503(monkeypatch):
    from fastapi.testclient import TestClient

    import elastic_handover.web.app as web

    dead = Elasticsearch("http://127.0.0.1:9", request_timeout=1, max_retries=0)
    monkeypatch.setattr(web, "_es", lambda: dead)
    c = TestClient(web.app, raise_server_exceptions=False)
    r = c.get("/api/engagements", headers={"Authorization": f"Bearer {web.sign('u-mara')}"})
    assert r.status_code == 503 and "no changes were made" in r.json()["detail"]
    assert c.get("/healthz").status_code == 503


def test_audit_store_failure_keeps_packet_a_draft(es, users, clone, monkeypatch, tmp_path):
    from elastic_handover.events import RunEvents

    real = RunEvents.emit

    def failing(self, stage, event, *a, **k):
        if event == "review_packet_stored":
            raise RuntimeError("simulated audit store outage")
        return real(self, stage, event, *a, **k)

    monkeypatch.setattr(RunEvents, "emit", failing)
    monkeypatch.setattr(hmod, "structured_call", Stub(es, clone))
    deps = _deps(es, users, tmp_path)
    run_id = "run-audittest" + datetime.now(UTC).strftime("%H%M%S%f")
    graph = hmod.build_graph(deps, checkpointer=_ck(tmp_path))
    with pytest.raises(RuntimeError, match="audit store"):
        graph.invoke(
            {
                "run_id": run_id,
                "engagement_id": clone,
                "user_id": "u-ada",
                "model_key": "claude-haiku-5-5",
                "critic_key": "gpt-5.4-nano",
                "clock": deps.settings.clock.isoformat(),
                "revision": 1,
            },
            hmod.config_for(run_id),
        )
    assert _lc(es, f"asm-{run_id}-r1") == "draft"


# --------------------------------------------------------------------------- authorization matrix


def test_direct_api_authorization_matrix(es, users, clone, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from elastic_handover.web.app import app, sign

    state, _c = _start(es, users, tmp_path, clone, monkeypatch)
    aid, c = state["assessment_id"], TestClient(app)
    base = f"/api/engagements/{clone}"

    def call(user, method, path, body=None):
        h = {"Authorization": f"Bearer {sign(user)}"} if user else {}
        return getattr(c, method)(path, headers=h, **({"json": body} if body is not None else {})).status_code

    note = {
        "artifact_id": f"{clone}-NOTE-M",
        "evidence_type": "note",
        "authority": "informal",
        "title": "m",
        "content": "# m\n\n## Notes\nx\n",
        "effective_at": "2026-06-29T00:00:00Z",
    }
    resolution = {**note, "artifact_id": f"{clone}-RES", "evidence_type": "resolution", "authority": "authoritative"}
    matrix = [
        # (user, method, path, body, expected)
        (None, "get", f"{base}/assessments/{aid}", None, 401),
        ("u-kai", "get", f"{base}/assessments/{aid}", None, 404),  # other team
        ("u-ines", "get", f"{base}/assessments/{aid}", None, 404),  # curator, no customers
        ("u-rui", "get", f"{base}/assessments/{aid}", None, 200),
        (None, "post", f"{base}/assessments", None, 401),
        ("u-kai", "post", f"{base}/assessments", None, 404),
        ("u-rui", "post", f"{base}/assessments/{aid}/review", {"decision": "approve", "reason": "x"}, 403),
        ("u-kai", "post", f"{base}/assessments/{aid}/review", {"decision": "approve", "reason": "x"}, 404),
        ("u-mara", "post", f"{base}/assessments/{aid}/review", {"decision": "approve", "reason": ""}, 403),
        ("u-mara", "post", f"{base}/assessments/{aid}/export", None, 403),  # not approved yet
        ("u-rui", "post", f"{base}/assessments/{aid}/export", None, 403),
        ("u-kai", "post", f"{base}/artifacts", note, 404),
        ("u-rui", "post", f"{base}/artifacts", resolution, 403),  # only the lead resolves conflicts
        ("u-rui", "post", f"{base}/artifacts", {**note, "customer_id": "C-KEST"}, 422),  # scope not submittable
        ("u-rui", "get", "/knowledge", None, 404),
    ]
    got = [(u, m, p.replace(base, "{eng}"), call(u, m, p, b), exp) for u, m, p, b, exp in matrix]
    assert [g for g in got if g[3] != g[4]] == []
    assert call("u-mara", "post", f"{base}/assessments/{aid}/review", {"decision": "approve", "reason": "ok"}) == 200
    assert call("u-rui", "post", f"{base}/artifacts", note) == 201  # consultant adds evidence
    assert _lc(es, aid) == "invalidated"  # which invalidates the approval
    assert call("u-mara", "post", f"{base}/assessments/{aid}/export", None) == 403


# --------------------------------------------------------------------------- critic policy & human choice (D30, D31)


DOUBT = [{"claim_id": "C03-1", "verdict": "unsupported", "reason": "topology not stated"}]


def test_disputed_claims_need_acknowledgement_to_approve(es, users, clone, monkeypatch, tmp_path):
    from elastic_handover.review import ReviewError, decide

    state, _c = _start(es, users, tmp_path, clone, monkeypatch, critic_verdicts=DOUBT)
    aid = state["assessment_id"]
    assert state["__interrupt__"]  # a critic opinion alone does not block (flag policy)
    c03 = next(c for c in state["final"]["criteria"] if c["criterion_id"] == "C03")
    assert c03["claims"][0]["disputed"] and "topology" in c03["claims"][0]["dispute_reason"]
    assert [v["attempt"] for v in state["validations"]] == [0]  # no repair spent on the critic's opinion
    with pytest.raises(ReviewError, match="disputed"):
        decide(es, users["u-mara"], clone, aid, "approve", "ok")
    rec = decide(es, users["u-mara"], clone, aid, "approve", "read C03-1; quote is fine", acknowledge_disputes=True)
    assert rec["acknowledged_disputes"] == 1


def test_lead_can_request_stronger_critic_for_next_revision(es, users, clone, monkeypatch, tmp_path):
    from elastic_handover.review import ReviewError, decide

    stub = Stub(es, clone)
    monkeypatch.setattr(hmod, "structured_call", stub)
    ck = _ck(tmp_path)
    state = hmod.run_hardened(_deps(es, users, tmp_path), engagement_id=clone, user_id="u-ada",
                              model_key="claude-haiku-5-5", checkpointer=ck)
    aid = state["assessment_id"]
    with pytest.raises(ReviewError, match=r"not allowed|different provider"):
        decide(es, users["u-mara"], clone, aid, "request_changes", "x", next_critic="claude-haiku-5-5")
    with pytest.raises(ReviewError, match="change request"):
        decide(es, users["u-mara"], clone, aid, "approve", "x", next_critic="gpt-5.4-mini")
    rec = decide(es, users["u-mara"], clone, aid, "request_changes", "re-check with the stronger critic",
                 next_critic="gpt-5.4-mini")
    assert rec["next_critic_model"] == "gpt-5.4-mini"
    s2 = hmod.resume_hardened(_deps(es, users, tmp_path), state["run_id"], checkpointer=ck)
    assert stub.specs[:2] == ["claude-haiku-5-5", "gpt-5.4-nano"] and stub.specs[-1] == "gpt-5.4-mini"
    doc = es.get(index="ehr-assessments", id=s2["assessment_id"])["_source"]
    assert doc["revision"] == 2 and doc["payload"]["provenance"]["critic_model"] == "gpt-5.4-mini"


def test_api_rejects_unapproved_critic_before_starting(es):
    from fastapi.testclient import TestClient

    from elastic_handover.web.app import app, sign

    c = TestClient(app)
    h = {"Authorization": f"Bearer {sign('u-ada')}"}
    r = c.post("/api/engagements/ENG-HALV-001/assessments?critic=gpt-5.4", headers=h)
    assert r.status_code == 422 and "not allowed" in r.json()["detail"]
