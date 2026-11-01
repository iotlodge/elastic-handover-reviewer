"""Handover writer (§5 responsibility 4): deterministic rendering of validated claims.

No LLM prose. The rendered bytes are what a reviewer approves; their hash is the output hash
that approval and export bind to. Export ships these exact bytes.
"""

from __future__ import annotations

import hashlib

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from elastic_handover.models import CriterionAssessment, Engagement, Readiness

BANNER = "SYNTHETIC DEMONSTRATION PACK - fictional engagement, not real customer data."
DRAFT_LABEL = "reviewed internal handover pack; release requires a recorded delivery-lead approval"


def render_pack(
    *,
    engagement: Engagement,
    criteria: list[CriterionAssessment],
    titles: dict[str, str],
    readiness: Readiness,
    revision: int,
    manifest_hash: str,
    policy_id: str,
    policy_version: str,
    template_dir,
) -> tuple[str, str]:
    env = Environment(
        loader=FileSystemLoader(template_dir),
        undefined=StrictUndefined,
        autoescape=False,  # noqa: S701 - markdown output
        keep_trailing_newline=True,
    )
    tpl = env.get_template(f"{engagement.template_id}.md.j2")
    rows = [
        {
            "criterion_id": c.criterion_id,
            "title": titles.get(c.criterion_id, c.criterion_id),
            "status": c.status.value,
            "claims": c.claims,
        }
        for c in criteria
    ]
    text = tpl.render(
        engagement=engagement,
        banner=BANNER,
        draft_label=DRAFT_LABEL,
        revision=revision,
        policy_id=policy_id,
        policy_version=policy_version,
        manifest_hash=manifest_hash,
        readiness=readiness.value,
        criteria=rows,
    )
    return text, pack_hash(text)


def pack_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
