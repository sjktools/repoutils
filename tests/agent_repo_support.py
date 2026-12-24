"""A Git helper and a seeded origin repository that the tests of `implement-issue` and `review-pr` share."""

import subprocess
from pathlib import Path

import pytest

from repoutils.checkout import git_env


def git(root: Path, *args: str) -> str:
    """Run git in ``root`` and return its stripped output."""
    return subprocess.run(
        ["git", *args], cwd=root, env=git_env(), check=True, capture_output=True, text=True
    ).stdout.strip()


def seed_origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, message: str) -> tuple[Path, Path]:
    """Set the token and Git identity, and create a bare repository on main and a
    seed repository with one commit, ``message``, not yet pushed to it.
    Returns ``(bare_path, seed_path)``."""
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    for name in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{name}_NAME", "a")
        monkeypatch.setenv(f"{name}_EMAIL", "a@b")
    bare = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", str(bare))
    seed.mkdir()
    git(seed, "init", "--quiet", "--initial-branch=main")
    (seed / "app.py").write_text("x = 1\n")
    (seed / "justfile").write_text("set minimum-version := '1.58.0'\n")
    (seed / "uv.lock").write_text("")
    (seed / "pyproject.toml").write_text('[dependency-groups]\ndev = ["pytest"]\n')
    git(seed, "add", "--all")
    git(seed, "commit", "--quiet", "--message", message)
    return bare, seed
