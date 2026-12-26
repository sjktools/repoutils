"""Tests for `downstream bump`'s moves of pins at an upstream commit to a release that contains it."""

import email.message
import hashlib
import io
import json
import subprocess
import urllib.error
import zipfile
from pathlib import Path
from typing import Any

import pytest

from repoutils import downstream_actions, downstream_sources, pypi_provenance, upstream_history
from repoutils.commands import downstream
from tests.downstream_support import (
    BRANCH,
    DEV,
    DOWNSTREAM,
    SOURCE,
    WORKFLOW,
    Fakes,
    git,
    lock_text,
    make_upstream,
    with_actions,
)

GIT_SOURCE = '\n[tool.uv.sources]\npkg = {{ git = "https://github.com/U/Up.git", rev = "{rev}" }}\n'


@pytest.fixture
def upstream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The upstream's checkout, from ``make_upstream``, as a Git repository too."""
    root = make_upstream(tmp_path, monkeypatch)
    git(root, "init", "--quiet", "--initial-branch=main")
    git(root, "add", "pyproject.toml")
    return root


def commit(root: Path, message: str) -> str:
    """Commit to root's current branch, and return the commit."""
    git(root, "commit", "--quiet", "--allow-empty", "--message", message)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def history(upstream: Path) -> tuple[str, str]:
    """An ancestor of the tag v0.4.0, and a commit on a branch that the tag doesn't contain."""
    fix = commit(upstream, "fix")
    commit(upstream, "release")
    git(upstream, "tag", "v0.4.0")
    # For a bump from a dev version of 0.4.1.
    git(upstream, "tag", "v0.4.1")
    git(upstream, "switch", "--quiet", "--create", "side", fix)
    side = commit(upstream, "side")
    git(upstream, "switch", "--quiet", "main")
    return fix, side


def test_contains(upstream: Path, history: tuple[str, str]) -> None:
    fix, side = history
    assert upstream_history.contains(upstream, fix, "v0.4.0", "pin") == fix
    assert upstream_history.contains(upstream, fix[:7], "v0.4.0", "pin") == fix
    with pytest.raises(RuntimeError, match=r"^pin, which v0\.4\.0 doesn't contain, so bump it by hand$"):
        upstream_history.contains(upstream, side, "v0.4.0", "pin")
    with pytest.raises(RuntimeError, match=r"has no commit 0{40}, so it may be on a fork"):
        upstream_history.contains(upstream, "0" * 40, "v0.4.0", "pin")
    with pytest.raises(RuntimeError, match=r"has no tag v0\.5\.0: fetch the upstream's tags"):
        upstream_history.contains(upstream, fix, "v0.5.0", "pin")


def test_contains_refuses_a_ref_named_like_a_commit(upstream: Path, history: tuple[str, str]) -> None:
    fix, side = history
    # A branch named like an abbreviated hash of fix, at side.
    git(upstream, "branch", fix[:7], side)
    with pytest.raises(RuntimeError, match="has no commit"):
        upstream_history.contains(upstream, fix[:7], "v0.4.0", "pin")


def test_contains_needs_the_full_history(tmp_path: Path, upstream: Path, history: tuple[str, str]) -> None:
    fix, _ = history
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "--quiet", "--depth", "1", "--branch", "v0.4.0", upstream.as_uri(), str(shallow)], check=True
    )
    with pytest.raises(RuntimeError, match=r"is a shallow checkout: check out the upstream with its full history"):
        upstream_history.contains(shallow, fix, "v0.4.0", "pin")
    with pytest.raises(RuntimeError, match=r"^pin, and bump can't tell .* isn't a Git checkout: "):
        upstream_history.contains(tmp_path, fix, "v0.4.0", "pin")


