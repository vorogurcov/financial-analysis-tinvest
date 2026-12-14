"""Cheap project metadata attached to every run."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess


@dataclass(frozen=True)
class GitInfo:
    branch: str | None = None
    commit: str | None = None
    dirty: bool | None = None


def read_git_info(root: Path | str) -> GitInfo:
    """Return current branch/commit/dirty state, or empty values outside git."""
    path = str(root)
    branch = _git(path, "rev-parse", "--abbrev-ref", "HEAD")
    commit = _git(path, "rev-parse", "HEAD")
    status = _git(path, "status", "--porcelain", "--untracked-files=normal")
    dirty = bool(status) if status is not None else None
    return GitInfo(branch=branch or None, commit=commit or None, dirty=dirty)


def _git(cwd: str, *args: str) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "-C", cwd, *args],
            capture_output=True,
            check=False,
            text=True,
            timeout=2.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()
