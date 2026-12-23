import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from repoutils import autofix_merge
from repoutils.checkout import git_env
from tests.test_requirements_min_versions import _lock

ACTIONS_LOCK = ".github/workflows/actions.lock"


class Repo:
    """A real Git repository in a temp directory for testing autofix_merge."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")

    def git(self, *args: str, check: bool = True) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.root,
            env=git_env(),
            capture_output=True,
            text=True,
            check=check,
        )
        return result.stdout.strip()

    def write(self, rel: str, content: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def merge_in_progress(self) -> bool:
        return (self.root / ".git" / "MERGE_HEAD").exists()

    def status(self) -> str:
        return self.git("status", "--porcelain")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    repository = Repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    return repository


def _mock_uv_lock(
    monkeypatch: pytest.MonkeyPatch,
    *,
    expected_before: str | None = None,
    write_after: str | None = None,
    fail: bool = False,
) -> list[list[str]]:
    """Intercept `uv lock` calls while letting real `git` calls run."""
    real_run = subprocess.run
    uv_calls: list[list[str]] = []

    def fake_run(args: list[str], *pos: Any, **kwargs: Any) -> Any:
        if args and args[0] == "uv":
            uv_calls.append(list(args))
            if expected_before is not None:
                assert Path("uv.lock").read_text(encoding="utf-8") == expected_before
            if fail:
                raise subprocess.CalledProcessError(1, args, stderr="uv lock failed")
            if write_after is not None:
                Path("uv.lock").write_text(write_after, encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        return real_run(args, *pos, **kwargs)

    monkeypatch.setattr("repoutils.autofix_merge.subprocess.run", fake_run)
    return uv_calls


def test_clean_fast_forward_merge(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.write("a.txt", "1\n")
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.git("checkout", "-q", "main")
    repo.write("b.txt", "2\n")
    main_head = repo.commit("on main")
    repo.git("checkout", "-q", "topic")

    uv_calls = _mock_uv_lock(monkeypatch)
    autofix_merge.merge("main")
    assert repo.git("rev-parse", "HEAD") == main_head
    assert uv_calls == []


def test_clean_three_way_merge(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.write("a.txt", "1\n")
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.write("t.txt", "topic\n")
    repo.commit("on topic")
    repo.git("checkout", "-q", "main")
    repo.write("m.txt", "main\n")
    repo.commit("on main")
    repo.git("checkout", "-q", "topic")

    uv_calls = _mock_uv_lock(monkeypatch)
    autofix_merge.merge("main")
    assert (repo.root / "t.txt").read_text() == "topic\n"
    assert (repo.root / "m.txt").read_text() == "main\n"
    assert not repo.merge_in_progress()
    assert repo.status() == ""
    assert uv_calls == []


def test_resolves_actions_lock_conflict_with_base_copy(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.write(ACTIONS_LOCK, "ancestor\n")
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.write(ACTIONS_LOCK, "topic\n")
    repo.commit("topic actions")
    repo.git("checkout", "-q", "main")
    repo.write(ACTIONS_LOCK, "base\n")
    repo.commit("base actions")
    repo.git("checkout", "-q", "topic")

    uv_calls = _mock_uv_lock(monkeypatch)
    autofix_merge.merge("main")
    assert (repo.root / ACTIONS_LOCK).read_text() == "base\n"
    assert not repo.merge_in_progress()
    assert repo.status() == ""
    assert uv_calls == []


def test_resolves_uv_lock_conflict_replaying_branch_upgrades(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    ancestor = _lock(("certifi", "1.0"), ("click", "8.0"), ("shared", "1.0"))
    base = _lock(("certifi", "1.0"), ("click", "8.1"), ("shared", "2.0"))
    topic = _lock(
        ("certifi", "2.0"),
        ("click", "8.0"),
        ("new", "1.0"),
        ("shared", "2.0"),
        ("six", "1.0"),
        ("six", "2.0"),
    )
    relocked = _lock(
        ("certifi", "2.0"),
        ("click", "8.1"),
        ("new", "1.0"),
        ("shared", "2.0"),
        ("six", "1.0"),
        ("six", "2.0"),
    )

    repo.write("uv.lock", ancestor)
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.write("uv.lock", topic)
    repo.commit("topic lock")
    repo.git("checkout", "-q", "main")
    repo.write("uv.lock", base)
    repo.commit("base lock")
    repo.git("checkout", "-q", "topic")

    uv_calls = _mock_uv_lock(monkeypatch, expected_before=base, write_after=relocked)
    autofix_merge.merge("main")
    assert uv_calls == [
        ["uv", "lock", "--upgrade-package", "certifi==2.0", "--upgrade-package", "new==1.0", "--upgrade-package", "six"]
    ]
    assert (repo.root / "uv.lock").read_text() == relocked
    assert not repo.merge_in_progress()
    assert repo.status() == ""


def test_resolves_both_lock_files_together(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    # Different header revisions ensure uv.lock conflicts textually even though each branch upgrades another package.
    ancestor = "revision = 1\n" + _lock(("certifi", "1.0"), ("click", "8.0"))
    base = "revision = 2\n" + _lock(("certifi", "1.0"), ("click", "8.1"))
    topic = "revision = 3\n" + _lock(("certifi", "2.0"), ("click", "8.0"))
    relocked = "revision = 2\n" + _lock(("certifi", "2.0"), ("click", "8.1"))

    repo.write("uv.lock", ancestor)
    repo.write(ACTIONS_LOCK, "ancestor\n")
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.write("uv.lock", topic)
    repo.write(ACTIONS_LOCK, "topic\n")
    repo.commit("topic")
    repo.git("checkout", "-q", "main")
    repo.write("uv.lock", base)
    repo.write(ACTIONS_LOCK, "base\n")
    repo.commit("base")
    repo.git("checkout", "-q", "topic")

    uv_calls = _mock_uv_lock(monkeypatch, expected_before=base, write_after=relocked)
    autofix_merge.merge("main")
    assert uv_calls == [["uv", "lock", "--upgrade-package", "certifi==2.0"]]
    assert (repo.root / "uv.lock").read_text() == relocked
    assert (repo.root / ACTIONS_LOCK).read_text() == "base\n"
    assert not repo.merge_in_progress()
    assert repo.status() == ""


def test_resolves_add_add_uv_lock_conflict(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    base = _lock(("click", "8.1"))
    topic = _lock(("certifi", "2.0"))
    relocked = _lock(("certifi", "2.0"), ("click", "8.1"))

    repo.write("a.txt", "1\n")
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.write("uv.lock", topic)
    repo.commit("topic")
    repo.git("checkout", "-q", "main")
    repo.write("uv.lock", base)
    repo.commit("base")
    repo.git("checkout", "-q", "topic")

    uv_calls = _mock_uv_lock(monkeypatch, expected_before=base, write_after=relocked)
    autofix_merge.merge("main")
    assert uv_calls == [["uv", "lock", "--upgrade-package", "certifi==2.0"]]
    assert (repo.root / "uv.lock").read_text() == relocked
    assert repo.status() == ""


PYPROJECT = """\
[project]
name = "demo"

