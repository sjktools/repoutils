"""Tests for `repoutils downstream bump`'s changes to actions, Markdown references and the justfile."""

import subprocess
from pathlib import Path
from typing import NoReturn

import pytest

from repoutils import downstream_actions, downstream_pins
from repoutils.commands import check_justfile, downstream
from repoutils.justfile_standard import SETUP
from tests.downstream_support import (
    ACTIONS_LOCK,
    ACTIONS_LOCK_TEXT,
    BRANCH,
    COMMIT,
    DEV,
    DOWNSTREAM,
    MOVED,
    PR_ARGS,
    UPSTREAM,
    WORKFLOW,
    Fakes,
    git,
    lock_text,
    make_upstream,
    with_actions,
)


@pytest.fixture
def upstream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The upstream's checkout, from ``make_upstream``."""
    return make_upstream(tmp_path, monkeypatch)


def test_bump_moves_the_upstreams_actions(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = with_actions(upstream / "down")
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 0
    assert capsys.readouterr().out.endswith(
        "Bumped pkg from 0.3.0 to 0.4.0 in pyproject.toml, uv.lock, .github/workflows/ci.yml, "
        ".github/workflows/actions.lock\n"
    )
    assert (down / ".github/workflows/ci.yml").read_text() == MOVED
    assert fakes.actions_locked == [Path("down")]
    assert fakes.verified == []


def test_bump_only_the_actions(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (upstream / "down/pyproject.toml").write_text(DOWNSTREAM.replace("0.3.0", "0.4.0"))
    (upstream / "down/uv.lock").write_text(lock_text("0.4.0"))
    down = with_actions(upstream / "down", WORKFLOW.replace("a@v0.3.0", "a@v0.4.0"))
    fakes = Fakes(monkeypatch)
    (upstream / "new.lock").write_text(lock_text("0.4.0"))
    (upstream / "actions.lock").write_text("regenerated\n")
    args = ["bump", "--version", "0.4.0", "--directory", "down", "--pr", "--repo", "d/down"]
    args += ["--lock-file", "new.lock", "--actions-lock-file", "actions.lock"]
    assert downstream.run(args) == 0
    assert capsys.readouterr().out.endswith(
        "Bumped pkg's actions from v0.3.0 to v0.4.0 in .github/workflows/ci.yml, .github/workflows/actions.lock\n"
        "Opened https://github.com/d/down/pull/5\n"
    )
    assert fakes.actions_locked == []
    assert fakes.verified == [Path("down")]
    assert fakes.created[0]["body"].startswith(
        "<!-- up-downstream-pkg -->\n"
        "Bumps the actions of [pkg](https://pypi.org/project/pkg/0.4.0/) from v0.3.0 to v0.4.0, "
        "which [u/up](https://github.com/u/up) released.\n\n"
        "- `.github/workflows/ci.yml`: `u/up/.github/actions/b@v0.3.0` to `@v0.4.0`\n\n"
    )
    assert git(down, "log", "-1", "--format=%B", f"origin/{BRANCH}").startswith(
        "Bump pkg to 0.4.0\n\nBumps pkg's actions from v0.3.0 to v0.4.0.\n\n"
    )
    assert git(down, "diff", "--name-only", "main", f"origin/{BRANCH}").splitlines() == [
        ".github/workflows/actions.lock",
        ".github/workflows/ci.yml",
    ]
    assert git(down, "show", f"origin/{BRANCH}:.github/workflows/actions.lock") == "regenerated"
    assert git(down, "show", f"origin/{BRANCH}:.github/workflows/ci.yml") + "\n" == MOVED


def test_bump_pr_takes_the_actions_lock(upstream: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    down = with_actions(upstream / "down")
    fakes = Fakes(monkeypatch)
    (upstream / "new.lock").write_text(lock_text("0.4.0"))
    (upstream / "actions.lock").write_text("regenerated\n")
    args = ["bump", "--version", "0.4.0", "--directory", "down", "--pr", "--repo", "d/down"]
    args += ["--lock-file", "new.lock", "--actions-lock-file", "actions.lock"]
    assert downstream.run(args) == 0
    body = fakes.created[0]["body"]
    # Each action once, though two steps use a.
    assert (
        "- `dependency-groups.pkg`: `pkg>=0.3.0` to `pkg>=0.4.0`\n"
        "- `.github/workflows/ci.yml`: `u/up/.github/actions/a@v0.3.0` to `@v0.4.0`\n"
        "- `.github/workflows/ci.yml`: `u/up/.github/actions/b@v0.3.0` to `@v0.4.0`\n\n"
    ) in body
    assert git(down, "diff", "--name-only", "main", f"origin/{BRANCH}").splitlines() == [
        ".github/workflows/actions.lock",
        ".github/workflows/ci.yml",
        "pyproject.toml",
        "uv.lock",
    ]


def test_bump_nothing_to_do_with_actions(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (upstream / "down/pyproject.toml").write_text(DOWNSTREAM.replace("0.3.0", "0.4.0"))
    with_actions(upstream / "down", MOVED)
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 0
    assert capsys.readouterr().out == (
        "down/pyproject.toml already pins pkg 0.4.0, and uses u/up's actions at v0.4.0, so there's nothing to bump\n"
    )
    assert fakes.checked == []


def test_bump_refuses_an_actions_lock_file_without_an_actions_lock(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = with_actions(upstream / "down")
    (down / ACTIONS_LOCK).unlink()
    Fakes(monkeypatch)
    (upstream / "actions.lock").write_text("regenerated\n")
    args = ["bump", "--version", "0.4.0", "--directory", "down", "--actions-lock-file", "actions.lock"]
    assert downstream.run(args) == 1
    assert capsys.readouterr().err == "There's no down/.github/workflows/actions.lock for actions.lock to replace\n"


def test_bump_refuses_a_workflow_the_lock_changed(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = with_actions(upstream / "down")
    fakes = Fakes(monkeypatch)

    def lock(root: Path, package: str, version: str) -> bool:
        with (root / ".github/workflows/ci.yml").open("a") as f:
            f.write("# built\n")
        return fakes.lock(root, package, version)

    monkeypatch.setattr(downstream_pins, "lock", lock)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert capsys.readouterr().err == (
        "down/.github/workflows/ci.yml changed while uv lock ran, so the bump stops here\n"
    )
    assert not git(down, "status", "--porcelain")


def test_bump_refuses_an_actions_lock_the_lock_changed(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The actions are already at the release's tag, so only the pins move.
    down = with_actions(upstream / "down", MOVED)
    fakes = Fakes(monkeypatch)

    def lock(root: Path, package: str, version: str) -> bool:
        with (root / ACTIONS_LOCK).open("a") as f:
            f.write("# built\n")
        return fakes.lock(root, package, version)

    monkeypatch.setattr(downstream_pins, "lock", lock)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert capsys.readouterr().err == (
        "down/.github/workflows/actions.lock changed while uv lock ran, so the bump stops here\n"
    )
    assert not git(down, "status", "--porcelain")


def test_bump_puts_files_back_if_verifying_fails(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = with_actions(upstream / "down")
    Fakes(monkeypatch)

    def verify(root: Path) -> NoReturn:
        raise subprocess.CalledProcessError(1, ["gh", "actions-lock", "--verify"], stderr="stale\n")

    monkeypatch.setattr(downstream_actions, "verify", verify)
    (upstream / "actions.lock").write_text("tampered\n")
    args = ["bump", "--version", "0.4.0", "--directory", "down", "--actions-lock-file", "actions.lock"]
    assert downstream.run(args) == 1
    assert capsys.readouterr().err == "gh actions-lock --verify failed:\nstale\n\n"
    assert not git(down, "status", "--porcelain")


def test_bump_refuses_an_action_at_a_branch(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with_actions(upstream / "down", WORKFLOW.replace("b@v0.3.0", "b@main"))
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert "ci.yml:7 uses u/up/.github/actions/b@main, which bump can't move" in capsys.readouterr().err
    assert fakes.checked == []


def test_bump_refuses_an_actions_lock_file_that_moves_another_action(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = with_actions(upstream / "down")
    (down / ACTIONS_LOCK).write_text("dependencies:\n    'v/w@main':\n        commit: 'sha1-new'\n")
    git(down, "commit", "--quiet", "--all", "--message", "lock")
    fakes = Fakes(monkeypatch)
    (upstream / "actions.lock").write_text("dependencies:\n    'v/w@main':\n        commit: 'sha1-old'\n")
    args = ["bump", "--version", "0.4.0", "--directory", "down", "--actions-lock-file", "actions.lock"]
    assert downstream.run(args) == 1
    assert "actions.lock locks v/w@main at another commit than .github/workflows/actions.lock does" in (
        capsys.readouterr().err
    )
    assert fakes.verified == []
    assert not git(down, "status", "--porcelain")


@pytest.mark.parametrize("given", [True, False])
# The workflow that bump moves, and one it doesn't.
@pytest.mark.parametrize("edited", ["ci.yml", "other.yml"])
def test_bump_refuses_a_workflow_gh_actions_lock_changed(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], given: bool, edited: str
) -> None:
    down = with_actions(upstream / "down")
    (down / ".github/workflows/other.yml").write_text("jobs: {}\n")
    git(down, "add", "--all")
    git(down, "commit", "--quiet", "--message", "other")
    fakes = Fakes(monkeypatch)

    def edit(root: Path) -> None:
        with (root / ".github/workflows" / edited).open("a") as f:
            f.write("# edited\n")

    def actions_lock(root: Path) -> bool:
        edit(root)
        return fakes.actions_lock(root)

    monkeypatch.setattr(downstream_actions, "lock", actions_lock)
    monkeypatch.setattr(downstream_actions, "verify", edit)
    (upstream / "actions.lock").write_text(ACTIONS_LOCK_TEXT)
    args = ["bump", "--version", "0.4.0", "--directory", "down"]
    args += ["--actions-lock-file", "actions.lock"] if given else []
    assert downstream.run(args) == 1
    command = "gh actions-lock --verify" if given else "gh actions-lock"
    assert (
        capsys.readouterr().err
        == f"down/.github/workflows/{edited} changed while {command} ran, so the bump stops here\n"
    )
    assert not git(down, "status", "--porcelain")


def test_bump_pr_updates_markdown_action_references(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    with_actions(down)
    (down / "README.md").write_text(
        "Use `u/up/.github/actions/a@v0.3.0` and `u/up/.github/actions/a@v0.3.0`.\n"
        "Also `u/up/.github/actions/b@v0.3.0`.\n"
        "Already `u/up/.github/actions/c@v0.4.0`.\n",
        encoding="utf-8",
    )
    git(down, "add", "README.md")
    git(down, "commit", "--quiet", "--message", "docs")
    fakes = Fakes(monkeypatch)
    assert downstream.run(PR_ARGS) == 0
    out = capsys.readouterr().out
    assert "README.md" in out
    assert git(down, "show", f"{BRANCH}:README.md") == (
        "Use `u/up/.github/actions/a@v0.4.0` and `u/up/.github/actions/a@v0.4.0`.\n"
        "Also `u/up/.github/actions/b@v0.4.0`.\n"
        "Already `u/up/.github/actions/c@v0.4.0`."
    )
    body = str(fakes.created[0]["body"])
    assert body.count("- `README.md`: `u/up/.github/actions/a@v0.3.0` to `@v0.4.0`") == 1
    assert "- `README.md`: `u/up/.github/actions/b@v0.3.0` to `@v0.4.0`" in body
    assert "actions/c@" not in body


def test_bump_pr_when_only_markdown_action_references_are_stale(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    (down / "pyproject.toml").write_text(DOWNSTREAM.replace("0.3.0", "0.4.0"), encoding="utf-8")
    (down / "uv.lock").write_text(lock_text("0.4.0"), encoding="utf-8")
    (down / "README.md").write_text("Use `u/up/.github/actions/a@v0.3.0`.\n", encoding="utf-8")
    git(down, "add", "--all")
    git(down, "commit", "--quiet", "--message", "pins current")
    fakes = Fakes(monkeypatch)
    (upstream / "new.lock").write_text(lock_text("0.4.0"), encoding="utf-8")
    assert downstream.run([*PR_ARGS, "--lock-file", "new.lock"]) == 0
    out = capsys.readouterr().out
    assert "Bumped pkg's actions from v0.3.0 to v0.4.0 in README.md" in out
    assert git(down, "show", f"{BRANCH}:README.md") == "Use `u/up/.github/actions/a@v0.4.0`."
    body = str(fakes.created[0]["body"])
    assert "Bumps the actions of [pkg]" in body
    assert "- `README.md`: `u/up/.github/actions/a@v0.3.0` to `@v0.4.0`" in body


@pytest.mark.parametrize("name", ["café.md", " leading space.md"])
def test_bump_pr_updates_a_markdown_file_with_an_unusual_name(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    # Git quotes a name that isn't ASCII unless asked for NUL-separated output,
    # and stripping the output would change a name that starts with a space.
    down = upstream / "down"
    (down / name).write_text("Use `u/up/.github/actions/a@v0.3.0`.\n", encoding="utf-8")
    git(down, "add", name)
    git(down, "commit", "--quiet", "--message", "docs")
    Fakes(monkeypatch)
    assert downstream.run(PR_ARGS) == 0
    assert git(down, "show", f"{BRANCH}:{name}") == "Use `u/up/.github/actions/a@v0.4.0`."


def test_bump_refuses_to_lower_markdown_action_reference(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    (down / "README.md").write_text("Use `u/up/.github/actions/a@v0.5.0`.\n", encoding="utf-8")
    git(down, "add", "README.md")
    git(down, "commit", "--quiet", "--message", "newer doc ref")
    Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert "newer than 0.4.0, and bump never lowers a ref" in capsys.readouterr().err


def test_bump_dev_leaves_markdown_action_references_untouched(upstream: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    down = upstream / "down"
    with_actions(down)
    readme = "Use `u/up/.github/actions/a@v0.3.0`.\n"
    (down / "README.md").write_text(readme, encoding="utf-8")
    git(down, "add", "README.md")
    git(down, "commit", "--quiet", "--message", "docs")
    Fakes(monkeypatch)
    assert (
        downstream.run(
            ["bump", "--version", DEV, "--commit", COMMIT, "--directory", "down", "--pr", "--repo", "d/down"]
        )
        == 0
    )
    assert (down / "README.md").read_text(encoding="utf-8") == readme


def test_bump_rolls_back_markdown_files_on_failure(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = upstream / "down"
    readme = "Use `u/up/.github/actions/a@v0.3.0`.\n"
    (down / "README.md").write_text(readme, encoding="utf-8")
    git(down, "add", "README.md")
    git(down, "commit", "--quiet", "--message", "docs")
    Fakes(monkeypatch)

    def failing_lock(*_args: object, **_kwargs: object) -> NoReturn:
        raise RuntimeError("lock failed")

    monkeypatch.setattr(downstream_pins, "lock", failing_lock)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert "lock failed" in capsys.readouterr().err
    assert (down / "README.md").read_text(encoding="utf-8") == readme


def _repoutils_downstream(upstream: Path, justfile_text: str) -> Path:
    """Configure upstream and downstream for bumping repoutils, committing justfile_text."""
    (upstream / "pyproject.toml").write_text(UPSTREAM.replace('"pkg"', '"repoutils"'), encoding="utf-8")
    down = upstream / "down"
    (down / "pyproject.toml").write_text(DOWNSTREAM.replace("pkg", "repoutils"), encoding="utf-8")
    (down / "uv.lock").write_text(lock_text("0.3.0").replace('"pkg"', '"repoutils"'), encoding="utf-8")
    (down / "justfile").write_text(justfile_text, encoding="utf-8")
    (down / ".git-blame-ignore-revs").write_text("", encoding="utf-8")
    git(down, "add", "--all")
    git(down, "commit", "--quiet", "--message", "repoutils downstream")
    return down


def _outdated_justfile() -> str:
    render = check_justfile.Settings(omit=frozenset({"pins-fix"}))
    parts = ['repoutils := "uv run repoutils"\n', SETUP]
    for recipe in render.standard():
        if recipe.name == "actions-lock":
            parts.append("# Lock actions\nactions-lock:\n    gh actions-lock\n")
        else:
            parts.append(render.text(recipe))
    return "\n".join(part.rstrip("\n") for part in parts) + "\n"


def test_bump_pr_updates_justfile_for_repoutils(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = _repoutils_downstream(upstream, _outdated_justfile())
    fakes = Fakes(monkeypatch)
    assert downstream.run(PR_ARGS) == 0
    assert "justfile" in capsys.readouterr().out
    committed = git(down, "show", "downstream/repoutils-0.4.0:justfile")
    assert "pins-fix:" in committed
    assert "uv run repoutils actions-lock" in committed
    body = str(fakes.created[0]["body"])
    assert "- `justfile`: add `pins-fix` recipe" in body
    assert "- `justfile`: add `pins-fix` to `fix`" in body
    assert "- `justfile`: update `actions-lock` recipe" in body
    assert "AGENTS.md" in body
    assert "couldn't be fixed automatically" not in body


def test_bump_pr_dev_updates_justfile_for_repoutils(upstream: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    down = _repoutils_downstream(upstream, _outdated_justfile())
    fakes = Fakes(monkeypatch)
    assert (
        downstream.run(
            ["bump", "--version", DEV, "--commit", COMMIT, "--directory", "down", "--pr", "--repo", "d/down"]
        )
        == 0
    )
    committed = git(down, "show", f"downstream-test/repoutils-{DEV}:justfile")
    assert "pins-fix:" in committed
    body = str(fakes.created[0]["body"])
    assert "- `justfile`: add `pins-fix` recipe" in body


def test_bump_pr_reports_unfixable_justfile_problems_in_body(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = _outdated_justfile().replace(
        "actions-lock:\n    gh actions-lock\n",
        "actions-lock:\n    gh actions-lock --custom\n",
    )
    down = _repoutils_downstream(upstream, original)
    fakes = Fakes(monkeypatch)
    assert downstream.run(PR_ARGS) == 0
    assert "Left in the justfile: `actions-lock` doesn't run `repoutils actions-lock`." in capsys.readouterr().err
    committed = git(down, "show", "downstream/repoutils-0.4.0:justfile")
    assert "gh actions-lock --custom" in committed
    body = str(fakes.created[0]["body"])
    assert "couldn't be fixed automatically" in body
    assert "`actions-lock` doesn't run `repoutils actions-lock`." in body


def test_bump_rolls_back_justfile_on_failure(
    upstream: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = _outdated_justfile()
    down = _repoutils_downstream(upstream, original)
    Fakes(monkeypatch)

    def failing_lock(*_args: object, **_kwargs: object) -> NoReturn:
        raise RuntimeError("lock failed")

    monkeypatch.setattr(downstream_pins, "lock", failing_lock)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert "lock failed" in capsys.readouterr().err
    assert (down / "justfile").read_text(encoding="utf-8") == original


def test_bump_never_writes_through_a_symlinked_justfile(
    upstream: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    down = _repoutils_downstream(upstream, _outdated_justfile())
    outside = tmp_path / "outside.just"
    outside.write_text(_outdated_justfile(), encoding="utf-8")
    (down / "justfile").unlink()
    (down / "justfile").symlink_to(outside)
    Fakes(monkeypatch)
    written: list[Path] = []
    real_write_bytes = Path.write_bytes

    def write_bytes(path: Path, data: bytes) -> int:
        written.append(path)
        return real_write_bytes(path, data)

    def failing_lock(*_args: object, **_kwargs: object) -> NoReturn:
        raise RuntimeError("lock failed")

    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    monkeypatch.setattr(downstream_pins, "lock", failing_lock)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert "lock failed" in capsys.readouterr().err
    assert outside.resolve() not in {path.resolve() for path in written}


def test_bump_does_not_touch_justfile_for_non_repoutils_package(
    upstream: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = _outdated_justfile()
    down = upstream / "down"
    (down / "justfile").write_text(original, encoding="utf-8")
    (down / ".git-blame-ignore-revs").write_text("", encoding="utf-8")
    git(down, "add", "--all")
    git(down, "commit", "--quiet", "--message", "justfile")
    fakes = Fakes(monkeypatch)
    assert downstream.run(PR_ARGS) == 0
    assert (down / "justfile").read_text(encoding="utf-8") == original
    body = str(fakes.created[0]["body"])
    assert "justfile" not in body
