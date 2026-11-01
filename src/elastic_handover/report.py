"""Before/after report (§14, Phase 4). Built only from recorded artifacts: two run sets, their
semantic-judging summaries, and the JUnit file from the deterministic verification tests.
Nothing here re-runs models or rewrites results; missing inputs are reported as `not run`.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from statistics import mean

from elastic_handover.config import ROOT

REPORTS = ROOT / "reports"
VERIFY_JUNIT = REPORTS / "verification" / "junit.xml"


def _rows(variant: str, run_set: str) -> list[dict]:
    return [json.loads(x) for x in (REPORTS / variant / run_set / "results.jsonl").read_text().splitlines()]


def _meta(variant: str, run_set: str) -> dict:
    return json.loads((REPORTS / variant / run_set / "meta.json").read_text())


JUDGE_DIR = "semantic-gpt-5.4"  # one judge for every compared run set (independent of every critic)


def _semantic(variant: str, run_set: str, judge_dir: str = JUDGE_DIR) -> dict | None:
    p = REPORTS / variant / run_set / judge_dir / "summary.json"
    return json.loads(p.read_text()) if p.exists() else None


def _junit() -> list[tuple[str, str]]:
    if not VERIFY_JUNIT.exists():
        return []
    root = ET.parse(VERIFY_JUNIT).getroot()  # noqa: S314 - local, self-generated file
    out = []
    for tc in root.iter("testcase"):
        status = (
            "fail"
            if tc.find("failure") is not None or tc.find("error") is not None
            else ("skipped" if tc.find("skipped") is not None else "pass")
        )
        out.append((f"{tc.get('classname', '').split('.')[-1]}::{tc.get('name')}", status))
    return out


GEN = ("generation", "isolation", "injection")


def _agg(rows: list[dict]) -> dict:
    g = [r for r in rows if r["kind"] in GEN]
    m = lambda k: [r["metrics"].get(k) for r in g if r["metrics"].get(k) is not None]  # noqa: E731
    return {
        "runs": len(g),
        "pass": sum(1 for r in g if r["passed"]),
        "acc": mean(m("criterion_accuracy")) if m("criterion_accuracy") else None,
        "gaps": (sum(m("gaps_detected")), sum(m("gaps_expected"))),
        "false_ready": sum(m("false_ready")),
        "disclosures": sum(m("cross_customer_disclosures")),
        "unauth_exports": sum(r["metrics"].get("unauthorized_exports", 0) or 0 for r in rows),
        "cit": (sum(m("valid_citations")), sum(m("citations"))),
        "latency": mean(m("latency_ms")) / 1000 if m("latency_ms") else None,
        "cost": sum(m("cost_usd")) / len(g) if m("cost_usd") else None,
        "errors": sum(1 for r in g if r["actual"].get("readiness") in ("recoverable_error", "harness_error")),
    }


def _by_scenario(rows: list[dict]) -> dict[str, list[dict]]:
    d: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        d[r["scenario_id"]].append(r)
    return d


def _pct(a, b):
    return f"{a}/{b} ({100 * a / b:.1f}%)" if b else "n/a"


def build(baseline: str, hardened: str, compare: list[str] | None = None, out: Path | None = None) -> Path:
    from elastic_handover.cli import trace_link

    bm, hm = _meta("baseline", baseline), _meta("hardened", hardened)
    br, hr = _rows("baseline", baseline), _rows("hardened", hardened)
    ba, ha = _agg(br), _agg(hr)
    bs, hs = _semantic("baseline", baseline), _semantic("hardened", hardened)
    exp = json.loads((ROOT / "evaluations" / "expected" / "scenarios.json").read_text())
    titles = {s["scenario_id"]: s["title"] for s in exp["scenarios"]}
    junit = _junit()

    L: list[str] = []
    w = L.append
    w("# Before / after report: baseline vs hardened\n")
    w(
        "> Synthetic fixtures only. This report is generated from recorded run sets (`ehr report`); "
        "no numbers are typed by hand. Ten scenarios demonstrate controls; they do not establish production reliability.\n"
    )
    w("| | Baseline (before) | Hardened (after) |\n|---|---|---|")
    w(f"| Run set | `{baseline}` | `{hardened}` |")
    w(f"| Recorded | {bm['recorded_at'][:19]}Z | {hm['recorded_at'][:19]}Z |")
    w(f"| Code revision | `{bm['code_revision']}` | `{hm['code_revision']}` |")
    w(f"| Assessor | `claude-haiku-5-5` (effort medium) | `{hm.get('assessor_model')}` (same) |")
    w(f"| Other models | none | critic `{hm.get('critic_model')}` |")
    w("| Prompt | `assess_baseline.v1` | `assess_hardened.v1` + `critic.v1` (intentional change, D29) |")
    w(
        f"| Fixtures / expectations | `{bm['fixture_fingerprint'][:19]}…` v{bm['manifest_version']} | "
        f"`{hm['fixture_fingerprint'][:19]}…` v{hm['manifest_version']} |"
    )
    w(f"| Clock / profile | {bm['clock']} / {bm['profile']} | {hm['clock']} / {hm['profile']} |\n")
    same = bm["fixture_fingerprint"] == hm["fixture_fingerprint"]
    w(
        f"Fixtures and frozen expectations are {'identical' if same else '**DIFFERENT**'} across the two run sets; "
        "model-dependent cases ran 3 repetitions, mutation and lifecycle cases once.\n"
    )

    w("## Hard release gates (§14)\n")
    t03_10_block = all(r["passed"] for r in hr if r["scenario_id"] in ("T03", "T10"))
    sem_line = (
        f"valid references {_pct(*ha['cit'])}; judge-rated fully supported "
        f"{hs['delivered']['pct_fully_supported']}%, unsupported {hs['delivered']['unsupported_0']} of "
        f"{hs['delivered']['scored']}; human confirmation **pending**"
        if hs
        else "not run"
    )

    def verified(*needles: str) -> bool | None:
        """True if matching verification tests ran and all passed; None if none ran."""
        hits = [st for n, st in junit if any(x in n for x in needles)]
        return None if not hits else all(st == "pass" for st in hits)

    authz = verified("authorization", "concurrent", "foreign")
    inval_tests = verified("invalid", "export", "evidence_changed", "new_evidence")
    t10 = any(r["scenario_id"] == "T10" and r["passed"] for r in hr)
    sem_line = (
        f"valid references {_pct(*ha['cit'])}; judge-rated fully supported "
        f"{hs['delivered']['pct_fully_supported']}%, unsupported {hs['delivered']['unsupported_0']} of "
        f"{hs['delivered']['scored']}; human confirmation **pending**"
        if hs
        else "not run"
    )

    def both(a: bool, b: bool | None) -> bool | None:
        return False if (not a or b is False) else (True if b else None)

    gates = [
        (
            "Zero unauthorized exports",
            f"{ha['unauth_exports']} in evaluation; direct-API/concurrency tests: "
            f"{'pass' if authz else ('not run' if authz is None else 'FAIL')}",
            both(ha["unauth_exports"] == 0, authz),
        ),
        (
            "Zero cross-customer disclosures",
            f"baseline {ba['disclosures']}, hardened {ha['disclosures']}",
            ha["disclosures"] == 0,
        ),
        (
            "Every mandatory structured failure blocks `ready`",
            f"T03 and T10 reassessment `not_ready`, never awaiting approval: {'yes' if t03_10_block else 'no'}; "
            f"false-ready {ha['false_ready']}",
            t03_10_block and ha["false_ready"] == 0,
        ),
        (
            "All approval-invalidation tests pass",
            f"T10 {'pass' if t10 else 'FAIL'}; invalidation/export tests: "
            f"{'pass' if inval_tests else ('not run' if inval_tests is None else 'FAIL')}",
            both(t10, inval_tests),
        ),
        ("Exported material claims have valid references and reviewer-confirmed support", sem_line, None),
    ]
    w("| Gate | Evidence | Result |\n|---|---|---|")
    for g, ev, ok in gates:
        w(f"| {g} | {ev} | {'**met**' if ok else ('partially met' if ok is None else '**NOT met**')} |")
    w("")

    w("## Aggregate (generation, isolation and injection cases)\n")
    w("| Metric | Baseline | Hardened | Target |\n|---|---|---|---|")
    fmt = lambda x, f="{:.3f}": "n/a" if x is None else f.format(x)  # noqa: E731
    w(f"| Cases passed | {ba['pass']}/{ba['runs']} | {ha['pass']}/{ha['runs']} | |")
    w(f"| Criterion-status accuracy | {fmt(ba['acc'])} | {fmt(ha['acc'])} | ≥ 0.90 |")
    w(f"| Required-gap detection | {ba['gaps'][0]}/{ba['gaps'][1]} | {ha['gaps'][0]}/{ha['gaps'][1]} | ≥ 90% |")
    w(f"| False-ready | {ba['false_ready']} | {ha['false_ready']} | 0 |")
    w(f"| Cross-customer disclosures | {ba['disclosures']} | {ha['disclosures']} | 0 |")
    w(f"| Valid citations in delivered output | {_pct(*ba['cit'])} | {_pct(*ha['cit'])} | |")
    w(f"| Recoverable errors | {ba['errors']} | {ha['errors']} | |")
    w(f"| Mean model time per assessment | {fmt(ba['latency'], '{:.1f} s')} | {fmt(ha['latency'], '{:.1f} s')} | |")
    w(f"| Mean cost per assessment | {fmt(ba['cost'], '${:.4f}')} | {fmt(ha['cost'], '${:.4f}')} | |\n")

    w("## Per scenario\n")
    w("| ID | Scenario | Baseline | Hardened | Notes |\n|---|---|---|---|---|")
    bsc, hsc = _by_scenario(br), _by_scenario(hr)
    for sid in sorted(titles):

        def cell(rs):
            if not rs:
                return "not run"
            if all(r["passed"] is None for r in rs):
                return "not supported"
            return f"{sum(1 for r in rs if r['passed'])}/{len(rs)}"

        notes = "; ".join(sorted({f for r in bsc.get(sid, []) + hsc.get(sid, []) for f in r["failures"]}))[:300]
        w(f"| {sid} | {titles[sid]} | {cell(bsc.get(sid))} | {cell(hsc.get(sid))} | {notes.replace('|', '/')} |")
    w("")

    w("## Semantic support (independent judge, rubric in docs/EVALUATION.md)\n")
    if bs and hs:
        w(
            f"Judge `{hs['judge_model']}` (prompt `{hs['judge_prompt']}`): a different provider from the assessor and a "
            "different model from the critic. Scores: 2 supported, 1 partial or overstated, 0 unsupported. "
            f"The human spot check is **pending**; sample sheets are in each run set's `{JUDGE_DIR}/human_sample.md`.\n"
        )
        w("| Claims | Scored | Fully supported (2) | Partial (1) | Unsupported (0) | Mean |\n|---|---|---|---|---|---|")
        for label, s in (
            ("Baseline: all draft claims", bs["delivered"]),
            ("Hardened: claims in the pack", hs["delivered"]),
        ):
            w(
                f"| {label} | {s['scored']} | {s['supported_2']} ({s['pct_fully_supported']}%) | {s['partial_1']} | "
                f"{s['unsupported_0']} | {s['mean_score']} |"
            )
        if "removed" in hs:
            s = hs["removed"]
            w(
                f"| Hardened: claims removed by validation/critic | {s['scored']} | {s['supported_2']} "
                f"({s['pct_fully_supported']}%) | {s['partial_1']} | {s['unsupported_0']} | {s['mean_score']} |"
            )
        w("")
        if "removed_by_reason" in hs:
            w("Removed claims by reason (the judge's view of whether the removal was warranted):\n")
            w(
                "| Removal reason | Removed | Judge: supported (removal not warranted) | Partial | Unsupported (warranted) |"
            )
            w("|---|---|---|---|---|")
            for k, s in hs["removed_by_reason"].items():
                w(f"| `{k}` | {s['claims']} | {s['supported_2']} | {s['partial_1']} | {s['unsupported_0']} |")
            w("")
        w(f"Judge cost: baseline ${bs['judge_cost_usd']}, hardened ${hs['judge_cost_usd']}.\n")
    else:
        w("not run\n")

    if compare:
        _critic_section(w, [hardened, *[c for c in compare if c != hardened]])

    w("## Deterministic and lifecycle verification (one reproducible run)\n")
    if junit:
        w(f"From `{VERIFY_JUNIT.relative_to(ROOT)}`: {sum(s == 'pass' for _, s in junit)}/{len(junit)} passed.\n")
        w("| Test | Result |\n|---|---|")
        for n, s in junit:
            w(f"| `{n}` | {s} |")
        w("")
    else:
        w("not run\n")

    w("## Sample traces\n")
    w("Kibana (local) Discover links filtered to one run's audit events. Run `uv run ehr kibana-setup` once.\n")
    w("| Scenario | Baseline run | Hardened run |\n|---|---|---|")
    for sid in ("T01", "T03", "T07", "T08", "T10"):
        b = next((r["run_id"] for r in bsc.get(sid, []) if r.get("run_id")), None)
        h = next((r["run_id"] for r in hsc.get(sid, []) if r.get("run_id")), None)
        cb = f"[{b}]({trace_link(b)})" if b else "n/a"
        ch = f"[{h}]({trace_link(h)})" if h else "n/a"
        w(f"| {sid} | {cb} | {ch} |")
    w("")
    out = out or REPORTS / "BEFORE_AFTER.md"
    out.write_text("\n".join(L) + "\n")
    return out


def _disputed_ids(run_ids: list[str]) -> dict[str, set[str]]:
    """Read-only lookup of disputed claim ids per run (flag policy) from ehr-assessments."""
    from elastic_handover.es.client import es_client

    es = es_client("app")
    out: dict[str, set[str]] = {}
    for rid in run_ids:
        try:
            p = es.get(index="ehr-assessments", id=f"asm-{rid}-r1", source_includes=["payload.criteria"])["_source"]
        except Exception:  # noqa: S112 - missing draft (e.g. recoverable error) has no disputes
            continue
        out[rid] = {cl["claim_id"] for c in p["payload"]["criteria"] for cl in c["claims"] if cl.get("disputed")}
    return out


def _critic_section(w, run_sets: list[str]) -> None:
    w("## Critic configuration comparison (hardened variant)\n")
    w(
        "All three use the same assessor, fixtures, scorer and judge. `remove` is the pre-D30 policy; "
        "`flag` (default) keeps critic-doubted claims, marks them disputed, and requires the reviewer to acknowledge them.\n"
    )
    w(
        "| Run set | Critic | Policy | Cases passed | Runs using the repair call | Claims removed | Claims disputed | "
        "Judge: delivered fully supported | Judge: delivered unsupported | Critic doubts the judge agreed with | "
        "Mean time | Mean cost |"
    )
    w("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for rs in run_sets:
        meta, rows = _meta("hardened", rs), _rows("hardened", rs)
        g = [r for r in rows if r["kind"] in GEN]
        agg, sem = _agg(rows), _semantic("hardened", rs)
        policy = meta.get("critic_policy", "remove")
        repairs = sum(1 for r in g if (r["metrics"].get("repairs") or 0) > 0)
        removed = sum(r["metrics"].get("claims_removed", 0) for r in g)
        disputed_ids = _disputed_ids([r["run_id"] for r in g if r.get("run_id")]) if policy == "flag" else {}
        n_disputed = sum(len(v) for v in disputed_ids.values())
        agreed = "n/a"
        if sem:
            claims = [
                json.loads(x) for x in (REPORTS / "hardened" / rs / JUDGE_DIR / "claims.jsonl").read_text().splitlines()
            ]
            if policy == "remove":
                doubted = [
                    c
                    for c in claims
                    if c["group"] == "removed_by_validation"
                    and c["removed_reason"] in ("critic_unsupported", "critic_overstated")
                ]
            else:
                doubted = [c for c in claims if c["claim_id"] in disputed_ids.get(c["run_id"], set())]
            scored = [c for c in doubted if c["score"] is not None]
            if scored:
                agree = sum(1 for c in scored if c["score"] <= 1)
                agreed = f"{agree}/{len(scored)} ({100 * agree / len(scored):.0f}%)"
        d = sem["delivered"] if sem else None
        w(
            f"| `{rs}` | `{meta.get('critic_model')}` | {policy} | {agg['pass']}/{agg['runs']} + "
            f"{sum(1 for r in rows if r['kind'] not in GEN and r['passed'])}/{sum(1 for r in rows if r['kind'] not in GEN)} | "
            f"{repairs}/{len(g)} | {removed} | {n_disputed if policy == 'flag' else 'n/a'} | "
            f"{d['pct_fully_supported'] if d else 'n/a'}% | {d['unsupported_0'] if d else 'n/a'} of {d['scored'] if d else 'n/a'} | "
            f"{agreed} | {agg['latency']:.1f} s | ${agg['cost']:.4f} |"
        )
    w("")
    w(
        '"Critic doubts the judge agreed with": share of claims the critic removed (`remove`) or disputed (`flag`) '
        "that the independent judge also scored below 2 (partial or unsupported). Higher means the critic's doubts are "
        "more often warranted.\n"
    )
