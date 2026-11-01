"""`ehr` command line: operational commands for the synthetic demonstration.

Secrets are never printed. Commands that need the maintainer identity use the setup API key;
everything else uses the least-privilege app key.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated

import typer

from elastic_handover.config import ROOT, ConfigError, get_settings

app = typer.Typer(no_args_is_help=True, add_completion=False)


def _fail(msg: str) -> None:
    typer.secho(msg, fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


@app.command("es-check")
def es_check() -> None:
    """Connectivity, version, licence and privileges as the app identity (local or cloud)."""
    from elastic_handover.es.client import es_client

    s = get_settings()
    try:
        es = es_client("app")
        info = es.info()
        lic = es.license.get()["license"]
        health = es.cluster.health()
        priv = es.security.has_privileges(
            index=[{"names": ["ehr-artifacts"], "privileges": ["read", "index", "delete"]}],
            cluster=["manage_index_templates"],
        )
    except ConfigError as exc:
        _fail(str(exc))
    except Exception as exc:
        _fail(f"Elasticsearch check failed ({s.profile}): {type(exc).__name__}: {exc}")
    idx = priv["index"]["ehr-artifacts"]
    typer.echo(
        json.dumps(
            {
                "profile": s.profile,
                "cluster_name": info["cluster_name"],
                "version": info["version"]["number"],
                "build_flavor": info["version"].get("build_flavor"),
                "license": {"type": lic["type"], "status": lic["status"]},
                "health": health["status"],
                "api_key_owner": priv["username"],
                "least_privilege": {
                    "artifacts_read": idx["read"],
                    "artifacts_index": idx["index"],
                    "artifacts_delete": idx["delete"],
                    "manage_index_templates": priv["cluster"]["manage_index_templates"],
                },
            },
            indent=2,
        )
    )
    if idx["delete"] or priv["cluster"]["manage_index_templates"]:
        _fail("app API key is over-privileged (delete or template management allowed)")


def _role_descriptor(name: str) -> dict:
    data = json.loads((ROOT / "schemas" / "elasticsearch" / name).read_text())
    data.pop("_comment", None)
    return data


def _write_local_env(values: dict[str, str]) -> None:
    path = ROOT / ".env.local"
    text = path.read_text() if path.exists() else ""
    for key, val in values.items():
        line = f"{key}={val}"
        if re.search(rf"^{key}=.*$", text, re.M):
            text = re.sub(rf"^{key}=.*$", line, text, flags=re.M)
        else:
            text = text.rstrip("\n") + f"\n{line}\n"
    path.write_text(text)
    path.chmod(0o600)


@app.command("bootstrap-local")
def bootstrap_local() -> None:
    """Local profile only: create app + setup API keys from the role descriptors into .env.local."""
    from elastic_handover.es.client import superuser_client

    try:
        es = superuser_client()
        keys = {}
        for env_key, role_file, name in (
            ("EHR_LOCAL_ES_API_KEY", "app-role.json", "ehr-app-local"),
            ("EHR_LOCAL_ES_SETUP_API_KEY", "setup-role.json", "ehr-setup-local"),
        ):
            resp = es.security.create_api_key(
                name=name,
                role_descriptors=_role_descriptor(role_file),
                metadata={"application": "elastic-handover-reviewer", "synthetic_demo": True},
            )
            keys[env_key] = resp["encoded"]
    except ConfigError as exc:
        _fail(str(exc))
    _write_local_env(keys)
    get_settings.cache_clear()
    typer.echo("Created app and setup API keys; wrote them to .env.local (values not printed).")


KIBANA_VIEWS = {
    "ehr-runs-events": ("ehr-runs-events", "@timestamp", "Handover reviewer - run events (audit trail)"),
    "ehr-reviews": ("ehr-reviews", "decided_at", "Handover reviewer - decisions and exports"),
    "ehr-assessments": ("ehr-assessments", "created_at", "Handover reviewer - assessments"),
    "ehr-evaluations": ("ehr-evaluations", "recorded_at", "Handover reviewer - evaluation results"),
    "ehr-artifacts": ("ehr-artifacts", "recorded_at", "Handover reviewer - evidence versions"),
}


@app.command("kibana-setup")
def kibana_setup(
    kibana_url: Annotated[str, typer.Option(envvar="EHR_KIBANA_URL")] = "http://localhost:5601",
) -> None:
    """Local profile: create Kibana data views so run traces and decisions can be browsed (idempotent)."""
    import httpx

    s = get_settings()
    if s.profile != "local" or s.elastic_password is None:
        _fail("local profile only; on Elastic Cloud create the data views listed in docs/USER_GUIDE.md")
    auth = ("elastic", s.elastic_password.get_secret_value())
    made = []
    for vid, (pattern, ts, name) in KIBANA_VIEWS.items():
        r = httpx.post(
            f"{kibana_url}/api/data_views/data_view",
            auth=auth,
            headers={"kbn-xsrf": "ehr"},
            json={"data_view": {"id": vid, "title": pattern, "timeFieldName": ts, "name": name}, "override": True},
            timeout=30,
        )
        if r.status_code >= 300:
            _fail(f"Kibana data view {vid}: HTTP {r.status_code}")
        made.append(vid)
    typer.echo(json.dumps({"data_views": made}, indent=2))


def trace_link(run_id: str, kibana_url: str = "http://localhost:5601") -> str:
    from urllib.parse import quote

    a = f"(dataSource:(dataViewId:ehr-runs-events,type:dataView),query:(language:kuery,query:'run_id:\"{run_id}\"'),sort:!(!('@timestamp',asc)))"  # noqa: E501
    return f"{kibana_url}/app/discover#/?_a={quote(a, safe='():,!')}&_g=(time:(from:now-1y,to:now))"


@app.command("setup-indices")
def setup_indices() -> None:
    """Install versioned index templates, create indices/aliases and the run-events data stream."""
    from elastic_handover.es.client import es_client
    from elastic_handover.es.indices import create_indices, install_templates, update_mappings

    es = es_client("setup")
    templates = install_templates(es)
    created = create_indices(es)
    updated = update_mappings(es)
    typer.echo(json.dumps({"templates": templates, "created": created, "mappings_updated": updated}, indent=2))


@app.command("fixtures-check")
def fixtures_check() -> None:
    """Deterministic fixture checks (links, hashes, versions, dates, coverage, planned properties)."""
    from elastic_handover.fixtures import check_fixtures

    s = get_settings()
    fx, errs = check_fixtures(s.fixtures_dir, s.clock)
    if errs:
        for e in errs:
            typer.secho(f"  - {e}", fg=typer.colors.RED, err=True)
        _fail(f"{len(errs)} fixture check failure(s)")
    assert fx is not None
    typer.echo(
        f"fixtures OK: {len(fx.engagements)} engagements, {len(fx.artifacts)} artifact versions, "
        f"{len(fx.criteria)} criteria, {len(fx.knowledge)} knowledge records, {len(fx.users)} users"
    )


@app.command()
def seed() -> None:
    """Validate then load synthetic fixtures (idempotent; immutable versions)."""
    from elastic_handover.es.client import es_client
    from elastic_handover.es.seed import seed as do_seed
    from elastic_handover.fixtures import check_fixtures

    s = get_settings()
    fx, errs = check_fixtures(s.fixtures_dir, s.clock)
    if errs or fx is None:
        _fail(f"refusing to seed: {len(errs)} fixture check failure(s); run `ehr fixtures-check`")
    report = do_seed(es_client("setup"), fx)  # type: ignore[arg-type]
    typer.echo(json.dumps(report.__dict__, indent=2))


@app.command("reset-demo")
def reset_demo(
    yes: Annotated[bool, typer.Option("--yes-delete-synthetic-demo-data")] = False,
) -> None:
    """Delete ONLY ehr-* synthetic demo indices and data stream (guarded by index _meta)."""
    from elastic_handover.es.client import es_client
    from elastic_handover.es.indices import reset_demo as do_reset

    if not yes:
        _fail("refusing: pass --yes-delete-synthetic-demo-data to confirm deletion of ehr-* demo data")
    removed = do_reset(es_client("setup"))
    typer.echo(json.dumps({"removed": removed}, indent=2))


def _deps():
    from elastic_handover.auth import load_users
    from elastic_handover.es.client import es_client
    from elastic_handover.graph.baseline import Deps

    s = get_settings()
    return Deps(es=es_client("app"), users=load_users(s.fixtures_dir / "team.json"), settings=s)


def _hdeps():
    from elastic_handover.graph.hardened import Deps as HDeps

    d = _deps()
    return HDeps(es=d.es, users=d.users, settings=d.settings)


@app.command()
def assess(
    engagement_id: str,
    as_user: Annotated[str, typer.Option("--as", help="synthetic demo identity, e.g. u-ada")],
    variant: Annotated[str, typer.Option(help="baseline | hardened")] = "hardened",
    model: Annotated[str | None, typer.Option(help="assessor model key (elastic_handover.llm.MODELS)")] = None,
    critic: Annotated[
        str | None, typer.Option(help="critic model for this run, e.g. gpt-5.4-mini (allow-listed)")
    ] = None,
) -> None:
    """Assess one engagement. Hardened runs pause at human review when the pack is ready."""
    try:
        if variant == "baseline":
            from elastic_handover.graph.baseline import run_baseline

            state = run_baseline(_deps(), engagement_id=engagement_id, user_id=as_user, model_key=model)
        else:
            from elastic_handover.graph.hardened import run_hardened

            state = run_hardened(
                _hdeps(), engagement_id=engagement_id, user_id=as_user, model_key=model, critic_key=critic
            )
    except (PermissionError, ConfigError) as exc:
        _fail(str(exc))
    if state.get("error"):
        _fail(f"recoverable system error at {state['error']['stage']}: {state['error']['kind']}")
    usage = state["usage"] if isinstance(state["usage"], list) else [state["usage"]]
    summary = {
        "run_id": state["run_id"],
        "assessment_id": state.get("assessment_id"),
        "variant": variant,
        "cost_usd": round(sum(u.get("cost_usd") or 0 for u in usage), 6),
        "model_calls": [f"{u.get('role', 'assessor')}:{u['model_key']}" for u in usage],
    }
    if variant == "baseline":
        summary["readiness (model-declared)"] = state["model_output"]["readiness"]
    else:
        f = state["final"]
        summary.update(
            {
                "readiness (evidence gate)": f["readiness"],
                "checks_passed": f["checks_passed"],
                "lifecycle": "awaiting_approval" if "__interrupt__" in state else "draft",
                "statuses": {c["criterion_id"]: c["status"] for c in f["criteria"]},
                "unresolved_findings": [
                    f"{x['code']} {x.get('criterion_id') or ''} {x.get('claim_id') or ''}" for x in f["findings"]
                ],
            }
        )
    typer.echo(json.dumps(summary, indent=2))


@app.command()
def review(
    engagement_id: str,
    assessment_id: str,
    decision: Annotated[str, typer.Option(help="approve | request_changes | reject")],
    reason: Annotated[str, typer.Option()],
    as_user: Annotated[str, typer.Option("--as")],
    acknowledge_disputes: Annotated[bool, typer.Option(help="confirm you reviewed claims the critic disputes")] = False,
    next_critic: Annotated[
        str | None, typer.Option(help="with request_changes: critic for the next revision, e.g. gpt-5.4-mini")
    ] = None,
) -> None:
    """Record a delivery-lead decision (server-side checks), then wake the paused run."""
    from elastic_handover.graph.hardened import resume_hardened
    from elastic_handover.review import ReviewError, decide

    d = _hdeps()
    try:
        rec = decide(
            d.es,
            d.users[as_user],
            engagement_id,
            assessment_id,
            decision,
            reason,
            acknowledge_disputes=acknowledge_disputes,
            next_critic=next_critic,
            settings=d.settings,
        )
    except (ReviewError, KeyError) as exc:
        _fail(f"refused: {exc}")
    state = resume_hardened(d, rec["run_id"]) if rec["from_lifecycle"] == "awaiting_approval" else {}
    typer.echo(
        json.dumps(
            {
                "decision": rec["decision"],
                "to_lifecycle": rec["to_lifecycle"],
                "run_outcome": state.get("outcome"),
                "latest_assessment": state.get("assessment_id"),
            },
            indent=2,
        )
    )


@app.command()
def export(engagement_id: str, assessment_id: str, as_user: Annotated[str, typer.Option("--as")]) -> None:
    """Freshness-checked export of an approved pack to data/exports/."""
    from elastic_handover.review import ReviewError
    from elastic_handover.review import export as do_export

    d = _hdeps()
    try:
        rec = do_export(d.es, d.users[as_user], engagement_id, assessment_id, d.settings.data_dir / "exports")
    except (ReviewError, KeyError) as exc:
        _fail(f"refused: {exc}")
    typer.echo(
        json.dumps(
            {"exported": assessment_id, "export_hash": rec["export_hash"], "file": f"data/exports/{assessment_id}.md"},
            indent=2,
        )
    )


@app.command()
def ingest(
    engagement_id: str,
    file: Annotated[Path, typer.Argument(help="JSON submission, see docs/USER_GUIDE.md")],
    as_user: Annotated[str, typer.Option("--as")],
) -> None:
    """Submit a new evidence version (invalidates pending or approved packs for the engagement)."""
    from elastic_handover.ingest import ArtifactSubmission, IngestError, ingest_version

    d = _hdeps()
    try:
        art, created = ingest_version(
            d.es, d.users[as_user], engagement_id, ArtifactSubmission.model_validate_json(file.read_text())
        )
    except (IngestError, PermissionError, KeyError, ValueError) as exc:
        _fail(f"refused: {exc}")
    typer.echo(json.dumps({"version_id": art.version_id, "created": created, "supersedes": art.supersedes}, indent=2))


@app.command("eval-baseline")
def eval_baseline(
    models: Annotated[str, typer.Option(help="comma-separated model keys")] = "claude-haiku-5-5",
    reps: Annotated[int, typer.Option(help="repetitions for model-dependent cases")] = 3,
    scenarios: Annotated[str | None, typer.Option(help="comma-separated scenario ids (default: all)")] = None,
    workers: int = 6,
) -> None:
    """Run the frozen scenarios against the baseline variant and write reports/baseline/<run_set>/."""
    from elastic_handover.evaluation import run_baseline_eval

    run_set_id, results = run_baseline_eval(
        _deps,
        [m.strip() for m in models.split(",")],
        reps,
        [x.strip() for x in scenarios.split(",")] if scenarios else None,
        workers,
    )
    passed = sum(1 for r in results if r.passed)
    unsupported = sum(1 for r in results if r.passed is None)
    typer.echo(
        f"{run_set_id}: {passed} passed, {len(results) - passed - unsupported} failed, "
        f"{unsupported} not supported -> reports/baseline/{run_set_id}/summary.md"
    )


@app.command("eval-hardened")
def eval_hardened(
    reps: Annotated[int, typer.Option(help="repetitions for model-dependent cases")] = 3,
    scenarios: Annotated[str | None, typer.Option(help="comma-separated scenario ids (default: all)")] = None,
    workers: int = 4,
    critic: Annotated[str | None, typer.Option(help="critic model (default EHR_CRITIC_MODEL)")] = None,
    critic_policy: Annotated[str | None, typer.Option(help="flag | remove (default EHR_CRITIC_POLICY)")] = None,
) -> None:
    """Run the frozen scenarios against the hardened variant (configured assessor + critic)."""
    from elastic_handover.config import check_critic
    from elastic_handover.evaluation import run_hardened_eval

    s = get_settings()
    run_set_id, results = run_hardened_eval(
        _hdeps,
        s.assessor_model,
        check_critic(s, critic),
        reps,
        [x.strip() for x in scenarios.split(",")] if scenarios else None,
        workers,
        critic_policy or s.critic_policy,
    )
    passed = sum(1 for r in results if r.passed)
    typer.echo(
        f"{run_set_id}: {passed} passed, {len(results) - passed} failed -> reports/hardened/{run_set_id}/summary.md"
    )


@app.command()
def judge(
    variant: Annotated[str, typer.Argument(help="baseline | hardened")],
    run_set_id: str,
    model: Annotated[str, typer.Option(help="judge model; provider must differ from the assessor")] = "gpt-5.4-mini",
) -> None:
    """Semantic-support judging of a preserved run set (rubric in docs/EVALUATION.md)."""
    from elastic_handover.judge import judge_run_set

    d = _deps()
    out_dir, summary = judge_run_set(d.es, d.settings, variant, run_set_id, model)
    typer.echo(json.dumps({k: summary[k] for k in summary if k not in ("recorded_at",)}, indent=2))
    typer.echo(f"-> {out_dir.relative_to(ROOT)}/ (claims.jsonl, summary.json, human_sample.md)")


@app.command()
def report(
    baseline: Annotated[str, typer.Option(help="baseline run set id")],
    hardened: Annotated[str, typer.Option(help="hardened run set id (the default configuration)")],
    compare: Annotated[list[str] | None, typer.Option(help="other hardened run sets for the critic comparison")] = None,
) -> None:
    """Generate reports/BEFORE_AFTER.md from recorded run sets, judging and verification results."""
    from elastic_handover.report import build

    typer.echo(f"wrote {build(baseline, hardened, compare).relative_to(ROOT)}")


@app.command("eval-rescore")
def eval_rescore(run_set_id: str, reason: Annotated[str, typer.Option(help="why the scorer changed")]) -> None:
    """Re-score a preserved baseline run set with the current scorer (no model calls)."""
    from elastic_handover.evaluation import rescore

    d = _deps()
    new_id, results = rescore(d.es, d.settings, run_set_id, reason)
    typer.echo(f"{new_id}: {sum(1 for r in results if r.passed)} passed -> reports/baseline/{new_id}/summary.md")


if __name__ == "__main__":
    app()
