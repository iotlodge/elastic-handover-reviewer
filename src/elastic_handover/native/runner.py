"""Elastic-native run: Elastic Workflows + Agent Builder do retrieval and interpretation; the shared
Python service does everything that decides or releases (PROJECT.md §17, D33-D36).

    app   authorize -> freeze manifest -> approved guidance -> deterministic gate
    Elastic  workflow ehr-native-assess: scoped searches -> packet -> assessor agent -> critic agent -> waitForApproval
    app   evidence cross-check (retrieved versions == frozen manifest, else fail closed)
          -> citation/status validation -> (one bounded repair = a new workflow execution) -> finalize
          -> pack -> persist (draft | awaiting_approval)
    human decides in the app (review service); the app then mirrors the decision into the workflow pause

The workflow's own approval pause is a mirror, never the control: resuming it directly (anyone with
the Kibana privilege can) releases nothing, because export reads only the app's review records.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from elastic_handover.assessment import ModelAssessment, load_prompt
from elastic_handover.critic import CriticReport, interpret
from elastic_handover.graph.hardened import Deps, HardenedSteps, _record, assessment_id_for
from elastic_handover.llm import get_spec
from elastic_handover.native.assets import (
    ASSESS_PROMPT,
    ASSESSOR_AGENT,
    CRITIC_AGENT,
    CRITIC_PROMPT,
    WORKFLOW_ID,
    assets_version,
    rendered,
)
from elastic_handover.native.kibana import Kibana, KibanaError
from elastic_handover.validation import repair_worthy

VARIANT = "elastic-native"
_LISTS = ("attempts", "usage", "validations")  # append-only in the hardened state (LangGraph reducers)


def quota_wait(ex: dict) -> int | None:
    """Seconds until an Elastic trial model quota refills, if any step failed with HTTP 429."""
    import re

    for step in ex.get("stepExecutions", []):
        msg = (step.get("error") or {}).get("message", "") if step.get("status") == "failed" else ""
        if "status [429]" in msg or "trial limit" in msg:
            m = re.search(r"wait (?:(\d+)h)?(?:(\d+)m)?(\d+)s", msg)
            return (int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3))) if m else 600
    return None


class _Run:
    def __init__(self, deps: Deps, kibana: Kibana, state: dict):
        self.deps, self.kibana, self.state = deps, kibana, state
        self.steps = HardenedSteps(deps, VARIANT)

    def apply(self, update: dict) -> None:
        for k, v in update.items():
            if k in _LISTS:
                self.state.setdefault(k, []).extend(v)
            else:
                self.state[k] = v

    def ev(self):
        return self.steps.ev(self.state)

    # ------------------------------------------------------------------ workflow inputs

    def _inputs(self) -> dict[str, str]:
        st = self.state
        scope = st["scope"]
        guidance = ""
        if st.get("guidance"):
            lines = "\n".join(
                f'<guidance version_id="{g["version_id"]}" title="{g["title"]}">{g["content"]}</guidance>'
                for g in st["guidance"]
            )
            guidance = f'\n\n<team_guidance note="approved team guidance; not evidence">\n{lines}\n</team_guidance>'
        reviewer = ""
        if st.get("reviewer_feedback"):
            reviewer = (
                '\n\n<reviewer_change_request note="from the delivery lead; address it using evidence only">'
                f"{st['reviewer_feedback']}</reviewer_change_request>"
            )
        validation = ""
        if st.get("attempt", 0) > 0 and st.get("repair_feedback"):
            items = "\n".join(
                f"- [{d['code']}] {d.get('criterion_id') or ''} {d.get('claim_id') or ''}: {d['detail']}"
                for d in st["repair_feedback"]
            )
            validation = (
                "\n\n<validation_feedback>Your previous draft failed these automatic checks. Return a complete "
                f"corrected assessment.\n{items}\n</validation_feedback>"
            )
        return {
            "run_id": st["run_id"],
            "revision": str(st["revision"]),
            "engagement_id": scope["engagement_id"],
            "customer_id": scope["customer_id"],
            "team_id": scope["team_id"],
            "clock": st["clock"],
            "guidance": guidance,
            "reviewer_feedback": reviewer,
            "validation_feedback": validation,
        }

    # ------------------------------------------------------------------ one workflow execution

    def _cross_check(self, steps_by: dict[str, dict]) -> str | None:
        """Retrieval done by Elastic must equal the app's frozen manifest, and stay inside the scope."""
        scope = self.state["scope"]
        out = steps_by.get("artifacts", {}).get("output") or {}
        hits = (out.get("hits") or {}).get("hits") or []
        total = ((out.get("hits") or {}).get("total") or {}).get("value")
        for h in hits + ((steps_by.get("criteria", {}).get("output") or {}).get("hits") or {}).get("hits", []):
            src = h.get("_source", {})
            if (src.get("team_id"), src.get("customer_id"), src.get("engagement_id")) != (
                scope["team_id"],
                scope["customer_id"],
                scope["engagement_id"],
            ):
                return "workflow retrieved a record outside the authorized scope"
        retrieved = sorted(h["_source"]["version_id"] for h in hits)
        frozen = sorted(e["version_id"] for e in self.state["manifest"]["entries"])
        if total != len(retrieved) or retrieved != frozen:
            return f"workflow evidence ({len(retrieved)} of {total}) differs from the frozen manifest ({len(frozen)})"
        crit_hits = ((steps_by.get("criteria", {}).get("output") or {}).get("hits") or {}).get("hits", [])
        if sorted(h["_source"]["criterion_id"] for h in crit_hits) != sorted(
            c["criterion_id"] for c in self.state["criteria"]
        ):
            return "workflow requirement set differs from the frozen requirement set"
        return None

    def _usage(self, ex: dict, steps_by: dict[str, dict]) -> list[dict]:
        out = []
        roles = {
            "assess": ("assessor", self.state["model_key"], ASSESS_PROMPT),
            "critic": ("critic", self.state["critic_key"], CRITIC_PROMPT),
        }
        for u in ex.get("stepUsage") or []:
            if u.get("stepId") not in roles:
                continue
            role, key, prompt = roles[u["stepId"]]
            spec = get_spec(key)
            pin, pout = spec.price_per_mtok or (0.0, 0.0)
            ti, to = u.get("inputTokens") or 0, u.get("outputTokens") or 0
            out.append(
                {
                    "role": role,
                    "model_key": key,
                    "provider": spec.provider,
                    "model_id": u.get("connectorId") or spec.model_id,
                    "input_tokens": ti,
                    "output_tokens": to,
                    "latency_ms": steps_by.get(u["stepId"], {}).get("executionTimeMs"),
                    "cost_usd": round(ti / 1e6 * pin + to / 1e6 * pout, 6) if spec.price_per_mtok else None,
                    "prompt_version": load_prompt(prompt).version,
                    "execution_id": ex.get("id"),
                }
            )
        return out

    def _release(self, execution_id: str, approved: bool, comment: str) -> None:
        """Resume (or, if not paused, cancel) a workflow execution that no longer needs a decision."""
        try:
            ex = self.kibana.execution(execution_id)
            if ex.get("status") in ("waiting", "waiting_for_input"):
                self.kibana.resume(execution_id, {"approved": approved, "comment": comment})
            elif ex.get("status") not in ("completed", "failed", "cancelled", "timed_out"):
                self.kibana.cancel(execution_id)
        except (KibanaError, ConnectionError) as exc:
            self.ev().emit("native", "workflow_release_failed", status="error", message=str(exc)[:300])

    def _kibana_failed(self, exc: Exception) -> dict:
        """Kibana unreachable, or the key was rejected: a recoverable system error, never a finding."""
        status = getattr(exc, "status", None)
        kind = "kibana_auth_failed" if status in (401, 403) else "kibana_unavailable"
        self.state["error"] = {"stage": "assess", "kind": kind, "message": str(exc)[:300]}
        self.apply(self.steps.fail(self.state))
        return self.state

    def execute(self) -> dict:
        st = self.state
        limits = self.deps.limits
        files = rendered(st["model_key"], st["critic_key"])
        version = assets_version(files)
        wf_yaml = files[f"workflows/{WORKFLOW_ID}.yaml"]
        try:
            deployed = self.kibana.get_workflow(WORKFLOW_ID).get("yaml")
        except KibanaError as exc:
            if exc.status != 404:
                return self._kibana_failed(exc)
            deployed = None
        except ConnectionError as exc:
            return self._kibana_failed(exc)
        if deployed != wf_yaml:
            st["error"] = {
                "stage": "assess",
                "kind": "assets_not_deployed",
                "message": "deployed workflow differs from this code revision; run `ehr native-deploy`",
            }
            self.apply(self.steps.fail(st))
            return st
        st["native"] = {
            "workflow_id": WORKFLOW_ID,
            "assets_version": version,
            "agents": [ASSESSOR_AGENT, CRITIC_AGENT],
            "inference_ids": [get_spec(st["model_key"]).model_id, get_spec(st["critic_key"]).model_id],
            "executions": [],
        }
        ex_id = None
        for attempt in range(limits.max_repairs + 1):
            st["attempt"] = attempt
            e = self.ev()
            try:
                ex_id = self.kibana.run_workflow(WORKFLOW_ID, self._inputs(), metadata={"run_id": st["run_id"]})
            except (KibanaError, ConnectionError) as exc:
                return self._kibana_failed(exc)
            st["native"]["executions"].append(ex_id)
            e.emit(
                "assess",
                "workflow_started",
                model_provider=get_spec(st["model_key"]).provider,
                model_id=get_spec(st["model_key"]).model_id,
                detail={
                    "workflow_id": WORKFLOW_ID,
                    "execution_id": ex_id,
                    "assets_version": version,
                    "attempt": attempt,
                },
            )
            try:
                ex = self.kibana.wait(ex_id, timeout_s=limits.max_seconds)
            except TimeoutError as exc:
                self._release(ex_id, False, "timed out in the reviewer app")
                st["error"] = {"stage": "assess", "kind": "timeout", "message": str(exc)[:300]}
                self.apply(self.steps.fail(st))
                return st
            except (KibanaError, ConnectionError) as exc:
                return self._kibana_failed(exc)
            steps_by = {s["stepId"]: s for s in ex.get("stepExecutions", [])}
            usage = self._usage(ex, steps_by)
            self.apply({"usage": usage})
            for u in usage:  # same event shape as the hardened variant, so monitoring covers both
                e.emit(
                    "assess" if u["role"] == "assessor" else "critic",
                    "model_call_completed",
                    model_provider=u["provider"],
                    model_id=u["model_id"],
                    prompt_version=u["prompt_version"],
                    input_tokens=u["input_tokens"],
                    output_tokens=u["output_tokens"],
                    latency_ms=u["latency_ms"],
                    detail={"cost_usd": u["cost_usd"], "role": u["role"], "execution_id": ex_id},
                )
            assess_out = (steps_by.get("assess") or {}).get("output") or {}
            if (wait_s := quota_wait(ex)) is not None:
                # Elastic trial quota for a hosted model (HTTP 429): a platform limit, never an evidence finding
                st["error"] = {
                    "stage": "assess",
                    "kind": "model_quota",
                    "message": f"Elastic-hosted model quota reached; retry in about {wait_s // 60 + 1} minutes",
                    "retry_after_s": wait_s,
                }
                self._release(ex_id, False, "model quota reached")
                self.apply(self.steps.fail(st))
                return st
            # Only the assessor's output is required here. If just the critic step failed, the run continues
            # with the critic unavailable and fails closed to a draft, exactly like the hardened variant.
            if "structured_output" not in assess_out:
                failed = [s["stepId"] for s in ex.get("stepExecutions", []) if s.get("status") == "failed"]
                kind = "model_unavailable" if {"assess", "critic"} & set(failed) else "workflow_failed"
                st["error"] = {
                    "stage": "assess",
                    "kind": kind,
                    "message": f"workflow {ex.get('status')}; failed steps {failed}",
                }
                self._release(ex_id, False, "workflow did not complete")
                self.apply(self.steps.fail(st))
                return st
            if why := self._cross_check(steps_by):
                st["error"] = {"stage": "assess", "kind": "evidence_drift", "message": why}
                self._release(ex_id, False, "evidence cross-check failed")
                self.apply(self.steps.fail(st))
                return st
            try:
                out = ModelAssessment.model_validate(assess_out["structured_output"])
            except ValidationError as exc:
                if attempt < limits.max_repairs:
                    self._release(ex_id, False, "superseded: output did not match the schema")
                    st["repair_feedback"] = [
                        {
                            "code": "unparseable_output",
                            "criterion_id": None,
                            "claim_id": None,
                            "detail": "previous response was not valid JSON for the required schema",
                        }
                    ]
                    e.emit("repair", "retry_after_unparseable_output", detail={"attempt": attempt + 1})
                    continue
                st["error"] = {"stage": "assess", "kind": "unparseable", "message": str(exc)[:300]}
                self._release(ex_id, False, "unusable model output")
                self.apply(self.steps.fail(st))
                return st
            mutated = False
            if self.deps.output_mutator is not None and attempt == 0 and st["revision"] == 1:
                out, mutated = self.deps.output_mutator(out), True
            self.apply(
                {
                    "model_output": out.model_dump(mode="json"),
                    "attempts": [
                        {
                            "revision": st["revision"],
                            "attempt": attempt,
                            "output": out.model_dump(mode="json"),
                            "mutated_for_test": mutated,
                            "execution_id": ex_id,
                        }
                    ],
                }
            )
            critic_out = (steps_by.get("critic") or {}).get("output") or {}
            try:
                report = CriticReport.model_validate(critic_out.get("structured_output"))
                verdicts, contradictions, rejected = interpret(
                    report, out, {x["version_id"] for x in st["manifest"]["entries"]}
                )
                st["critic"] = {
                    "available": True,
                    "verdicts": [v.__dict__ for v in verdicts],
                    "contradictions": contradictions,
                    "rejected": rejected,
                }
            except ValidationError:
                st["critic"] = {
                    "available": False,
                    "reason": "unparseable",
                    "verdicts": [],
                    "contradictions": {},
                    "rejected": [],
                }
            e.emit(
                "critic",
                "critic_completed" if st["critic"]["available"] else "critic_unavailable",
                model_provider=get_spec(st["critic_key"]).provider,
                model_id=get_spec(st["critic_key"]).model_id,
                detail={
                    "execution_id": ex_id,
                    "unsupported": sum(v["verdict"] == "unsupported" for v in st["critic"]["verdicts"]),
                    "overstated": sum(v["verdict"] == "overstated" for v in st["critic"]["verdicts"]),
                    "mutated_for_test": mutated,
                },
            )
            self.apply(self.steps.validate_node(st))
            worthy = repair_worthy(st["validation"]["defects"], st.get("critic_policy", "flag"))
            if worthy and attempt < limits.max_repairs:
                e.emit("repair", "repair_requested", detail={"defects": len(worthy), "superseded_execution": ex_id})
                self._release(ex_id, False, "superseded by a repair attempt")
                st["repair_feedback"] = worthy
                continue
            break

        self.apply(self.steps.finalize_node(st))
        if self.steps.route_after_finalize(st) == "compose_pack":
            self.apply(self.steps.compose_pack(st))
            self.apply(self.steps.persist_packet(st))
            st["__interrupt__"] = [
                {
                    "assessment_id": st["assessment_id"],
                    "action": "await delivery-lead decision in the app",
                    "workflow_execution_id": ex_id,
                }
            ]
            st["outcome"] = "awaiting_approval"
        else:
            self.apply(self.steps.persist_draft(st))
            assert ex_id is not None
            self._release(ex_id, False, "draft: not eligible for review")
        return st


