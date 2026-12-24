"""Tests of the rewrite setting of `repoutils github-releases`."""

from pathlib import Path
from typing import Any

import pytest

from repoutils import config, release_pins, text_files
from repoutils.commands import github_releases
from tests.github_releases_support import (
    NOW,
    PYPROJECT,
    A,
    B,
    FakeGitHub,
    FixedNow,
    git,
    install,
    make_cwd,
    make_project,
    make_release,
    pin,
)


@pytest.fixture
def cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """tmp_path as the current directory, with the standard pyproject.toml, from ``make_cwd``."""
    return make_cwd(tmp_path, monkeypatch)


@pytest.fixture
def project(cwd: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """cwd, pinning 1.8, committed on main, with a bare repository as its origin, from ``make_project``."""
    return make_project(cwd, monkeypatch)


C = "sha256:" + "c" * 64
REWRITE_PYPROJECT = PYPROJECT + 'rewrite = ["install/setup.py", "install/README"]\n'
REWRITE_RELEASES = [make_release("1.9", "2026-11-10T00:00:00Z", digest=C), make_release("1.8", "2026-10-01T00:00:00Z")]
URL_18 = "https://github.com/up/stream/releases/download/1.8/tool-1.8.vsix"
URL_19 = "https://github.com/up/stream/releases/download/1.9/tool-1.9.vsix"
# The bare version and tag stay as they are.
SETUP = f'VERSION = "1.8"\r\nURL = "{URL_18}"\r\nSHA256 = "{"a" * 64}"\r\nPREFIXED = "{A}"\r\n'
# A full stop after the URL ends the sentence, and is no part of the URL.
README = f"Check that its digest is {A}, and download {URL_18}.\n"


@pytest.fixture
def rewriting(cwd: Path) -> Path:
    """cwd, pinning 1.8, with install/setup.py and install/README holding its URL and digest."""
    (cwd / "pyproject.toml").write_text(REWRITE_PYPROJECT)
    pin(cwd, "1.8")
    (cwd / "install").mkdir()
    (cwd / "install/setup.py").write_bytes(SETUP.encode())
    (cwd / "install/README").write_text(README)
    return cwd


def test_upstreams_with_rewrite(rewriting: Path) -> None:
    assert github_releases.upstreams()[0].rewrite == [Path("install/setup.py"), Path("install/README")]


@pytest.mark.parametrize(
    ("rewrite", "error"),
    [
        ('"install/setup.py"', "rewrite must be a list of strings"),
        ('["../setup.py"]', "rewrite must be a path inside the project, not '../setup.py'"),
        ('[""]', "rewrite must be a path inside the project, not ''"),
    ],
)
def test_upstreams_refuses_rewrite(cwd: Path, rewrite: str, error: str) -> None:
    (cwd / "pyproject.toml").write_text(f"{PYPROJECT}rewrite = {rewrite}\n")
    with pytest.raises(config.ConfigError, match=error):
        github_releases.upstreams()


def test_bump_rewrites(rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    assert github_releases.main("bump", [], now=NOW) == 0
    assert capsys.readouterr().out == (
        "tool: bumped pins/tool.toml from 1.8 to 1.9\ntool: rewrote install/setup.py\ntool: rewrote install/README\n"
    )
    # The line endings stay, and a prefixed digest is rewritten as well as a bare one.
    assert (rewriting / "install/setup.py").read_bytes().decode() == (
        f'VERSION = "1.8"\r\nURL = "{URL_19}"\r\nSHA256 = "{"c" * 64}"\r\nPREFIXED = "{C}"\r\n'
    )
    assert (rewriting / "install/README").read_text() == f"Check that its digest is {C}, and download {URL_19}.\n"
    assert release_pins.read(rewriting / "pins/tool.toml", "up/stream").current == "1.9"
    # The rewritten file holds the new release, so check passes.
    assert github_releases.main("check", [], now=NOW) == 0


@pytest.mark.parametrize(
    ("setup", "missing"),
    [
        (SETUP.replace(URL_18, "elsewhere"), URL_18),
        (SETUP.replace("a" * 64, "d" * 64), "a" * 64),
    ],
)
def test_bump_refuses_a_file_without_the_pins(
    rewriting: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    setup: str,
    missing: str,
) -> None:
    install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", FixedNow)
    (rewriting / "install/setup.py").write_bytes(setup.encode())
    pins = (rewriting / "pins/tool.toml").read_text()
    assert github_releases.run(["bump"]) == 1
    assert capsys.readouterr().err == (
        f"install/setup.py doesn't contain {missing}, which pins/tool.toml has in use for tool-1.8.vsix "
        "of release 1.8, so github-releases bump can't rewrite it\n"
    )
    assert (rewriting / "install/setup.py").read_bytes() == setup.encode()
    assert (rewriting / "pins/tool.toml").read_text() == pins


def test_check_exit_zero_fails_on_a_file_without_the_pins(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", FixedNow)
    (rewriting / "install/setup.py").write_text("")
    assert github_releases.run(["check", "--exit-zero"]) == 1
    assert capsys.readouterr().err.startswith(f"install/setup.py doesn't contain {URL_18}, ")


def test_check_fails_on_a_missing_rewrite_file(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", FixedNow)
    (rewriting / "install/setup.py").unlink()
    assert github_releases.run(["check", "--exit-zero"]) == 1
    assert "install/setup.py" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("assets", "error"),
    [
        # The new release has two assets that match.
        ('["*"]', "Release 1.9 of up/stream has 2 assets matching *, but"),
        # The pins file's release has none that the second pattern matches.
        ('["tool-*.vsix", "notes.txt"]', "Release 1.8 in pins/tool.toml has 0 assets matching notes.txt, but"),
    ],
)
def test_bump_with_rewrite_needs_one_asset_per_pattern(
    rewriting: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    assets: str,
    error: str,
) -> None:
    (rewriting / "pyproject.toml").write_text(REWRITE_PYPROJECT.replace('["tool-*.vsix"]', assets))
    install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", FixedNow)
    assert github_releases.run(["bump"]) == 1
    assert capsys.readouterr().err.startswith(error)
    assert (rewriting / "install/setup.py").read_bytes() == SETUP.encode()


def test_bump_with_rewrite_needs_a_release_in_use(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (rewriting / "pins/tool.toml").unlink()
    install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", FixedNow)
    assert github_releases.run(["bump"]) == 1
    assert capsys.readouterr().err == (
        "pins/tool.toml has no release in use, so github-releases bump can't tell what to replace in "
        "install/setup.py, install/README; pin the release they hold by hand first\n"
    )
    assert not (rewriting / "pins/tool.toml").exists()


def test_bump_pr_commits_the_rewritten_files(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / "pyproject.toml").write_text(REWRITE_PYPROJECT)
    (project / "install").mkdir()
    (project / "install/setup.py").write_bytes(SETUP.encode())
    (project / "install/README").write_text(README)
    git(project, "add", "--all")
    git(project, "commit", "--quiet", "--message", "rewrite")
    fake = install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    assert github_releases.main("bump", [], repo="o/r", pr=True, now=NOW) == 0
    assert (
        "Pins 1 asset(s) in `pins/tool.toml`, and rewrites their URLs and digests in `install/setup.py`, "
        "`install/README`.\n\n"
    ) in fake.created[0]["body"]
    branch = "origin/github-releases/tool/1.9"
    assert git(project, "rev-list", "--count", f"main..{branch}") == "1"
    assert git(project, "diff", "--name-only", "main", branch).splitlines() == [
        "install/README",
        "install/setup.py",
        "pins/tool.toml",
    ]
    assert URL_19 in git(project, "show", f"{branch}:install/setup.py")


def _snapshot(root: Path) -> dict[str, bytes]:
    """Every rewrite file and the pins file, as bytes, to check that a refused bump changes none of them."""
    return {name: (root / name).read_bytes() for name in ("install/setup.py", "install/README", "pins/tool.toml")}


def _two_asset_release(tool: str, notes: str) -> dict[str, Any]:
    release = make_release("1.9", "2026-11-10T00:00:00Z")
    return {**release, "assets": [{"name": "tool-1.9.vsix", "digest": tool}, {"name": "notes.txt", "digest": notes}]}


def _pin_two_assets(root: Path, tool: str, notes: str) -> None:
    (root / "pyproject.toml").write_text(REWRITE_PYPROJECT.replace('["tool-*.vsix"]', '["tool-*.vsix", "notes.txt"]'))
    pins = release_pins.Pins("up/stream")
    release_pins.add(pins, "1.8", {"tool-1.8.vsix": tool, "notes.txt": notes})
    (root / "pins/tool.toml").write_text(release_pins.render(pins))


NOTES_18 = "https://github.com/up/stream/releases/download/1.8/notes.txt"


def test_bump_replaces_in_one_pass(rewriting: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The new tool digest is the old notes digest, which a second pass would replace again.
    _pin_two_assets(rewriting, A, B)
    for name in ("setup.py", "README"):
        (rewriting / "install" / name).write_text(f"{URL_18}\n{A}\n{B}\n{NOTES_18}\n")
    install(monkeypatch, FakeGitHub([_two_asset_release(B, C), REWRITE_RELEASES[1]]))
    assert github_releases.main("bump", [], now=NOW) == 0
    assert (rewriting / "install/README").read_text() == (f"{URL_19}\n{B}\n{C}\n{NOTES_18.replace('1.8', '1.9')}\n")


def test_bump_refuses_an_ambiguous_digest(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _pin_two_assets(rewriting, A, A)
    for name in ("setup.py", "README"):
        (rewriting / "install" / name).write_text(f"{URL_18}\n{A}\n{NOTES_18}\n")
    install(monkeypatch, FakeGitHub([_two_asset_release(B, C), REWRITE_RELEASES[1]]))
    monkeypatch.setattr(github_releases, "datetime", FixedNow)
    before = _snapshot(rewriting)
    assert github_releases.run(["bump"]) == 1
    assert _snapshot(rewriting) == before
    assert capsys.readouterr().err == (
        f"Moving pins/tool.toml from release 1.8 to 1.9 would replace {'a' * 64} with both {'b' * 64} and "
        f"{'c' * 64}, so github-releases bump can't tell which to write\n"
    )


def test_bump_refuses_two_new_urls_for_one_old_one(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Both patterns match the old tool asset, but different new assets.
    (rewriting / "pyproject.toml").write_text(REWRITE_PYPROJECT.replace('["tool-*.vsix"]', '["tool-*", "*.vsix"]'))
    release = make_release("1.9", "2026-11-10T00:00:00Z")
    release["assets"] = [{"name": "tool-1.9.zip", "digest": C}, {"name": "app-1.9.vsix", "digest": C}]
    install(monkeypatch, FakeGitHub([release, REWRITE_RELEASES[1]]))
    monkeypatch.setattr(github_releases, "datetime", FixedNow)
    before = _snapshot(rewriting)
    assert github_releases.run(["bump"]) == 1
    assert _snapshot(rewriting) == before
    assert capsys.readouterr().err == (
        f"Moving pins/tool.toml from release 1.8 to 1.9 would replace {URL_18} with both "
        "https://github.com/up/stream/releases/download/1.9/tool-1.9.zip and "
        "https://github.com/up/stream/releases/download/1.9/app-1.9.vsix, so github-releases bump can't tell "
        "which to write\n"
    )


def test_check_needs_the_whole_url(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The file holds only the URL of the asset's signature, which starts with the asset's URL.
    (rewriting / "install/README").write_text(
        f"{URL_18}.sig {A}\nSee {URL_18}-notes, {URL_18}/x, {URL_18}?x, {URL_18}#x.\n"
    )
    install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", FixedNow)
    assert github_releases.run(["check"]) == 1
    assert capsys.readouterr().err.startswith(f"install/README doesn't contain {URL_18}, ")


def test_download_url_encodes_the_tag_and_name() -> None:
    assert github_releases.download_url("o/r", "v1#patch", "a b?.zip") == (
        "https://github.com/o/r/releases/download/v1%23patch/a%20b%3F.zip"
    )


def test_bump_refuses_a_digest_another_table_rewrites(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Another table pins an identical asset, and rewrites the same file.
    other = 'repo = "up/other"\nfile = "pins/other.toml"\nassets = ["*"]\nrewrite = ["install/README"]\n'
    (rewriting / "pyproject.toml").write_text(f"{REWRITE_PYPROJECT}\n[tool.repoutils.github-releases.other]\n{other}")
    pins = release_pins.Pins("up/other")
    release_pins.add(pins, "v3", {"other.zip": A})
    (rewriting / "pins/other.toml").write_text(release_pins.render(pins))
    install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", FixedNow)
    before = _snapshot(rewriting)
    assert github_releases.run(["bump", "tool"]) == 1
    assert _snapshot(rewriting) == before
    assert capsys.readouterr().err == (
        f"[tool.repoutils.github-releases.other] also rewrites install/README, and has {'a' * 64} in use, which "
        f"holds {'a' * 64}, so github-releases bump of tool would change it too\n"
    )


def test_bump_puts_files_back_when_a_write_fails(rewriting: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    before = _snapshot(rewriting)
    write = text_files.write

    def fail_on_readme(path: Path, text: str) -> None:
        if path.name == "README":
            raise OSError("disk full")
        write(path, text)

    monkeypatch.setattr(text_files, "write", fail_on_readme)
    with pytest.raises(OSError, match="disk full"):
        github_releases.main("bump", [], now=NOW)
    assert _snapshot(rewriting) == before


def test_write_all_removes_a_file_it_created(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_on_second(path: Path, text: str) -> None:
        if path.name == "b":
            raise OSError("disk full")
        path.write_text(text, encoding="utf-8")

    monkeypatch.setattr(text_files, "write", fail_on_second)
    with pytest.raises(OSError, match="disk full"):
        github_releases._write_all({tmp_path / "a": "new", tmp_path / "b": "new"})
    assert not (tmp_path / "a").exists()


@pytest.mark.parametrize("digest", [B, None])
def test_bump_allows_another_table_without_the_digest(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, digest: str | None
) -> None:
    # The other table rewrites the same file, but with another digest, or with no release in use yet.
    other = 'repo = "up/other"\nfile = "pins/other.toml"\nassets = ["*"]\nrewrite = ["install/README"]\n'
    (rewriting / "pyproject.toml").write_text(f"{REWRITE_PYPROJECT}\n[tool.repoutils.github-releases.other]\n{other}")
    if digest:
        pins = release_pins.Pins("up/other")
        release_pins.add(pins, "v3", {"other.zip": digest})
        (rewriting / "pins/other.toml").write_text(release_pins.render(pins))
    install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    assert github_releases.main("bump", ["tool"], now=NOW) == 0
    assert URL_19 in (rewriting / "install/README").read_text()


def test_bump_refuses_a_url_another_table_rewrites(
    rewriting: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The other table pins the signature, whose URL starts with the tool's URL, in the same file.
    other = 'repo = "up/stream"\nfile = "pins/other.toml"\nassets = ["*.sig"]\nrewrite = ["install/README"]\n'
    (rewriting / "pyproject.toml").write_text(f"{REWRITE_PYPROJECT}\n[tool.repoutils.github-releases.other]\n{other}")
    pins = release_pins.Pins("up/stream")
    release_pins.add(pins, "1.8", {"tool-1.8.vsix.sig": B})
    (rewriting / "pins/other.toml").write_text(release_pins.render(pins))
    install(monkeypatch, FakeGitHub(REWRITE_RELEASES))
    monkeypatch.setattr(github_releases, "datetime", FixedNow)
    before = _snapshot(rewriting)
    assert github_releases.run(["bump", "tool"]) == 1
    assert _snapshot(rewriting) == before
    assert capsys.readouterr().err == (
        f"[tool.repoutils.github-releases.other] also rewrites install/README, and has {URL_18}.sig in use, which "
        f"holds {URL_18}, so github-releases bump of tool would change it too\n"
    )


def test_write_all_keeps_putting_files_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Putting back b fails, but a is still put back, and the write's own error is raised.
    (tmp_path / "a").write_text("old", encoding="utf-8")
    (tmp_path / "b").write_text("old", encoding="utf-8")
    real_write_bytes = Path.write_bytes

    def write(path: Path, text: str) -> None:
        if path.name == "c":
            raise OSError("disk full")
        path.write_text(text, encoding="utf-8")

    def write_bytes(path: Path, data: bytes) -> int:
        if path.name == "b":
            raise OSError("read-only")
        return real_write_bytes(path, data)

    monkeypatch.setattr(text_files, "write", write)
    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    with pytest.raises(OSError, match="disk full"):
        github_releases._write_all({tmp_path / "b": "new", tmp_path / "a": "new", tmp_path / "c": "new"})
    assert (tmp_path / "a").read_text(encoding="utf-8") == "old"


def test_write_all_keeps_a_dangling_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "link").symlink_to(tmp_path / "target")

    def write(path: Path, text: str) -> None:
        if path.name == "b":
            raise OSError("disk full")
        path.write_text(text, encoding="utf-8")

    monkeypatch.setattr(text_files, "write", write)
    with pytest.raises(OSError, match="disk full"):
        github_releases._write_all({tmp_path / "link": "new", tmp_path / "b": "new"})
    assert (tmp_path / "link").is_symlink()
    assert not (tmp_path / "target").exists()
