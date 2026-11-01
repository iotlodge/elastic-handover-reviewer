"""Evidence ingestion: append a new immutable artifact version (§7).

Server-side rules: scope comes from the authorized engagement (never from the submitted record);
version numbers, content hash, sections and recorded_at are computed here; writes are create-only.
The previous current version is marked superseded with optimistic concurrency. Re-submitting
identical content for the latest version is a no-op (idempotent retry).
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from elasticsearch import ConflictError, Elasticsearch
from pydantic import BaseModel, ConfigDict

from elastic_handover.auth import AuthorizationError, authorize_engagement
from elastic_handover.es.indices import alias
from elastic_handover.es.retrieval import EvidenceRetrieval
from elastic_handover.events import RunEvents
from elastic_handover.models import (
    Artifact,
    ArtifactStatus,
    Authority,
    EvidenceType,
    Fact,
    Role,
    Section,
    User,
    sha256_text,
)

SYNTHETIC_MARK = "> SYNTHETIC DEMONSTRATION RECORD - fictional engagement, not real customer data.\n\n"


class IngestError(ValueError):
    pass


class ArtifactSubmission(BaseModel):
    """What a consultant may submit. Scope, version and hashes are deliberately absent."""

    model_config = ConfigDict(extra="forbid")

    artifact_id: str
    evidence_type: EvidenceType
    authority: Authority
    title: str
    content: str
    content_format: str = "markdown"
    effective_at: datetime
    facts: list[Fact] = []
    source_system: str = "ps-delivery-portal"
    expected_content_hash: str | None = None  # optional client-side integrity check


def compute_sections(content: str) -> list[Section]:
    heads = [(m.start(), m.group(1).strip()) for m in re.finditer(r"^## (.+)$", content, re.M)]
    out = []
    for i, (start, heading) in enumerate(heads):
        end = heads[i + 1][0] if i + 1 < len(heads) else len(content)
        sid = re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")
        out.append(Section(section_id=sid, heading=heading, start=start, end=end))
    return out


def ingest_version(es: Elasticsearch, user: User, engagement_id: str, sub: ArtifactSubmission) -> tuple[Artifact, bool]:
    """Returns (artifact, created). created=False means an identical latest version already existed."""
    retrieval = EvidenceRetrieval(es)
    engagement = retrieval.get_engagement(engagement_id)
    if engagement is None:
        raise AuthorizationError("not authorized for this engagement")
    scope = authorize_engagement(user, engagement)
    if not ({Role.consultant, Role.delivery_lead} & set(user.roles)):
        raise AuthorizationError(f"{user.user_id} may not submit evidence")
    if sub.evidence_type is EvidenceType.resolution and engagement.delivery_lead_id != user.user_id:
        raise AuthorizationError("only the engagement's delivery lead may record a conflict resolution")
    if not sub.artifact_id.startswith(f"{engagement_id}-"):
        raise IngestError("artifact_id must be prefixed by the engagement id")

    content = sub.content if "SYNTHETIC DEMONSTRATION RECORD" in sub.content else _with_mark(sub.content)
    content_hash = sha256_text(content)
    if sub.expected_content_hash and sub.expected_content_hash != sha256_text(sub.content):
        raise IngestError("content does not match expected_content_hash")

    versions = sorted(
        (a for a in retrieval.artifacts(scope) if a.artifact_id == sub.artifact_id), key=lambda a: a.version
    )
    prior = versions[-1] if versions else None
    if prior and prior.evidence_type is not sub.evidence_type:
        raise IngestError("evidence_type cannot change between versions")
    if prior and prior.content_hash == content_hash and prior.fact_map() == {f.key: f for f in sub.facts}:
        return prior, False

    now = datetime.now(UTC)
    artifact = Artifact(
        artifact_id=sub.artifact_id,
        version=(prior.version + 1) if prior else 1,
        team_id=scope.team_id,
        customer_id=scope.customer_id,
        engagement_id=scope.engagement_id,
        evidence_type=sub.evidence_type,
        authority=sub.authority,
        title=sub.title,
        content_format=sub.content_format,
        content=content,
        content_hash=content_hash,
        supersedes=prior.version_id if prior else None,
        effective_at=sub.effective_at,
        recorded_at=now,
        author_id=user.user_id,
        source_system=sub.source_system,
        sections=compute_sections(content),
        facts=sub.facts,
    )
    try:
        es.create(
            index=alias("artifacts"),
            id=artifact.version_id,
            document=artifact.model_dump(mode="json"),
            refresh="wait_for",
        )
    except ConflictError as exc:
        raise IngestError(f"{artifact.version_id} was created concurrently; resubmit") from exc
    if prior is not None and prior.status is ArtifactStatus.current:
        _supersede(es, prior.version_id)
    from elastic_handover.review import invalidate_engagement

    invalidated = invalidate_engagement(es, scope, f"new evidence {artifact.version_id} after review packet")
    RunEvents(es, f"ingest-{uuid.uuid4().hex[:12]}", scope, "ingestion").emit(
        "ingest",
        "artifact_version_created",
        detail={
            "version_id": artifact.version_id,
            "supersedes": artifact.supersedes,
            "content_hash": content_hash,
            "author_id": user.user_id,
            "invalidated": invalidated,
        },
    )
    return artifact, True


def _with_mark(content: str) -> str:
    lines = content.split("\n", 1)
    if lines[0].startswith("# "):
        return lines[0] + "\n\n" + SYNTHETIC_MARK + (lines[1].lstrip("\n") if len(lines) > 1 else "")
    return SYNTHETIC_MARK + content


def _supersede(es: Elasticsearch, version_id: str, attempts: int = 3) -> None:
    for _ in range(attempts):
        cur = es.get(index=alias("artifacts"), id=version_id)
        src: dict[str, Any] = cur["_source"]
        if src["status"] != ArtifactStatus.current.value:
            return
        try:
            es.index(
                index=alias("artifacts"),
                id=version_id,
                document={**src, "status": ArtifactStatus.superseded.value},
                if_seq_no=cur["_seq_no"],
                if_primary_term=cur["_primary_term"],
                refresh="wait_for",
            )
            return
        except ConflictError:
            continue
    raise IngestError(f"could not supersede {version_id} after {attempts} concurrent attempts")