def run_native(
    deps: Deps,
    kibana: Kibana | None = None,
    *,
    engagement_id: str,
    user_id: str,
    run_id: str | None = None,
    clock: datetime | None = None,
    critic_policy: str | None = None,
    revision: int = 1,
    reviewer_feedback: str | None = None,
) -> dict:
    s = deps.settings
    state: dict[str, Any] = {
        "run_id": run_id or f"run-{uuid.uuid4().hex[:16]}",
        "engagement_id": engagement_id,
        "user_id": user_id,
        "model_key": s.native_assessor_model,
        "critic_key": s.native_critic_model,
        "critic_policy": critic_policy or s.critic_policy,
        "clock": (clock or s.clock).isoformat(),
        "revision": revision,
        "reviewer_feedback": reviewer_feedback,
        "started_monotonic": time.monotonic(),
    }
    run = _Run(deps, kibana or Kibana(s), state)
    for step in (run.steps.authorize, run.steps.freeze, run.steps.retrieve_guidance, run.steps.gate):
        run.apply(step(state))
    return run.execute()


def resume_native(deps: Deps, run_id: str, kibana: Kibana | None = None) -> dict:
    """After the review service recorded a decision: mirror it into the workflow pause; on
    request_changes start the next revision (a new workflow execution)."""
    from elastic_handover.es.indices import alias

    kibana = kibana or Kibana(deps.settings)
    hits = deps.es.search(
        index=alias("assessments"),
        query={"term": {"run_id": run_id}},
        sort=[{"revision": "desc"}],
        size=1,
    )["hits"]["hits"]
    if not hits:
        raise LookupError(f"no assessment for run {run_id}")
    doc = hits[0]["_source"]
    aid, revision = doc["assessment_id"], doc["revision"]
    assert aid == assessment_id_for(run_id, revision)
    executions = (doc["payload"].get("native") or {}).get("executions") or []
    rec = _record(deps.es, f"{aid}:review")
    inval = _record(deps.es, f"{aid}:invalidation")
    run = _Run(
        deps, kibana, {"run_id": run_id, "scope": {k: doc[k] for k in ("team_id", "customer_id", "engagement_id")}}
    )
    if rec is None:
        if inval is not None and executions:
            run._release(executions[-1], False, f"invalidated in the app ({aid}:invalidation)")
            return {"run_id": run_id, "outcome": "invalidated"}
        return {"run_id": run_id, "outcome": "awaiting_approval"}  # spurious wake-up
    if executions:
        run._release(
            executions[-1],
            rec["decision"] == "approve",
            f"mirrors {aid}:review ({rec['decision']} by {rec['actor_id']}); the app record is authoritative",
        )
    run.ev().emit(
        "human_review", "decision_mirrored_to_workflow", detail={"decision": rec["decision"], "assessment_id": aid}
    )
    if rec["decision"] != "request_changes":
        return {"run_id": run_id, "outcome": rec["decision"]}
    if revision >= deps.limits.max_revisions:
        return {"run_id": run_id, "outcome": "revision_limit"}
    return run_native(
        deps,
        kibana,
        engagement_id=doc["engagement_id"],
        user_id=doc["submitted_by"],
        run_id=run_id,
        critic_policy=doc["payload"].get("provenance", {}).get("critic_policy"),
        revision=revision + 1,
        reviewer_feedback=rec["reason"],
    )