[dependency-groups]
dev = [
    "mypy>=2.4.1",
    "pyright>=1.1.414",
]
"""


def _branches(repo: Repo, ancestor: dict[str, str], topic: dict[str, str], base: dict[str, str]) -> str:
    """Commit ancestor on main, topic on a topic branch and base on main; return topic's head."""
    for rel, content in ancestor.items():
        repo.write(rel, content)
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    for rel, content in topic.items():
        repo.write(rel, content)
    topic_head = repo.commit("topic")
    repo.git("checkout", "-q", "main")
    for rel, content in base.items():
        repo.write(rel, content)
    repo.commit("base")
    repo.git("checkout", "-q", "topic")
    return topic_head


def test_resolves_adjacent_pyproject_bumps_before_relocking(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    topic_pyproject = PYPROJECT.replace("mypy>=2.4.1", "mypy>=2.5.0")
    base_pyproject = PYPROJECT.replace("pyright>=1.1.414", "pyright>=1.1.420")
    merged = topic_pyproject.replace("pyright>=1.1.414", "pyright>=1.1.420")
    ancestor_lock = "revision = 1\n" + _lock(("mypy", "2.4.1"), ("pyright", "1.1.414"))
    topic_lock = "revision = 2\n" + _lock(("mypy", "2.5.0"), ("pyright", "1.1.414"))
    base_lock = "revision = 3\n" + _lock(("mypy", "2.4.1"), ("pyright", "1.1.420"))
    relocked = "revision = 3\n" + _lock(("mypy", "2.5.0"), ("pyright", "1.1.420"))
    _branches(
        repo,
        {"pyproject.toml": PYPROJECT, "uv.lock": ancestor_lock},
        {"pyproject.toml": topic_pyproject, "uv.lock": topic_lock},
        {"pyproject.toml": base_pyproject, "uv.lock": base_lock},
    )

    real_run = subprocess.run
    seen: list[str] = []

    def fake_run(args: list[str], *pos: Any, **kwargs: Any) -> Any:
        if args and args[0] == "uv":
            seen.append(Path("pyproject.toml").read_text(encoding="utf-8"))
            Path("uv.lock").write_text(relocked, encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        return real_run(args, *pos, **kwargs)

    monkeypatch.setattr("repoutils.autofix_merge.subprocess.run", fake_run)
    autofix_merge.merge("main")
    assert seen == [merged]
    assert (repo.root / "pyproject.toml").read_text() == merged
    assert (repo.root / "uv.lock").read_text() == relocked
    assert not repo.merge_in_progress()
    assert repo.status() == ""


def test_aborts_on_unmergeable_pyproject_conflict(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    topic_head = _branches(
        repo,
        {"pyproject.toml": PYPROJECT},
        {"pyproject.toml": PYPROJECT.replace("mypy>=2.4.1", "mypy>=2.5.0")},
        {"pyproject.toml": PYPROJECT.replace("mypy>=2.4.1", "mypy>=2.6.0")},
    )
    uv_calls = _mock_uv_lock(monkeypatch)
    with pytest.raises(RuntimeError, match=r"cannot resolve pyproject.toml conflict: both sides changed .*mypy"):
        autofix_merge.merge("main")
    assert uv_calls == []
    assert not repo.merge_in_progress()
    assert repo.status() == ""
    assert repo.git("rev-parse", "HEAD") == topic_head


def test_aborts_on_add_add_pyproject_conflict(repo: Repo) -> None:
    topic_head = _branches(
        repo,
        {"a.txt": "1\n"},
        {"pyproject.toml": PYPROJECT.replace("mypy>=2.4.1", "mypy>=2.5.0")},
        {"pyproject.toml": PYPROJECT},
    )
    with pytest.raises(RuntimeError, match="both branches added it"):
        autofix_merge.merge("main")
    assert not repo.merge_in_progress()
    assert repo.git("rev-parse", "HEAD") == topic_head


def test_pyproject_conflict_refused_unless_allowed(repo: Repo) -> None:
    _branches(
        repo,
        {"pyproject.toml": PYPROJECT},
        {"pyproject.toml": PYPROJECT.replace("mypy>=2.4.1", "mypy>=2.5.0")},
        {"pyproject.toml": PYPROJECT.replace("pyright>=1.1.414", "pyright>=1.1.420")},
    )
    with pytest.raises(RuntimeError, match=re.escape("outside the allowed paths: pyproject.toml")):
        autofix_merge.merge("main", allow_conflict_paths=["uv.lock"])
    assert not repo.merge_in_progress()


def test_aborts_on_disallowed_conflict(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.write("a.txt", "ancestor\n")
    repo.write("uv.lock", _lock(("certifi", "1.0")))
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.write("a.txt", "topic\n")
    repo.write("uv.lock", _lock(("certifi", "2.0")))
    topic_head = repo.commit("topic")
    repo.git("checkout", "-q", "main")
    repo.write("a.txt", "base\n")
    repo.write("uv.lock", _lock(("click", "8.0")))
    repo.commit("base")
    repo.git("checkout", "-q", "topic")

    uv_calls = _mock_uv_lock(monkeypatch)
    with pytest.raises(RuntimeError, match=re.escape("a.txt")):
        autofix_merge.merge("main")
    assert uv_calls == []
    assert not repo.merge_in_progress()
    assert repo.status() == ""
    assert repo.git("rev-parse", "HEAD") == topic_head


def test_custom_allow_conflict_paths_rejects_omitted_lock(repo: Repo) -> None:
    repo.write(ACTIONS_LOCK, "ancestor\n")
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.write(ACTIONS_LOCK, "topic\n")
    repo.commit("topic")
    repo.git("checkout", "-q", "main")
    repo.write(ACTIONS_LOCK, "base\n")
    repo.commit("base")
    repo.git("checkout", "-q", "topic")

    with pytest.raises(RuntimeError, match=ACTIONS_LOCK):
        autofix_merge.merge("main", allow_conflict_paths=["uv.lock"])
    assert not repo.merge_in_progress()
    assert repo.status() == ""


def test_refuses_unsupported_or_empty_allow_conflict_path(repo: Repo) -> None:
    with pytest.raises(ValueError, match="empty"):
        autofix_merge.merge("main", allow_conflict_paths=[""])
    with pytest.raises(ValueError, match="unsupported"):
        autofix_merge.merge("main", allow_conflict_paths=["other.lock"])


def test_aborts_on_modify_delete_conflict(repo: Repo) -> None:
    repo.write(ACTIONS_LOCK, "ancestor\n")
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    (repo.root / ACTIONS_LOCK).unlink()
    repo.commit("delete actions lock")
    repo.git("checkout", "-q", "main")
    repo.write(ACTIONS_LOCK, "base\n")
    repo.commit("modify actions lock")
    repo.git("checkout", "-q", "topic")

    with pytest.raises(RuntimeError, match="modify/delete"):
        autofix_merge.merge("main")
    assert not repo.merge_in_progress()
    assert repo.status() == ""


def test_aborts_on_symlink_conflict(repo: Repo) -> None:
    repo.write("a.txt", "1\n")
    (repo.root / "uv.lock").symlink_to("a.txt")
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    (repo.root / "uv.lock").unlink()
    (repo.root / "uv.lock").symlink_to("topic.txt")
    repo.commit("topic symlink")
    repo.git("checkout", "-q", "main")
    (repo.root / "uv.lock").unlink()
    (repo.root / "uv.lock").symlink_to("main.txt")
    repo.commit("main symlink")
    repo.git("checkout", "-q", "topic")

    with pytest.raises(RuntimeError, match="non-regular-file"):
        autofix_merge.merge("main")
    assert not repo.merge_in_progress()
    assert repo.status() == ""


def test_aborts_on_divergent_same_package_upgrade(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.write("uv.lock", _lock(("certifi", "1.0")))
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.write("uv.lock", _lock(("certifi", "2.0")))
    repo.commit("topic")
    repo.git("checkout", "-q", "main")
    repo.write("uv.lock", _lock(("certifi", "3.0")))
    repo.commit("base")
    repo.git("checkout", "-q", "topic")

    uv_calls = _mock_uv_lock(monkeypatch)
    with pytest.raises(RuntimeError, match="both branches changed certifi"):
        autofix_merge.merge("main")
    assert uv_calls == []
    assert not repo.merge_in_progress()
    assert repo.status() == ""


def test_aborts_when_uv_lock_fails(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.write("uv.lock", "revision = 1\n" + _lock(("certifi", "1.0"), ("click", "8.0")))
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.write("uv.lock", "revision = 3\n" + _lock(("certifi", "2.0"), ("click", "8.0")))
    repo.commit("topic")
    repo.git("checkout", "-q", "main")
    repo.write("uv.lock", "revision = 2\n" + _lock(("certifi", "1.0"), ("click", "8.1")))
    repo.commit("base")
    repo.git("checkout", "-q", "topic")

    _mock_uv_lock(monkeypatch, fail=True)
    with pytest.raises(subprocess.CalledProcessError):
        autofix_merge.merge("main")
    assert not repo.merge_in_progress()
    assert repo.status() == ""


@pytest.mark.parametrize(
    ("relocked", "moved"),
    [
        # uv settled on another version of the branch's upgrade.
        (_lock(("certifi", "1.5"), ("click", "8.1"), ("idna", "3.0")), "certifi"),
        # uv moved the base's upgrade back.
        (_lock(("certifi", "2.0"), ("click", "8.0"), ("idna", "3.0")), "click"),
    ],
)
def test_aborts_when_relock_moves_a_changed_package(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, relocked: str, moved: str
) -> None:
    repo.write("uv.lock", "revision = 1\n" + _lock(("certifi", "1.0"), ("click", "8.0"), ("idna", "3.0")))
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.write("uv.lock", "revision = 3\n" + _lock(("certifi", "2.0"), ("click", "8.0"), ("idna", "3.0")))
    topic_head = repo.commit("topic")
    repo.git("checkout", "-q", "main")
    repo.write("uv.lock", "revision = 2\n" + _lock(("certifi", "1.0"), ("click", "8.1"), ("idna", "3.0")))
    repo.commit("base")
    repo.git("checkout", "-q", "topic")

    _mock_uv_lock(monkeypatch, write_after=relocked)
    with pytest.raises(RuntimeError, match=rf"didn't keep the versions the branches chose for {moved}$"):
        autofix_merge.merge("main")
    assert not repo.merge_in_progress()
    assert repo.status() == ""
    assert repo.git("rev-parse", "HEAD") == topic_head


def test_aborts_when_a_clean_merge_fails_to_commit(repo: Repo) -> None:
    # A failing pre-merge-commit hook stops a clean merge with MERGE_HEAD set
    # and nothing unmerged, as a failing commit-msg hook or rerere.autoUpdate can.
    repo.write("a.txt", "1\n")
    repo.commit("init")
    repo.git("checkout", "-qb", "topic")
    repo.write("t.txt", "topic\n")
    topic_head = repo.commit("on topic")
    repo.git("checkout", "-q", "main")
    repo.write("m.txt", "main\n")
    repo.commit("on main")
    repo.git("checkout", "-q", "topic")
    hook = repo.root / ".git" / "hooks" / "pre-merge-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)

    with pytest.raises(RuntimeError, match="merge of main stopped with no unmerged paths"):
        autofix_merge.merge("main")
    assert not repo.merge_in_progress()
    assert repo.status() == ""
    assert repo.git("rev-parse", "HEAD") == topic_head


def test_git_failure_carries_its_stderr(repo: Repo) -> None:
    with pytest.raises(subprocess.CalledProcessError) as excinfo:
        autofix_merge._git_bytes("cat-file", "blob", "0" * 40)
    assert excinfo.value.stderr


def test_invalid_base_ref_fails_without_aborting(repo: Repo) -> None:
    repo.write("a.txt", "1\n")
    repo.commit("init")

    with pytest.raises(RuntimeError, match="git merge nope failed"):
        autofix_merge.merge("nope")
    assert not repo.merge_in_progress()
