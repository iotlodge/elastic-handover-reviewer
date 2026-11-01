"""Frozen evidence manifest: the exact artifact versions an assessment used (§7)."""

from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, ConfigDict

from elastic_handover.models import Artifact


class ManifestEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version_id: str
    evidence_type: str
    authority: str
    status: str
    availability: str
    effective_at: str
    content_hash: str | None


class Manifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    engagement_id: str
    entries: list[ManifestEntry]
    manifest_hash: str


def freeze_manifest(engagement_id: str, artifacts: list[Artifact]) -> Manifest:
    entries = sorted(
        (
            ManifestEntry(
                version_id=a.version_id,
                evidence_type=a.evidence_type.value,
                authority=a.authority.value,
                status=a.status.value,
                availability=a.availability.value,
                effective_at=a.effective_at.isoformat(),
                content_hash=a.content_hash,
            )
            for a in artifacts
        ),
        key=lambda e: e.version_id,
    )
    canonical = json.dumps(
        {"engagement_id": engagement_id, "entries": [e.model_dump() for e in entries]},
        sort_keys=True,
        separators=(",", ":"),
    )
    return Manifest(
        engagement_id=engagement_id,
        entries=entries,
        manifest_hash="sha256:" + hashlib.sha256(canonical.encode()).hexdigest(),
    )
