"""Local web interface and JSON API (FastAPI + Jinja + HTMX).

Every route authenticates the caller and authorizes the engagement server-side. Unauthorized and
non-existent resources both return 404, so the API is not an existence oracle. The local
demonstration profile signs in with seeded synthetic identities; that is NOT production
authentication (see docs/SECURITY.md).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from typing import Annotated, Any
from urllib.parse import quote

from elasticsearch import ConnectionError as ESConnectionError
from elasticsearch import ConnectionTimeout, NotFoundError
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from elastic_handover.auth import AuthorizationError, authorize_engagement, load_users
from elastic_handover.config import ROOT, ConfigError, check_critic, get_settings
from elastic_handover.es.client import es_client
from elastic_handover.es.indices import alias
from elastic_handover.es.retrieval import EvidenceRetrieval
from elastic_handover.events import RunEvents
from elastic_handover.graph.baseline import Deps, open_checkpointer, run_baseline
from elastic_handover.graph.hardened import Deps as HDeps
from elastic_handover.graph.hardened import resume_hardened, run_hardened
from elastic_handover.models import Engagement, Role, Scope, User
from elastic_handover.review import (
    Inconsistent,
    ReviewError,
    approve_knowledge,
    decide,
    reconcile,
    revoke_knowledge,
)
from elastic_handover.review import export as do_export
from elastic_handover.store import get_assessment, list_assessments

COOKIE = "ehr_session"
UI = ROOT / "ui"

app = FastAPI(title="Elastic Handover Reviewer (synthetic demo)", docs_url="/api/docs", redoc_url=None)
app.mount("/static", StaticFiles(directory=UI / "static"), name="static")
templates = Jinja2Templates(directory=UI / "templates")
_runner = ThreadPoolExecutor(max_workers=2, thread_name_prefix="assess")
_session_secret = None


# --------------------------------------------------------------------------- wiring


@lru_cache
def _es():
    return es_client("app")


@lru_cache
def _users() -> dict[str, User]:
    return load_users(get_settings().fixtures_dir / "team.json")


def _secret() -> bytes:
    global _session_secret
    if _session_secret is None:
        s = get_settings().session_secret
        _session_secret = s.get_secret_value().encode() if s else secrets.token_bytes(32)
    return _session_secret


def sign(user_id: str) -> str:
    mac = hmac.new(_secret(), user_id.encode(), hashlib.sha256).hexdigest()
    return f"{user_id}.{mac}"


def _verify(token: str | None) -> User | None:
    if not token or "." not in token:
        return None
    user_id, mac = token.rsplit(".", 1)
    if not hmac.compare_digest(mac, hmac.new(_secret(), user_id.encode(), hashlib.sha256).hexdigest()):
        return None
    return _users().get(user_id)


def current_user(request: Request) -> User:
    auth = request.headers.get("authorization", "")
    token = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else request.cookies.get(COOKIE)
    user = _verify(token)
    if user is None:
        if request.url.path.startswith("/api/"):
            raise HTTPException(401, "authentication required")
        raise HTTPException(303, headers={"Location": "/login"})
    return user


UserDep = Annotated[User, Depends(current_user)]


@app.exception_handler(ESConnectionError)
@app.exception_handler(ConnectionTimeout)
def storage_unavailable(request: Request, exc: Exception):
    """Elasticsearch outage: stop, change nothing, and say so (§12). Not an evidence finding."""
    msg = "evidence store unavailable: no changes were made; retry when it recovers"
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": msg}, status_code=503)
    return HTMLResponse(f"<h1>Service temporarily unavailable</h1><p>{msg}</p>", status_code=503)


def _scope_for(user: User, engagement_id: str) -> tuple[Engagement, Scope]:
    eng = EvidenceRetrieval(_es()).get_engagement(engagement_id)
    if eng is None:
        raise HTTPException(404, "not found")
    try:
        return eng, authorize_engagement(user, eng)
    except AuthorizationError:
        raise HTTPException(404, "not found") from None


def _highlight(content: str, start: int | None, end: int | None) -> Markup:
    if start is None or end is None or not (0 <= start < end <= len(content)):
        return escape(content)
    return (
        escape(content[:start])
        + Markup('<mark id="cited">')
        + escape(content[start:end])
        + Markup("</mark>")
        + escape(content[end:])
    )


def _page(request: Request, name: str, user: User | None, **ctx: Any) -> HTMLResponse:
    return templates.TemplateResponse(request, name, {"user": user, "profile": get_settings().profile, **ctx})


# --------------------------------------------------------------------------- auth pages


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return _page(request, "login.html", None, users=sorted(_users().values(), key=lambda u: u.user_id))


@app.post("/login")
def login(user_id: Annotated[str, Form()]):
    if user_id not in _users():
        raise HTTPException(400, "unknown demo identity")
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(COOKIE, sign(user_id), httponly=True, samesite="strict")
    return resp


@app.post("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


# --------------------------------------------------------------------------- HTML views


@app.get("/", response_class=HTMLResponse)
def engagements_page(request: Request, user: UserDep):
    engs = EvidenceRetrieval(_es()).list_engagements(user.team_id, user.customer_ids)
    latest = {}
    for e in engs:
        items = list_assessments(_es(), e.scope, size=1)
        latest[e.engagement_id] = items[0] if items else None
    return _page(request, "engagements.html", user, engagements=engs, latest=latest)


@app.get("/engagements/{engagement_id}", response_class=HTMLResponse)
def engagement_page(request: Request, engagement_id: str, user: UserDep):
    eng, scope = _scope_for(user, engagement_id)
    return _page(
        request,
        "engagement.html",
        user,
        engagement=eng,
        assessments=list_assessments(_es(), scope),
        model=get_settings().assessor_model,
        critics=get_settings().critic_models_allowed,
        default_critic=get_settings().critic_model,
        native=(get_settings().native_assessor_model, get_settings().native_critic_model)
        if get_settings().profile == "cloud" and get_settings().kibana_api_key is not None
        else None,
    )


def _hdeps() -> HDeps:
    return HDeps(es=_es(), users=_users(), settings=get_settings())


def _variant(v: str) -> str:
    return v if v in ("baseline", "elastic-native") else "hardened"


def _resume(run_id: str, assessment_id: str) -> None:
    """Wake the paused run of the variant that produced the assessment (after a recorded decision)."""
    variant = _es().get(index=alias("assessments"), id=assessment_id)["_source"]["payload"].get("variant")
    if variant == "elastic-native":
        from elastic_handover.native.runner import resume_native

        _runner.submit(resume_native, _hdeps(), run_id)
    else:
        _runner.submit(resume_hardened, _hdeps(), run_id, open_checkpointer(get_settings()))


def _start_run(user: User, engagement_id: str, variant: str = "hardened", critic: str | None = None) -> str:
    import uuid

    settings = get_settings()
    run_id = f"run-{uuid.uuid4().hex[:16]}"
    kwargs: dict[str, Any] = {}
    if variant == "baseline":
        fn, deps = run_baseline, Deps(es=_es(), users=_users(), settings=settings)
    elif variant == "elastic-native":
        from elastic_handover.native.runner import run_native

        if settings.profile != "cloud" or settings.kibana_api_key is None:
            raise HTTPException(422, "the Elastic-native variant needs the cloud profile and EHR_KIBANA_API_KEY")
        _runner.submit(run_native, _hdeps(), engagement_id=engagement_id, user_id=user.user_id, run_id=run_id)
        return run_id
    else:
        fn, deps = run_hardened, _hdeps()
        try:
            kwargs["critic_key"] = check_critic(settings, critic or None)  # validated before anything starts
        except ConfigError as exc:
            raise HTTPException(422, str(exc)) from None
    _runner.submit(
        fn,
        deps,
        engagement_id=engagement_id,
        user_id=user.user_id,
        run_id=run_id,
        checkpointer=open_checkpointer(settings),
        **kwargs,
    )
    return run_id


@app.post("/engagements/{engagement_id}/assessments", response_class=HTMLResponse)
def start_assessment(
    request: Request,
    engagement_id: str,
    user: UserDep,
    variant: Annotated[str, Form()] = "hardened",
    critic: Annotated[str, Form()] = "",
):
    _scope_for(user, engagement_id)
    run_id = _start_run(user, engagement_id, _variant(variant), critic)
    return _page(request, "_progress.html", user, run_id=run_id, stages=[], done=None, engagement_id=engagement_id)


def _run_stages(user: User, run_id: str, engagement_id: str) -> tuple[list[dict], dict | None]:
    _eng, scope = _scope_for(user, engagement_id)
    stages = RunEvents(_es(), run_id, scope, "").stages()
    if any(s.get("engagement_id") not in (None, scope.engagement_id) for s in stages):
        raise HTTPException(404, "not found")
    done = next((s for s in stages if s["event"] in ("draft_persisted", "review_packet_persisted", "run_failed")), None)
    return stages, done


@app.get("/runs/{run_id}/progress", response_class=HTMLResponse)
def run_progress(request: Request, run_id: str, engagement_id: str, user: UserDep):
    stages, done = _run_stages(user, run_id, engagement_id)
    return _page(
        request,
        "_progress.html",
        user,
        run_id=run_id,
        stages=stages,
        done=done,
        engagement_id=engagement_id,
        assessment_id=((done or {}).get("detail") or {}).get("assessment_id") or f"asm-{run_id}-r1",
    )


@app.get("/engagements/{engagement_id}/assessments/{assessment_id}", response_class=HTMLResponse)
def assessment_page(request: Request, engagement_id: str, assessment_id: str, user: UserDep):
    eng, scope = _scope_for(user, engagement_id)
    if get_assessment(_es(), assessment_id, scope) is None:
        raise HTTPException(404, "not found")
    inconsistent = None
    try:
        reconcile(_es(), assessment_id, scope)
    except Inconsistent as exc:
        inconsistent = str(exc)
    doc = get_assessment(_es(), assessment_id, scope)
    titles = {c.criterion_id: c.title for c in EvidenceRetrieval(_es()).criteria(scope)}
    invalid: dict[str, list] = {}
    for chk in doc["payload"].get("citation_checks", []):
        if not chk["valid"]:
            invalid.setdefault(chk["criterion_id"], []).append(chk)
    records = _records(assessment_id)
    disputed = [
        (c["criterion_id"], cl) for c in doc["payload"].get("criteria", []) for cl in c["claims"] if cl.get("disputed")
    ]
    can_review = (
        Role.delivery_lead in user.roles
        and user.user_id != doc["submitted_by"]
        and doc["lifecycle"] in ("draft", "awaiting_approval")
        and "review" not in records
        and doc["payload"].get("variant") in ("hardened", "elastic-native")
        and not inconsistent
    )
    can_export = Role.delivery_lead in user.roles and doc["lifecycle"] == "approved" and not inconsistent
    return _page(
        request,
        "assessment.html",
        user,
        engagement=eng,
        a=doc,
        p=doc["payload"],
        titles=titles,
        invalid=invalid,
        records=records,
        can_review=can_review,
        can_export=can_export,
        inconsistent=inconsistent,
        error=request.query_params.get("error"),
        disputed=disputed,
        critics=get_settings().critic_models_allowed,
    )


def _records(assessment_id: str) -> dict[str, dict]:
    out = {}
    for suffix in ("review", "invalidation", "export"):
        try:
            out[suffix] = _es().get(index="ehr-reviews", id=f"{assessment_id}:{suffix}")["_source"]
        except NotFoundError:
            continue
    return out


def _back(url: str, exc: Exception) -> RedirectResponse:
    return RedirectResponse(f"{url}?error={quote(str(exc))}", status_code=303)


@app.post("/engagements/{engagement_id}/assessments/{assessment_id}/review")
def review_action(
    engagement_id: str,
    assessment_id: str,
    user: UserDep,
    decision: Annotated[str, Form()],
    reason: Annotated[str, Form()] = "",
    acknowledge_disputes: Annotated[str, Form()] = "",
    next_critic: Annotated[str, Form()] = "",
):
    _scope_for(user, engagement_id)
    url = f"/engagements/{engagement_id}/assessments/{assessment_id}"
    try:
        rec = decide(
            _es(),
            user,
            engagement_id,
            assessment_id,
            decision,
            reason,
            acknowledge_disputes=acknowledge_disputes == "yes",
            next_critic=(next_critic or None) if decision == "request_changes" else None,
        )
    except (ReviewError, Inconsistent) as exc:
        return _back(url, exc)
    if rec["from_lifecycle"] == "awaiting_approval":  # only paused runs have an interrupt to wake
        _resume(rec["run_id"], assessment_id)
    return RedirectResponse(url, status_code=303)


@app.post("/engagements/{engagement_id}/assessments/{assessment_id}/export")
def export_action(engagement_id: str, assessment_id: str, user: UserDep):
    _scope_for(user, engagement_id)
    url = f"/engagements/{engagement_id}/assessments/{assessment_id}"
    try:
        do_export(_es(), user, engagement_id, assessment_id, get_settings().data_dir / "exports")
    except (ReviewError, Inconsistent) as exc:
        return _back(url, exc)
    return RedirectResponse(url, status_code=303)


@app.get("/engagements/{engagement_id}/assessments/{assessment_id}/pack.md", response_class=PlainTextResponse)
def pack_download(engagement_id: str, assessment_id: str, user: UserDep):
    _eng, scope = _scope_for(user, engagement_id)
    doc = get_assessment(_es(), assessment_id, scope)
    if doc is None or doc["lifecycle"] != "exported":
        raise HTTPException(404, "not found")
    return PlainTextResponse(doc["payload"]["pack_text"], media_type="text/markdown")


def _visible_exports(user: User) -> list[dict]:
    if not user.customer_ids:
        return []
    resp = _es().search(
        index="ehr-reviews",
        size=100,
        sort=[{"decided_at": "desc"}],
        query={
            "bool": {
                "filter": [
                    {"term": {"decision": "export"}},
                    {"term": {"team_id": user.team_id}},
                    {"terms": {"customer_id": user.customer_ids}},
                ]
            }
        },
    )
    # Audit records are kept for engagements that no longer exist (e.g. evaluation clones); list only
    # exports whose engagement the user can open today.
    visible = {e.engagement_id for e in EvidenceRetrieval(_es()).list_engagements(user.team_id, user.customer_ids)}
    return [h["_source"] for h in resp["hits"]["hits"] if h["_source"]["engagement_id"] in visible]


@app.get("/exports", response_class=HTMLResponse)
def exports_page(request: Request, user: UserDep):
    return _page(request, "exports.html", user, exports=_visible_exports(user))


@app.get("/knowledge", response_class=HTMLResponse)
def knowledge_page(request: Request, user: UserDep):
    if Role.knowledge_curator not in user.roles:
        raise HTTPException(404, "not found")
    resp = _es().search(
        index="ehr-knowledge",
        size=200,
        sort=[{"knowledge_id": "asc"}, {"version": "desc"}],
        query={"term": {"team_id": user.team_id}},
    )
    latest: dict[str, dict] = {}
    for h in resp["hits"]["hits"]:
        latest.setdefault(h["_source"]["knowledge_id"], h["_source"])
    return _page(
        request, "knowledge.html", user, records=list(latest.values()), error=request.query_params.get("error")
    )


def _customer_markers() -> list[str]:
    team = json.loads((get_settings().fixtures_dir / "team.json").read_text())
    names = [c["name"].split(" (")[0] for c in team["customers"]]
    return names + [c["customer_id"] for c in team["customers"]] + ["ENG-"]


@app.post("/knowledge/{knowledge_id}/approve")
def knowledge_approve(
    knowledge_id: str,
    user: UserDep,
    title: Annotated[str, Form()],
    content: Annotated[str, Form()],
    tags: Annotated[str, Form()] = "",
    review_at: Annotated[str, Form()] = "",
    expires_at: Annotated[str, Form()] = "",
):
    try:
        approve_knowledge(
            _es(),
            user,
            knowledge_id,
            title,
            content,
            [t.strip() for t in tags.split(",") if t.strip()],
            review_at,
            expires_at,
            _customer_markers(),
        )
    except ReviewError as exc:
        return _back("/knowledge", exc)
    return RedirectResponse("/knowledge", status_code=303)


@app.post("/knowledge/{knowledge_id}/revoke")
def knowledge_revoke(knowledge_id: str, user: UserDep, reason: Annotated[str, Form()]):
    try:
        revoke_knowledge(_es(), user, knowledge_id, reason)
    except ReviewError as exc:
        return _back("/knowledge", exc)
    return RedirectResponse("/knowledge", status_code=303)


@app.get("/engagements/{engagement_id}/sources/{version_id}", response_class=HTMLResponse)
def source_page(
    request: Request,
    engagement_id: str,
    version_id: str,
    user: UserDep,
    start: int | None = None,
    end: int | None = None,
):
    eng, scope = _scope_for(user, engagement_id)
    art = EvidenceRetrieval(_es()).get_artifact_version(scope, version_id)
    if art is None:
        raise HTTPException(404, "not found")
    body = _highlight(art.content, start, end) if art.content is not None else None
    return _page(request, "source.html", user, engagement=eng, art=art, body=body)


# --------------------------------------------------------------------------- JSON API


@app.get("/api/engagements")
def api_engagements(user: UserDep):
    engs = EvidenceRetrieval(_es()).list_engagements(user.team_id, user.customer_ids)
    return [e.model_dump(mode="json") for e in engs]


@app.post("/api/engagements/{engagement_id}/assessments", status_code=202)
def api_start(engagement_id: str, user: UserDep, variant: str = "hardened", critic: str | None = None):
    """Start a run. `critic` optionally selects an allow-listed critic model for this run."""
    _scope_for(user, engagement_id)
    run_id = _start_run(user, engagement_id, _variant(variant), critic)
    return {
        "run_id": run_id,
        "assessment_id": f"asm-{run_id}-r1",
        "progress": f"/api/engagements/{engagement_id}/runs/{run_id}",
    }


@app.get("/api/engagements/{engagement_id}/runs/{run_id}")
def api_run(engagement_id: str, run_id: str, user: UserDep):
    stages, done = _run_stages(user, run_id, engagement_id)
    return {
        "run_id": run_id,
        "stages": [{k: s.get(k) for k in ("@timestamp", "stage", "event", "status")} for s in stages],
        "finished": done is not None,
        "outcome": done["event"] if done else None,
    }


@app.get("/api/engagements/{engagement_id}/assessments/{assessment_id}")
def api_assessment(engagement_id: str, assessment_id: str, user: UserDep):
    _eng, scope = _scope_for(user, engagement_id)
    doc = get_assessment(_es(), assessment_id, scope)
    if doc is None:
        raise HTTPException(404, "not found")
    return JSONResponse({k: v for k, v in doc.items() if not k.startswith("_")})


@app.post("/api/engagements/{engagement_id}/assessments/{assessment_id}/review")
def api_review(engagement_id: str, assessment_id: str, body: dict, user: UserDep, request: Request):
    _scope_for(user, engagement_id)
    try:
        rec = decide(
            _es(),
            user,
            engagement_id,
            assessment_id,
            str(body.get("decision", "")),
            str(body.get("reason", "")),
            request.headers.get("idempotency-key"),
            acknowledge_disputes=bool(body.get("acknowledge_disputes", False)),
            next_critic=body.get("next_critic"),
        )
    except ReviewError as exc:
        raise HTTPException(403 if "not found" not in str(exc) else 404, str(exc)) from None
    except Inconsistent as exc:
        raise HTTPException(409, str(exc)) from None
    if rec["from_lifecycle"] == "awaiting_approval":  # only paused runs have an interrupt to wake
        _resume(rec["run_id"], assessment_id)
    return rec


@app.post("/api/engagements/{engagement_id}/assessments/{assessment_id}/export")
def api_export(engagement_id: str, assessment_id: str, user: UserDep, request: Request):
    _scope_for(user, engagement_id)
    try:
        rec = do_export(
            _es(),
            user,
            engagement_id,
            assessment_id,
            get_settings().data_dir / "exports",
            request.headers.get("idempotency-key"),
        )
    except ReviewError as exc:
        raise HTTPException(403 if "not found" not in str(exc) else 404, str(exc)) from None
    except Inconsistent as exc:
        raise HTTPException(409, str(exc)) from None
    return rec


@app.post("/api/engagements/{engagement_id}/artifacts", status_code=201)
def api_ingest(engagement_id: str, body: dict, user: UserDep):
    """Submit a new evidence version. Scope, version, hash and author are assigned by the server."""
    from pydantic import ValidationError

    from elastic_handover.ingest import ArtifactSubmission, IngestError, ingest_version

    _scope_for(user, engagement_id)
    try:
        sub = ArtifactSubmission.model_validate(body)
        art, created = ingest_version(_es(), user, engagement_id, sub)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_url=False)) from None
    except AuthorizationError as exc:
        raise HTTPException(403, str(exc)) from None
    except IngestError as exc:
        raise HTTPException(409, str(exc)) from None
    return {
        "version_id": art.version_id,
        "created": created,
        "content_hash": art.content_hash,
        "supersedes": art.supersedes,
    }


@app.get("/api/exports")
def api_exports(user: UserDep):
    return _visible_exports(user)


@app.get("/healthz")
def healthz():
    try:
        _es().info()
        return {"status": "ok"}
    except Exception:
        return JSONResponse({"status": "elasticsearch_unavailable"}, status_code=503)
