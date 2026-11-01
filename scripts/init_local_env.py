"""Generate random local-stack secrets into .env.local without printing them.

Never overwrites an existing file; values are local demonstration credentials only.
"""

import secrets
import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / ".env.local"


def main() -> int:
    if TARGET.exists():
        print(f"{TARGET.name} already exists; leaving it unchanged.")
        return 0
    lines = [
        "# Local demonstration stack secrets (generated; do not commit).",
        "ELASTIC_STACK_VERSION=9.5.5",
        f"ELASTIC_PASSWORD={secrets.token_urlsafe(24)}",
        f"KIBANA_PASSWORD={secrets.token_urlsafe(24)}",
        f"KIBANA_ENCRYPTION_KEY={secrets.token_hex(32)}",
        "",
    ]
    TARGET.write_text("\n".join(lines))
    TARGET.chmod(0o600)
    print(f"Wrote {TARGET.name} (mode 600). Values were not printed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