def test_contains_reports_a_failed_check(
    upstream: Path, history: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fix, _ = history
    run = upstream_history._git

    def failing(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if args[0] == "merge-base":
            return subprocess.CompletedProcess(args, 128, "", "broken\n")
        return run(root, *args)

    monkeypatch.setattr(upstream_history, "_git", failing)
    with pytest.raises(RuntimeError, match=r"^pin, and checking whether v0\.4\.0 contains it failed: broken$"):
        upstream_history.contains(upstream, fix, "v0.4.0", "pin")


def test_bump_moves_actions_at_a_contained_commit(
    upstream: Path, history: tuple[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fix, _ = history
    down = with_actions(upstream / "down", WORKFLOW.replace("b@v0.3.0", f"b@{fix}"))
    fakes = Fakes(monkeypatch)
    (upstream / "new.lock").write_text(lock_text("0.4.0"))
    (upstream / "actions.lock").write_text("regenerated\n")
    args = ["bump", "--version", "0.4.0", "--directory", "down", "--pr", "--repo", "d/down"]
    args += ["--lock-file", "new.lock", "--actions-lock-file", "actions.lock"]
    assert downstream.run(args) == 0
    assert "Bumped pkg from 0.3.0 to 0.4.0 in pyproject.toml" in capsys.readouterr().out
    body = fakes.created[0]["body"]
    assert f"- `.github/workflows/ci.yml`: `u/up/.github/actions/b@{fix}` to `@v0.4.0`\n" in body
    moved = git(down, "show", f"origin/{BRANCH}:.github/workflows/ci.yml")
    assert "@v0.3.0" not in moved
    assert fix not in moved


def test_bump_moves_only_actions_at_a_contained_commit(
    upstream: Path, history: tuple[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fix, _ = history
    (upstream / "down/pyproject.toml").write_text(DOWNSTREAM.replace("0.3.0", "0.4.0"))
    with_actions(upstream / "down", WORKFLOW.replace("a@v0.3.0", "a@v0.4.0").replace("b@v0.3.0", f"b@{fix}"))
    Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 0
    # A commit sorts before the tags.
    assert f"Bumped pkg's actions from {fix} to v0.4.0 in uv.lock, .github/workflows/ci.yml" in capsys.readouterr().out


def test_bump_refuses_actions_at_a_commit_the_release_lacks(
    upstream: Path, history: tuple[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, side = history
    down = with_actions(upstream / "down", WORKFLOW.replace("b@v0.3.0", f"b@{side}"))
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert f"ci.yml:7 uses u/up/.github/actions/b@{side}, which v0.4.0 doesn't contain" in capsys.readouterr().err
    assert fakes.checked == []
    assert not git(down, "status", "--porcelain")


def test_a_dev_bump_still_refuses_actions_at_another_commit(upstream: Path, history: tuple[str, str]) -> None:
    fix, _ = history
    down = with_actions(upstream / "down", WORKFLOW.replace("b@v0.3.0", f"b@{fix}"))
    with pytest.raises(RuntimeError, match="isn't a release tag"):
        downstream_actions.stale(down, "u/up", DEV, "1" * 40, upstream_root=upstream)


def test_bump_removes_a_git_source_at_a_contained_commit(
    upstream: Path, history: tuple[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fix, _ = history
    down = upstream / "down"
    (down / "pyproject.toml").write_text(DOWNSTREAM + GIT_SOURCE.format(rev=fix[:10]))
    git(down, "commit", "--quiet", "--all", "--message", "git source")
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down", "--pr", "--repo", "d/down"]) == 0
    assert "Bumped pkg from 0.3.0 to 0.4.0 in pyproject.toml, uv.lock\n" in capsys.readouterr().out
    assert git(down, "show", f"origin/{BRANCH}:pyproject.toml") + "\n" == DOWNSTREAM.replace("0.3.0", "0.4.0")
    body = fakes.created[0]["body"]
    assert f"- `tool.uv.sources`: remove `pkg`'s Git source at `{fix[:10]}`, which `v0.4.0` contains\n" in body


def test_bump_only_removes_a_git_source(
    upstream: Path, history: tuple[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fix, _ = history
    down = upstream / "down"
    (down / "pyproject.toml").write_text(DOWNSTREAM.replace("0.3.0", "0.4.0") + GIT_SOURCE.format(rev=fix))
    git(down, "commit", "--quiet", "--all", "--message", "git source")
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down", "--pr", "--repo", "d/down"]) == 0
    assert "Bumped pkg's source to PyPI in pyproject.toml, uv.lock\n" in capsys.readouterr().out
    assert "Bumps the source of [pkg](https://pypi.org/project/pkg/0.4.0/) to PyPI, " in fakes.created[0]["body"]


@pytest.mark.parametrize(
    ("source", "error"),
    [
        ('{ git = "https://github.com/u/up", rev = "SIDE" }', "which v0.4.0 doesn't contain"),
        ('{ git = "https://github.com/fork/up", rev = "FIX" }', "removes only a Git source of u/up"),
        ('{ git = "https://github.com/u/up", branch = "main" }', "removes only a Git source of u/up"),
        ('{ git = "https://github.com/u/up", rev = "main" }', "removes only a Git source of u/up"),
        ('{ git = "https://github.com/u/up", rev = "FIX", subdirectory = "x" }', "removes only a Git source"),
        ('{ path = "../up" }', "removes only a Git source of u/up"),
        ('{ index = "testpypi" }', "removes only a Git source of u/up"),
    ],
)
def test_bump_refuses_another_source(
    upstream: Path,
    history: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: str,
    error: str,
) -> None:
    fix, side = history
    down = upstream / "down"
    text = DOWNSTREAM + "\n[tool.uv.sources]\npkg = " + source.replace("FIX", fix).replace("SIDE", side) + "\n"
    (down / "pyproject.toml").write_text(text)
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.0", "--directory", "down"]) == 1
    assert error in capsys.readouterr().err
    assert fakes.checked == []
    assert (down / "pyproject.toml").read_text() == text


def test_release_removal_refuses_two_sources(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.uv.sources]\npkg = { path = "a" }\nPkg = { path = "b" }\n')
    with pytest.raises(RuntimeError, match="more than one source for pkg"):
        downstream_sources.release_removal(tmp_path, "pkg", "0.4.0", "u/up", tmp_path)


def wheel(info: object) -> bytes:
    """A wheel with info as its build_info.json, if not None."""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("pkg/__init__.py", "")
        if info is not None:
            archive.writestr("pkg/build_info.json", json.dumps(info))
    return data.getvalue()


def serve(monkeypatch: pytest.MonkeyPatch, wheels: dict[str, bytes], digest: str | None = None) -> list[str]:
    """Serve each version's wheel from a stand-in for TestPyPI's JSON API, and return the URLs read."""
    read: list[str] = []

    def get_json(url: str) -> Any:
        read.append(url)
        version = url.split("/")[-2]
        if version not in wheels:
            raise urllib.error.HTTPError(url, 404, "Not Found", email.message.Message(), None)
        data = wheels[version]
        files = [{"packagetype": "sdist", "filename": f"pkg-{version}.tar.gz", "url": "x", "digests": {}}]
        files.append(
            {
                "packagetype": "bdist_wheel",
                "filename": f"pkg-{version}-py3-none-any.whl",
                "url": f"https://files/{version}.whl",
                "digests": {"sha256": digest or hashlib.sha256(data).hexdigest()},
            }
        )
        return {"urls": files}

    monkeypatch.setattr(pypi_provenance, "get_json", get_json)
    monkeypatch.setattr(downstream_sources, "_download", lambda url: wheels[url.rsplit("/", 1)[1][:-4]])
    return read


def test_bump_removes_a_testpypi_source_at_a_contained_commit(
    upstream: Path, history: tuple[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fix, _ = history
    down = upstream / "down"
    (down / "pyproject.toml").write_text(DOWNSTREAM.replace("0.3.0", DEV) + SOURCE)
    (down / "uv.lock").write_text(lock_text(DEV))
    git(down, "commit", "--quiet", "--all", "--message", "dev")
    read = serve(monkeypatch, {DEV: wheel({"commit": fix, "dirty": False})})
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.1", "--directory", "down", "--pr", "--repo", "d/down"]) == 0
    assert read == [f"https://test.pypi.org/pypi/pkg/{DEV}/json"]
    assert f"Bumped pkg from {DEV} to 0.4.1 in pyproject.toml, uv.lock\n" in capsys.readouterr().out
    # The TestPyPI index goes too, as nothing else uses it.
    assert git(down, "show", "origin/downstream/pkg-0.4.1:pyproject.toml") + "\n" == DOWNSTREAM.replace(
        "0.3.0", "0.4.1"
    )
    body = fakes.created[0]["body"]
    assert f"- `tool.uv.sources`: remove `pkg`'s TestPyPI source, for {DEV}, which `v0.4.1` contains\n" in body


@pytest.mark.parametrize(
    ("info", "digest", "error"),
    [
        ("SIDE", None, "which v0.4.1 doesn't contain"),
        (None, None, "has no build_info.json that names the commit"),
        ({"commit": "FIX", "dirty": True}, None, "has no build_info.json that names the commit"),
        ({"commit": None, "dirty": None}, None, "has no build_info.json that names the commit"),
        ("FIX", "0" * 64, "doesn't match the SHA-256 digest"),
    ],
)
def test_bump_refuses_a_testpypi_source_it_cant_remove(
    upstream: Path,
    history: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    info: object,
    digest: str | None,
    error: str,
) -> None:
    fix, side = history
    commits = {"FIX": fix, "SIDE": side}
    if isinstance(info, str):
        info = {"commit": commits[info], "dirty": False}
    elif isinstance(info, dict):
        info = {key: commits.get(value, value) if isinstance(value, str) else value for key, value in info.items()}
    down = upstream / "down"
    text = DOWNSTREAM.replace("0.3.0", DEV) + SOURCE
    (down / "pyproject.toml").write_text(text)
    serve(monkeypatch, {DEV: wheel(info)}, digest)
    fakes = Fakes(monkeypatch)
    assert downstream.run(["bump", "--version", "0.4.1", "--directory", "down"]) == 1
    assert error in capsys.readouterr().err
    assert fakes.checked == []
    assert (down / "pyproject.toml").read_text() == text


def test_dev_commit_reports_a_missing_release(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, {})
    with pytest.raises(RuntimeError, match=f"TestPyPI answered HTTP 404 for pkg {DEV}'s wheel"):
        downstream_sources.dev_commit("pkg", DEV)


def test_dev_commit_reports_a_failed_download(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, {DEV: b""})

    def download(url: str) -> bytes:
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(downstream_sources, "_download", download)
    with pytest.raises(RuntimeError, match=f"Reading pkg {DEV}'s wheel from TestPyPI failed: refused"):
        downstream_sources.dev_commit("pkg", DEV)


def test_dev_commit_needs_a_wheel_it_can_read(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, {DEV: b"not a zip"})
    with pytest.raises(RuntimeError, match=r"can't be read"):
        downstream_sources.dev_commit("pkg", DEV)
    monkeypatch.setattr(pypi_provenance, "get_json", lambda url: {"urls": []})
    with pytest.raises(RuntimeError, match=f"TestPyPI has no wheel of pkg {DEV}"):
        downstream_sources.dev_commit("pkg", DEV)


def test_release_removal_needs_a_dev_version(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(DOWNSTREAM + SOURCE)
    with pytest.raises(RuntimeError, match="but pins no dev version of it"):
        downstream_sources.release_removal(tmp_path, "pkg", "0.4.0", "u/up", tmp_path)
    (tmp_path / "uv.lock").write_text("[[package]\n")
    with pytest.raises(RuntimeError, match=r"uv\.lock isn't a valid lock file"):
        downstream_sources.release_removal(tmp_path, "pkg", "0.4.0", "u/up", tmp_path)


KEEP = downstream_sources.Removal("pkg", "", "testpypi")


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # Other sources stay, and so does an index another source uses.
        (
            '[project]\nname = "d"\n\n[tool.uv.sources]\nother = { path = "x" }\npkg = { index = "testpypi" }\n',
            '[project]\nname = "d"\n\n[tool.uv.sources]\nother = { path = "x" }\n',
        ),
        (
            "[[tool.uv.index]]\nname = 'testpypi'\nurl = 'https://test.pypi.org/simple/'\nexplicit = true\n\n"
            "[tool.uv.sources]\npkg = { index = 'testpypi' }\nother = { index = 'testpypi' }\n\n[tool.x]\ny = 1\n",
            "[[tool.uv.index]]\nname = 'testpypi'\nurl = 'https://test.pypi.org/simple/'\nexplicit = true\n\n"
            "[tool.uv.sources]\nother = { index = 'testpypi' }\n\n[tool.x]\ny = 1\n",
        ),
        # A comment before the next table stays with it, and one in the sources keeps their header.
        (
            "[tool.uv.sources]\npkg = { index = 'testpypi' }\n\n# About x.\n[tool.x]\ny = 1\n",
            "# About x.\n[tool.x]\ny = 1\n",
        ),
        (
            "[tool.uv.sources]\n# Sources.\npkg = { index = 'testpypi' } # Test.\n\n[tool.x]\ny = 1\n",
            "[tool.uv.sources]\n# Sources.\n\n[tool.x]\ny = 1\n",
        ),
        # An index whose table can't be read apart from the rest of the file stays.
        (
            "[[tool.uv.index]]\nname = 'mine'\nurl = '''https://example.com/\n[x]'''\n\n"
            "[[tool.uv.index]]\nname = 'testpypi'\nurl = 'https://test.pypi.org/simple/'\n\n"
            "[tool.uv.sources]\npkg = { index = 'testpypi' }\n",
            "[[tool.uv.index]]\nname = 'mine'\nurl = '''https://example.com/\n[x]'''\n",
        ),
        # Another index stays, with the file's line endings.
        (
            "[[tool.uv.index]]\r\nname = 'mine'\r\nurl = 'https://example.com/'\r\n\r\n"
            "[[tool.uv.index]]\r\nname = 'testpypi'\r\nurl = 'https://test.pypi.org/simple/'\r\nexplicit = true\r\n"
            "\r\n[tool.uv.sources]\r\n'pkg' = { index = 'testpypi' }\r\n",
            "[[tool.uv.index]]\r\nname = 'mine'\r\nurl = 'https://example.com/'\r\n",
        ),
    ],
)
def test_remove(tmp_path: Path, before: str, after: str) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_bytes(before.encode())
    downstream_sources.remove(tmp_path, "pkg", KEEP)
    assert path.read_bytes() == after.encode()


@pytest.mark.parametrize(
    "text",
    [
        # Under a table of its own, inline in [tool.uv], as dotted keys, or as a list over several lines.
        "[tool.uv.sources.pkg]\nindex = 'testpypi'\n",
        "[tool.uv]\nsources = { pkg = { index = 'testpypi' } }\n",
        "[tool.uv.sources]\npkg.index = 'testpypi'\n",
        "[tool.uv.sources]\npkg = [\n  { index = 'testpypi' },\n]\n",
    ],
)
def test_remove_refuses(tmp_path: Path, text: str) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(text)
    with pytest.raises(RuntimeError, match="would change more than that, so bump it by hand"):
        downstream_sources.remove(tmp_path, "pkg", KEEP)
    assert path.read_text() == text


def test_download(tmp_path: Path) -> None:
    path = tmp_path / "pkg.whl"
    path.write_bytes(b"wheel")
    assert downstream_sources._download(path.as_uri()) == b"wheel"
