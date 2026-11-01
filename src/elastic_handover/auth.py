"""Authorization of a user against one engagement. Produces the only accepted `Scope`.

The local demonstration profile uses seeded synthetic identities (fixtures/synthetic/team.json).
This is NOT production authentication; see docs/SECURITY.md (Phase 5).
"""

from __future__ import annotations

import json
from pathlib import Path

from elastic_handover.models import Engagement, Role, Scope, User


class AuthorizationError(PermissionError):
    """The user may not act on this engagement. Message never reveals foreign record contents."""


def authorize_engagement(user: User, engagement: Engagement, required: Role | None = None) -> Scope:
    if user.team_id != engagement.team_id or engagement.customer_id not in user.customer_ids:
        raise AuthorizationError(f"{user.user_id} is not authorized for {engagement.engagement_id}")
    if required is not None and required not in user.roles:
        raise AuthorizationError(f"{user.user_id} lacks role {required.value}")
    return engagement.scope


def load_users(team_file: Path) -> dict[str, User]:
    """Seeded synthetic identities for the local demonstration profile."""
    data = json.loads(team_file.read_text())
    return {u["user_id"]: User.model_validate(u) for u in data["users"]}
