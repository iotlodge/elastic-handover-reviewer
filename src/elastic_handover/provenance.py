"""Run provenance (PROJECT.md §8): code revision, dependency lock and prompt fingerprints."""

from __future__ import annotations

import hashlib
import subprocess
from functools import lru_cache
from pathlib import Path

from elastic_handover.config import ROOT


def _sha_files(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in sorted(paths):
        h.update(str(p.relative_to(ROOT)).encode())
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


@lru_cache
def code_revision() -> str:
    """Git commit (with -dirty if the source tree differs) or a source-tree fingerprint."""
    tree = _sha_files(list((ROOT / "src").rglob("*.py")) + list((ROOT / "prompts").glob("*")))[:12]
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"],  # noqa: S607 - git from PATH, fixed arguments
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "src", "prompts"],  # noqa: S607
            cwd=ROOT,
            capture_output=True,
            text=True,
        ).stdout.strip()
        return f"{commit}{'-dirty+' + tree if dirty else ''}"
    except (subprocess.CalledProcessError, FileNotFoundError):
        return f"uncommitted+{tree}"


@lru_cache
def lock_fingerprint() -> str:
    return "sha256:" + hashlib.sha256((ROOT / "uv.lock").read_bytes()).hexdigest()


@lru_cache
def fixture_fingerprint(root: Path) -> str:
    files = [p for p in root.rglob("*") if p.is_file() and p.name != ".DS_Store"]
    h = hashlib.sha256()
    for p in sorted(files):
        h.update(str(p.relative_to(root)).encode())
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return "sha256:" + h.hexdigest()
