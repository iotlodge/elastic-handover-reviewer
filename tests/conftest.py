from __future__ import annotations

from datetime import UTC, datetime

import pytest

from elastic_handover.config import ROOT
from elastic_handover.fixtures import load_fixtures
from elastic_handover.models import Artifact, sha256_text

CLOCK = datetime(2026, 6, 30, 12, 0, tzinfo=UTC)
FIXTURES = ROOT / "fixtures" / "synthetic"


def make_artifact(
    artifact_id: str = "ENG-X-A",
    evidence_type: str = "test_result",
    facts: list[dict] | None = None,
    *,
    version: int = 1,
    authority: str = "authoritative",
    status: str = "current",
    availability: str = "available",
    effective_at: str = "2026-06-10T00:00:00Z",
    engagement_id: str = "ENG-X",
    customer_id: str = "C-X",
    content: str = "# t\n\nSYNTHETIC DEMONSTRATION RECORD\n",
    supersedes: str | None = None,
    author_id: str = "u",
) -> Artifact:
    unavailable = availability == "unavailable"
    return Artifact.model_validate(
        dict(
            artifact_id=artifact_id,
            version=version,
            team_id="T-1",
            customer_id=customer_id,
            engagement_id=engagement_id,
            evidence_type=evidence_type,
            authority=authority,
            title="t",
            content_format="markdown",
            content=None if unavailable else content,
            content_hash=None if unavailable else sha256_text(content),
            availability=availability,
            status=status,
            supersedes=supersedes,
            effective_at=effective_at,
            recorded_at=effective_at,
            author_id=author_id,
            source_system="test",
            facts=facts or [],
        )
    )


@pytest.fixture(scope="session")
def clock() -> datetime:
    return CLOCK


@pytest.fixture(scope="session")
def fx():
    return load_fixtures(FIXTURES)
