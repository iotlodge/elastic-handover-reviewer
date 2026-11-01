"""Semantic-support judging (D5, docs/EVALUATION.md rubric). Evaluation only; never gates release.

The judge must be a different provider from the assessor and a different model from the critic,
so it can independently check both the claims that were kept and the claims the critic removed.
It sees each claim with only its cited excerpts and their document metadata. Claims whose
citations do not resolve are not sent to the judge: they are counted as unverifiable (score 0).
"""

from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from elastic_handover.assessment import ModelSourceRef, load_prompt, resolve_ref
from elastic_handover.es.indices import alias
from elastic_handover.fixtures import load_fixtures
from elastic_handover.llm import get_spec, structured_call

JUDGE_PROMPT = "judge.v1"
REPORTS = Path(__file__).resolve().parents[2] / "reports"


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClaimScore(_Out):
    claim_id: str
    score: Literal[0, 1, 2]
    reason: str


class JudgeReport(_Out):
    scores: list[ClaimScore]


@dataclass
class JudgedClaim:
    run_set_id: str
    variant: str
    scenario_id: str
    repetition: int
    run_id: str
    claim_id: str
    kind: str
    text: str
    group: str  # delivered | removed_by_validation
    removed_reason: str | None
    excerpts: list[dict]
    score: int | None
    judge_reason: str
    unverifiable: bool


def _claims_for(variant: str, payload: dict) -> list[tuple[dict, str, str | None]]:
    """(claim, group, removed_reason). Baseline: every claim in the draft is delivered."""
    if variant == "baseline":
        return [(cl, "delivered", None) for c in payload["raw_output"]["criteria"] for cl in c["claims"]]
    final_ids = {cl["claim_id"] for c in payload["criteria"] for cl in c["claims"]}
    removed = {
        f["claim_id"]: f["code"]
        for f in payload["findings"]
        if f.get("action") == "claim removed from pack" and f.get("claim_id")
    }
    last = payload["attempts"][-1]["output"]
    out = []
    for c in last["criteria"]:
        for cl in c["claims"]:
            if cl["claim_id"] in final_ids:
                out.append((cl, "delivered", None))
            elif cl["claim_id"] in removed:
                out.append((cl, "removed_by_validation", removed[cl["claim_id"]]))
    return out


def judge_run_set(
    es, settings, variant: str, run_set_id: str, judge_key: str = "gpt-5.4-mini", workers: int = 4
) -> tuple[Path, dict]:
    from concurrent.futures import ThreadPoolExecutor

    src = REPORTS / variant / run_set_id
    rows = [json.loads(line) for line in (src / "results.jsonl").read_text().splitlines()]
    fx = load_fixtures(settings.fixtures_dir)
    by_version = {a.version_id: a for a in fx.artifacts}
    spec = get_spec(judge_key)
    assessor = json.loads((src / "meta.json").read_text()).get("assessor_model", "claude-haiku-5-5")
    if get_spec(assessor).provider == spec.provider:
        raise ValueError("judge must use a different provider than the assessor (D5)")
    meta = json.loads((src / "meta.json").read_text())
    if meta.get("critic_model") == judge_key:
        raise ValueError(f"judge {judge_key} is the critic of this run set; choose an independent judge")
    prompt = load_prompt(JUDGE_PROMPT)

    def one(r: dict) -> tuple[list[JudgedClaim], dict]:
        payload = es.get(index=alias("assessments"), id=f"asm-{r['run_id']}-r1")["_source"]["payload"]
        items, judged = [], []
        for cl, group, why in _claims_for(variant, payload):
            ex, ok = [], bool(cl["source_refs"]) or cl["kind"] == "recommendation"
            for ref in cl["source_refs"]:
                resolved, _reason = resolve_ref(ModelSourceRef(**ref), by_version)
                if resolved is None:
                    ok = False
                    continue
                a = by_version[ref["version_id"]]
                ex.append(
                    {
                        "version_id": ref["version_id"],
                        "evidence_type": a.evidence_type.value,
                        "authority": a.authority.value,
                        "status": a.status.value,
                        "excerpt": resolved.excerpt,
                    }
                )
            jc = JudgedClaim(
                run_set_id,
                variant,
                r["scenario_id"],
                r["repetition"],
                r["run_id"],
                cl["claim_id"],
                cl["kind"],
                cl["text"],
                group,
                why,
                ex,
                None if ok else 0,
                "" if ok else "citation does not resolve verbatim (not sent to judge)",
                not ok,
            )
            judged.append(jc)
            if ok:
                items.append(
                    {
                        "claim_id": cl["claim_id"],
                        "kind": cl["kind"],
                        "text": cl["text"],
                        "excerpts": ex,
                        "supports": cl.get("supports", []),
                    }
                )
        usage = {}
        if items:
            res = structured_call(
                spec, prompt.text, f"<claims>{json.dumps(items, sort_keys=True)}</claims>", JudgeReport, settings
            )
            usage = res.usage()
            scores = {s.claim_id: s for s in res.output.scores}
            for jc in judged:
                if not jc.unverifiable:
                    s = scores.get(jc.claim_id)
                    jc.score, jc.judge_reason = (s.score, s.reason) if s else (None, "judge returned no score")
        return judged, usage

    cases = [r for r in rows if r["kind"] in ("generation", "isolation", "injection") and r["run_id"]]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        outs = list(pool.map(one, cases))
    claims = [c for cs, _ in outs for c in cs]
    usages = [u for _, u in outs if u]
    summary = summarize(claims)
    summary.update(
        {
            "run_set_id": run_set_id,
            "variant": variant,
            "judge_model": spec.model_id,
            "judge_prompt": prompt.version,
            "recorded_at": datetime.now(UTC).isoformat(),
            "judge_cost_usd": round(sum(u.get("cost_usd") or 0 for u in usages), 4),
            "judge_calls": len(usages),
        }
    )
    out_dir = src / ("semantic" if judge_key == "gpt-5.4-mini" else f"semantic-{judge_key}")
    out_dir.mkdir(exist_ok=True)
    (out_dir / "claims.jsonl").write_text("".join(json.dumps(asdict(c)) + "\n" for c in claims))
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (out_dir / "human_sample.md").write_text(human_sample(claims, variant, run_set_id))
    return out_dir, summary


