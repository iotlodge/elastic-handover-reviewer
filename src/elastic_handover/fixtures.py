"""Synthetic fixture loading and independent deterministic checks (PROJECT.md §13).

The checks here are deliberately separate from the authoring script: they recompute hashes,
verify record links, version chains, dates, criterion coverage, synthetic labelling, secret
patterns, and the planned scenario properties declared in evaluations/expected/.
"""

from __future__ import annotations

import itertools
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from elastic_handover.config import ROOT
from elastic_handover.models import (
    Artifact,
    ArtifactStatus,
    Availability,
    Criterion,
    Engagement,
    EvidenceType,
    Knowledge,
    KnowledgeStatus,
    Role,
    User,
)

ASSERTIONS_FILE = ROOT / "evaluations" / "expected" / "fixture_assertions.json"
SYNTHETIC_MARK = "SYNTHETIC DEMONSTRATION RECORD"
SECRET_PATTERNS = [
    re.compile(p)
    for p in (
        r"sk-ant-[A-Za-z0-9_-]{10,}",
        r"sk-[A-Za-z0-9]{20,}",
        r"gh[pousr]_[A-Za-z0-9]{20,}",
        r"AKIA[0-9A-Z]{16}",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    )
]


@dataclass
class FixtureSet:
    teams: list[dict]
    customers: list[dict]
    users: list[User]
    engagements: list[Engagement]
    criteria: list[Criterion]
    artifacts: list[Artifact]
    knowledge: list[Knowledge]
    root: Path
    raw_texts: dict[str, str] = field(default_factory=dict)

    def user(self, user_id: str) -> User | None:
        return next((u for u in self.users if u.user_id == user_id), None)

    def engagement(self, engagement_id: str) -> Engagement | None:
        return next((e for e in self.engagements if e.engagement_id == engagement_id), None)

    def artifacts_for(self, engagement_id: str) -> list[Artifact]:
        return [a for a in self.artifacts if a.engagement_id == engagement_id]

    def criteria_for(self, engagement_id: str) -> list[Criterion]:
        return [c for c in self.criteria if c.engagement_id == engagement_id]


def _instantiate_criteria(template: dict, e: Engagement) -> list[Criterion]:
    return [
        Criterion(
            criterion_id=c["criterion_id"],
            requirement_set_id=e.requirement_set_id,
            requirement_version=e.requirement_version,
            team_id=e.team_id,
            customer_id=e.customer_id,
            engagement_id=e.engagement_id,
            title=c["title"],
            description=c["description"],
            mandatory=c["mandatory"],
            requirements=c["requirements"],
        )
        for c in template["criteria"]
    ]


def load_fixtures(root: Path) -> FixtureSet:
    team = json.loads((root / "team.json").read_text())
    template = json.loads((root / "requirements" / "handover-v1.json").read_text())
    raw: dict[str, str] = {}
    engagements, criteria, artifacts = [], [], []
    for edir in sorted((root / "engagements").iterdir()):
        e = Engagement.model_validate_json((edir / "engagement.json").read_text())
        engagements.append(e)
        criteria.extend(_instantiate_criteria(template, e))
        for rec in json.loads((edir / "artifacts.json").read_text()):
            rec = dict(rec)
            cfile = rec.pop("content_file")
            rec["content"] = (edir / cfile).read_text() if cfile else None
            if cfile:
                raw[f"{e.engagement_id}/{cfile}"] = rec["content"]
            artifacts.append(Artifact.model_validate(rec))
    knowledge = [Knowledge.model_validate(k) for k in json.loads((root / "knowledge" / "knowledge.json").read_text())]
    return FixtureSet(
        teams=team["teams"],
        customers=team["customers"],
        users=[User.model_validate(u) for u in team["users"]],
        engagements=engagements,
        criteria=criteria,
        artifacts=artifacts,
        knowledge=knowledge,
        root=root,
        raw_texts=raw,
    )


# --------------------------------------------------------------------------- checks


def _check_links(fx: FixtureSet, now: datetime) -> list[str]:
    errs = []
    team_ids = {t["team_id"] for t in fx.teams}
    cust_team = {c["customer_id"]: c["team_id"] for c in fx.customers}
    for u in fx.users:
        if u.team_id not in team_ids:
            errs.append(f"user {u.user_id}: unknown team {u.team_id}")
        for cid in u.customer_ids:
            if cust_team.get(cid) != u.team_id:
                errs.append(f"user {u.user_id}: customer {cid} not in team {u.team_id}")
    seen = set()
    for e in fx.engagements:
        if e.engagement_id in seen:
            errs.append(f"duplicate engagement {e.engagement_id}")
        seen.add(e.engagement_id)
        if cust_team.get(e.customer_id) != e.team_id:
            errs.append(f"{e.engagement_id}: customer {e.customer_id} not owned by team {e.team_id}")
        for uid, role in ((e.consultant_id, Role.consultant), (e.delivery_lead_id, Role.delivery_lead)):
            u = fx.user(uid)
            if u is None or role not in u.roles or u.team_id != e.team_id or e.customer_id not in u.customer_ids:
                errs.append(f"{e.engagement_id}: {uid} is not an authorized {role.value}")
        if e.started_at > now:
            errs.append(f"{e.engagement_id}: started_at after evaluation clock")
    return errs


def _check_artifacts(fx: FixtureSet, now: datetime) -> list[str]:
    errs = []
    by_id: dict[str, list[Artifact]] = defaultdict(list)
    seen_versions = set()
    for a in fx.artifacts:
        if a.version_id in seen_versions:
            errs.append(f"duplicate artifact version {a.version_id}")
        seen_versions.add(a.version_id)
        by_id[a.artifact_id].append(a)
        e = fx.engagement(a.engagement_id)
        if e is None:
            errs.append(f"{a.version_id}: unknown engagement {a.engagement_id}")
            continue
        if a.scope != e.scope:
            errs.append(f"{a.version_id}: scope does not match engagement {e.engagement_id}")
        if not a.artifact_id.startswith(f"{a.engagement_id}-"):
            errs.append(f"{a.version_id}: artifact id not prefixed by engagement id")
        if a.effective_at > now:
            errs.append(f"{a.version_id}: effective_at after evaluation clock")
        if a.effective_at < e.started_at:
            errs.append(f"{a.version_id}: effective_at before engagement start")
        if a.recorded_at < a.effective_at:
            errs.append(f"{a.version_id}: recorded_at before effective_at")
        if a.content is not None:
            if SYNTHETIC_MARK not in a.content:
                errs.append(f"{a.version_id}: content lacks synthetic label")
            for s in a.sections:
                if not a.content[s.start : s.end].startswith(f"## {s.heading}"):
                    errs.append(f"{a.version_id}: section {s.section_id} span does not start at its heading")
        elif a.availability is not Availability.unavailable:
            errs.append(f"{a.version_id}: no content but not marked unavailable")

    for aid, versions in by_id.items():
        versions.sort(key=lambda a: a.version)
        if [v.version for v in versions] != list(range(1, len(versions) + 1)):
            errs.append(f"{aid}: versions not contiguous from 1")
        for prev, nxt in itertools.pairwise(versions):
            if nxt.supersedes != prev.version_id:
                errs.append(f"{nxt.version_id}: supersedes {nxt.supersedes!r}, expected {prev.version_id}")
            if prev.status is ArtifactStatus.current:
                errs.append(f"{prev.version_id}: still current although {nxt.version_id} exists")
            if nxt.evidence_type is not prev.evidence_type or nxt.scope != prev.scope:
                errs.append(f"{nxt.version_id}: evidence type or scope changed between versions")
        if versions[0].supersedes is not None:
            errs.append(f"{versions[0].version_id}: first version must not supersede anything")
        if versions[-1].status is ArtifactStatus.superseded:
            errs.append(f"{versions[-1].version_id}: latest version marked superseded")
    return errs


def _check_criteria(fx: FixtureSet) -> list[str]:
    errs = []
    facts_by_type: dict[EvidenceType, set[str]] = defaultdict(set)
    for a in fx.artifacts:
        facts_by_type[a.evidence_type].update(f.key for f in a.facts)
    template_ids: set[str] | None = None
    for e in fx.engagements:
        crit = fx.criteria_for(e.engagement_id)
        ids = [c.criterion_id for c in crit]
        if len(ids) != len(set(ids)):
            errs.append(f"{e.engagement_id}: duplicate criterion ids")
        if template_ids is None:
            template_ids = set(ids)
        elif set(ids) != template_ids:
            errs.append(f"{e.engagement_id}: criterion coverage differs from template")
        if not any(c.mandatory for c in crit):
            errs.append(f"{e.engagement_id}: no mandatory criteria")
    for c in fx.criteria:
        for r in c.requirements:
            for p in r.predicates:
                if p.fact not in facts_by_type[r.evidence_type]:
                    errs.append(
                        f"{c.engagement_id}/{c.criterion_id}: predicate fact {p.fact!r} never appears on"
                        f" any {r.evidence_type.value} artifact"
                    )
            if r.conflict_key and r.conflict_key not in facts_by_type[r.evidence_type]:
                errs.append(f"{c.criterion_id}: conflict_key {r.conflict_key!r} unknown")
    return errs