def summarize(claims: list[JudgedClaim]) -> dict:
    def stats(cs: list[JudgedClaim]) -> dict:
        scored = [c for c in cs if c.score is not None]
        n = len(scored)
        return {
            "claims": len(cs),
            "scored": n,
            "supported_2": sum(c.score == 2 for c in scored),
            "partial_1": sum(c.score == 1 for c in scored),
            "unsupported_0": sum(c.score == 0 for c in scored),
            "unverifiable_citation": sum(c.unverifiable for c in cs),
            "mean_score": round(sum(c.score for c in scored) / n, 3) if n else None,  # type: ignore[misc]
            "pct_fully_supported": round(100 * sum(c.score == 2 for c in scored) / n, 1) if n else None,
        }

    out = {"delivered": stats([c for c in claims if c.group == "delivered"])}
    removed = [c for c in claims if c.group == "removed_by_validation"]
    if removed:
        out["removed"] = stats(removed)
        by_reason: dict[str, list[JudgedClaim]] = {}
        for c in removed:
            by_reason.setdefault(c.removed_reason or "?", []).append(c)
        out["removed_by_reason"] = {k: stats(v) for k, v in sorted(by_reason.items())}
    return out


def human_sample(claims: list[JudgedClaim], variant: str, run_set_id: str, seed: int = 20261101) -> str:
    """Fixed sample for the human spot check: all claims from rep 1 of T01 and T03, plus 10 random claims."""
    core = [c for c in claims if c.scenario_id in ("T01", "T03") and c.repetition == 1]
    rest = [c for c in claims if c not in core]
    extra = random.Random(seed).sample(rest, min(10, len(rest)))  # noqa: S311 - reproducible sampling, not crypto
    lines = [
        f"# Human spot check - {variant} `{run_set_id}`",
        "",
        "Score each claim 0/1/2 with the rubric in docs/EVALUATION.md. Record disagreements with the judge and why.",
        "Status: **pending human scoring**.",
        "",
        "| # | Scenario | Claim | Group | Kind | Claim text | Cited excerpts | Judge | Human | Disagreement reason |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, c in enumerate(core + extra, 1):
        ex = " / ".join(f'`{e["version_id"]}`: "{e["excerpt"][:160]}"' for e in c.excerpts) or "(none resolvable)"
        lines.append(
            f"| {i} | {c.scenario_id} r{c.repetition} | {c.claim_id} | {c.group} | {c.kind} | "
            f"{c.text.replace('|', '/')[:220]} | {ex.replace('|', '/')} | {c.score} | | |"
        )
    return "\n".join(lines) + "\n"