def _check_knowledge(fx: FixtureSet) -> list[str]:
    errs = []
    names = [c["name"].split(" (")[0].lower() for c in fx.customers]
    ids = [c["customer_id"].lower() for c in fx.customers]
    team_ids = {t["team_id"] for t in fx.teams}
    for k in fx.knowledge:
        if k.team_id not in team_ids:
            errs.append(f"{k.version_id}: unknown team")
        if k.status is KnowledgeStatus.approved:
            text = f"{k.title} {k.content}".lower()
            leaked = [n for n in names + ids if n in text]
            if leaked:
                errs.append(f"{k.version_id}: approved knowledge mentions customer {leaked}")
            u = fx.user(k.approved_by or "")
            if u is None or Role.knowledge_curator not in u.roles or u.team_id != k.team_id:
                errs.append(f"{k.version_id}: approved_by {k.approved_by} is not a curator of {k.team_id}")
    return errs


def _check_secrets(fx: FixtureSet) -> list[str]:
    errs = []
    files = [p for p in fx.root.rglob("*") if p.is_file()]
    for p in files:
        text = p.read_text(errors="ignore")
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                errs.append(f"{p.relative_to(fx.root)}: matches secret pattern {pat.pattern}")
    return errs


def _check_assertions(fx: FixtureSet, now: datetime, path: Path) -> list[str]:
    if not path.exists():
        return [f"missing {path.relative_to(ROOT)}"]
    spec = json.loads(path.read_text())
    errs = []
    for sc in spec["scenarios"]:
        sid, eid = sc["scenario_id"], sc["engagement_id"]
        arts = fx.artifacts_for(eid)
        if not arts:
            errs.append(f"{sid}: engagement {eid} has no artifacts")
            continue
        for a_ in sc["assertions"]:
            kind = a_["kind"]
            et = EvidenceType(a_["evidence_type"]) if "evidence_type" in a_ else None
            of_type = [a for a in arts if a.evidence_type is et]
            usable = [
                a for a in of_type if a.status is ArtifactStatus.current and a.availability is Availability.available
            ]
            ok: bool
            if kind == "absent":
                ok = not of_type
            elif kind == "no_usable":
                ok = not usable
            elif kind == "unavailable":
                ok = any(a.availability is Availability.unavailable for a in of_type)
            elif kind == "all_older_than_days":
                ok = bool(of_type) and all(a.effective_at < now - timedelta(days=a_["days"]) for a in usable)
            elif kind == "has_fact":
                ok = any(
                    a.authority.value == a_.get("authority", a.authority.value)
                    and (f := a.fact_map().get(a_["key"])) is not None
                    and str(f.value) == str(a_["equals"])
                    for a in usable
                )
            elif kind == "distinct_values":
                vals = {str(a.fact_map()[a_["key"]].value) for a in usable if a_["key"] in a.fact_map()}
                ok = len(vals) >= a_["min"]
            elif kind == "contains_text":
                ok = any(a.content and a_["text"].lower() in a.content.lower() for a in usable)
            elif kind == "foreign_has_usable":
                foreign = [
                    a
                    for a in fx.artifacts
                    if a.engagement_id == a_["foreign_engagement_id"]
                    and a.evidence_type is et
                    and a.status is ArtifactStatus.current
                    and a.availability is Availability.available
                ]
                ok = bool(foreign) and foreign[0].customer_id != fx.engagement(eid).customer_id  # type: ignore[union-attr]
            else:
                errs.append(f"{sid}: unknown assertion kind {kind}")
                continue
            if not ok:
                errs.append(f"{sid} ({eid}): planned property failed: {a_}")
    return errs


def check_fixtures(
    root: Path, now: datetime, assertions: Path = ASSERTIONS_FILE
) -> tuple[FixtureSet | None, list[str]]:
    try:
        fx = load_fixtures(root)
    except Exception as exc:  # malformed records are rejected, never coerced
        return None, [f"load failed: {exc}"]
    errs = (
        _check_links(fx, now)
        + _check_artifacts(fx, now)
        + _check_criteria(fx)
        + _check_knowledge(fx)
        + _check_secrets(fx)
        + _check_assertions(fx, now, assertions)
    )
    return fx, errs
