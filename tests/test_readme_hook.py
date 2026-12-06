"""Builds wheels with the readme metadata hook, and checks that the long
description it gives PyPI has no relative links left."""

import email
import json
import re
import subprocess
import tarfile
import tomllib
import zipfile
from pathlib import Path
from typing import Any

import pytest
from hatchling.builders.sdist import SdistBuilder
from hatchling.builders.wheel import WheelBuilder

from repoutils import readme_hook

ROOT = Path(__file__).parents[1]
HOOK = ROOT / "src" / "repoutils" / "readme_hook.py"
VERSION: str = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
BLOB = "https://github.com/sjktools/repoutils/blob/{ref}/"
RAW = "https://raw.githubusercontent.com/sjktools/repoutils/{ref}/"
REPOSITORY = "https://github.com/sjktools/repoutils"

# The targets of inline links and images, of reference definitions, and of
# HTML links and images.
TARGETS = re.compile(
    r"\]\(\s*<?([^)\s>]+)|^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)|\b(?:href|src)\s*=\s*[\"']([^\"']*)",
    re.MULTILINE,
)
ABSOLUTE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*:|#")


def _project(directory: Path, readme: str, version: str = "1.0", hook: str = "") -> Path:
    (directory / "src" / "example").mkdir(parents=True)
    (directory / "src" / "example" / "__init__.py").write_text("")
    (directory / "README.md").write_text(readme)
    (directory / "pyproject.toml").write_text(
        f'[project]\nname = "example"\nversion = "{version}"\ndynamic = ["readme"]\n\n'
        f'[project.urls]\nRepository = "{REPOSITORY}"\n\n'
        f"[tool.hatch.metadata.hooks.custom]\npath = {json.dumps(str(HOOK))}\n{hook}"
    )
    return directory


def _git(directory: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
        cwd=directory,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _repo(directory: Path) -> Path:
    _git(directory, "init", "-q")
    _git(directory, "add", "-A")
    _git(directory, "commit", "-qm", "commit")
    return directory


def _description(project: Path, out: Path) -> str:
    """The description in the METADATA of a wheel of the project."""
    wheel = next(WheelBuilder(str(project)).build(directory=str(out), versions=["standard"]))
    with zipfile.ZipFile(wheel) as archive:
        name = next(name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
        message = email.message_from_string(archive.read(name).decode())
    assert message["Description-Content-Type"] == "text/markdown"
    payload = message.get_payload()
    assert isinstance(payload, str)
    return payload


def _targets(text: str) -> list[str]:
    return [next(group for group in match.groups() if group is not None) for match in TARGETS.finditer(text)]


def test_the_readme_has_no_relative_links_on_pypi(tmp_path: Path) -> None:
    readme = (ROOT / "README.md").read_text()
    # Not in a Git repository, so the links go to the version's tag.
    description = _description(_project(tmp_path / "project", readme, VERSION), tmp_path / "dist")
    targets = _targets(description)
    assert len(targets) == len(_targets(readme))
    assert [target for target in targets if not ABSOLUTE.match(target)] == []
    blob = BLOB.format(ref=f"v{VERSION}")
    rewritten = [target.removeprefix(blob) for target in targets if target.startswith(blob)]
    assert "AGENTS.md" in rewritten
    for target in rewritten:
        assert (ROOT / target.partition("#")[0]).exists(), target
    # Only the links change.
    assert description.replace(blob, "") == readme


def test_repoutils_uses_the_hook() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert "readme" not in pyproject["project"]
    assert "readme" in pyproject["project"]["dynamic"]
    assert pyproject["tool"]["hatch"]["metadata"]["hooks"]["custom"]["path"] == "src/repoutils/readme_hook.py"
    assert pyproject["project"]["urls"]["Repository"] == REPOSITORY


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        ("[a](AGENTS.md)", "[a]({blob}AGENTS.md)"),
        ("[a](docs/marker-comments.md#usage)", "[a]({blob}docs/marker-comments.md#usage)"),
        ("[a](/docs/marker-comments.md)", "[a]({blob}docs/marker-comments.md)"),
        ("[a](./AGENTS.md)", "[a]({blob}./AGENTS.md)"),
        ("[a](<docs/a file.md>)", "[a](<{blob}docs/a file.md>)"),
        ("[`a`](AGENTS.md 'title')", "[`a`]({blob}AGENTS.md 'title')"),
        ("![a](docs/logo.png)", "![a]({raw}docs/logo.png)"),
        ("[![a](logo.png)](AGENTS.md)", "[![a]({raw}logo.png)]({blob}AGENTS.md)"),
        ("[a](AGENTS.md) and [b](README.md)", "[a]({blob}AGENTS.md) and [b]({blob}README.md)"),
        ("[a]: AGENTS.md", "[a]: {blob}AGENTS.md"),
        ("   [a]: <AGENTS.md> 'title'", "   [a]: <{blob}AGENTS.md> 'title'"),
        ("[a]: https://example.com", "[a]: https://example.com"),
        ("[^1]: AGENTS.md says so.", "[^1]: AGENTS.md says so."),
        ("[a](#commands)", "[a](#commands)"),
        ("[a](https://example.com/x.md)", "[a](https://example.com/x.md)"),
        ("[a](mailto:someone@example.com)", "[a](mailto:someone@example.com)"),
        ("[a](//example.com/x.md)", "[a](//example.com/x.md)"),
        ("![a](https://img.shields.io/pypi/v/repoutils)", "![a](https://img.shields.io/pypi/v/repoutils)"),
        ("```\n[a](AGENTS.md)\n```\n[a](AGENTS.md)", "```\n[a](AGENTS.md)\n```\n[a]({blob}AGENTS.md)"),
        (
            "~~~~md\n[a](AGENTS.md)\n~~~\n```\n~~~~\n[a](AGENTS.md)",
            "~~~~md\n[a](AGENTS.md)\n~~~\n```\n~~~~\n[a]({blob}AGENTS.md)",
        ),
    ],
)
def test_rewrite(markdown: str, expected: str) -> None:
    blob, raw = BLOB.format(ref="v1.0"), RAW.format(ref="v1.0")
    assert readme_hook.rewrite(markdown, "sjktools", "repoutils", "v1.0") == expected.format(blob=blob, raw=raw)


def test_a_release_links_to_its_tag_and_anything_else_to_its_commit(tmp_path: Path) -> None:
    project = _repo(_project(tmp_path / "project", "[a](AGENTS.md)\n"))
    _git(project, "tag", "-a", "v1.0", "-m", "Release v1.0")
    expected = "[a]({}AGENTS.md)\n"
    assert _description(project, tmp_path / "dist") == expected.format(BLOB.format(ref="v1.0"))
    # Uncommitted changes.
    (project / "src" / "example" / "new.py").write_text("")
    head = _git(project, "rev-parse", "HEAD")
    assert _description(project, tmp_path / "dist") == expected.format(BLOB.format(ref=head))
    # A later commit, such as a dev version's.
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "later")
    head = _git(project, "rev-parse", "HEAD")
    assert _description(project, tmp_path / "dist") == expected.format(BLOB.format(ref=head))


def test_another_versions_tag_is_not_the_releases(tmp_path: Path) -> None:
    project = _repo(_project(tmp_path / "project", "[a](AGENTS.md)\n", "1.1.dev3"))
    _git(project, "tag", "v1.0")
    head = _git(project, "rev-parse", "HEAD")
    assert readme_hook.link_ref(project, "1.1.dev3") == head


def test_the_tag_prefix_option(tmp_path: Path) -> None:
    project = _repo(_project(tmp_path / "project", "[a](AGENTS.md)\n", hook='tag-prefix = "release-"\n'))
    _git(project, "tag", "release-1.0")
    assert _description(project, tmp_path / "dist") == f"[a]({BLOB.format(ref='release-1.0')}AGENTS.md)\n"


def test_a_wheel_from_an_sdist_keeps_the_sdists_description(tmp_path: Path) -> None:
    project = _repo(_project(tmp_path / "project", "[a](AGENTS.md)\n"))
    head = _git(project, "rev-parse", "HEAD")
    sdist = next(SdistBuilder(str(project)).build(directory=str(tmp_path / "dist"), versions=["standard"]))
    with tarfile.open(sdist) as archive:
        archive.extractall(tmp_path / "unpacked", filter="data")
    unpacked = tmp_path / "unpacked" / "example-1.0"
    assert _description(unpacked, tmp_path / "wheel") == f"[a]({BLOB.format(ref=head)}AGENTS.md)\n"


@pytest.mark.parametrize(
    ("config", "urls", "expected"),
    [
        ({}, {"Repository": "https://github.com/owner/repo"}, ("owner", "repo")),
        ({}, {"source": "https://github.com/owner/repo.git"}, ("owner", "repo")),
        ({"repository": "https://github.com/owner/repo/"}, {}, ("owner", "repo")),
        ({"repository": "https://github.com/owner/repo"}, {"Repository": "https://github.com/x/y"}, ("owner", "repo")),
    ],
)
def test_the_repository(
    tmp_path: Path, config: dict[str, object], urls: dict[str, str], expected: tuple[str, str]
) -> None:
    (tmp_path / "README.md").write_text("[a](AGENTS.md)\n")
    metadata: dict[str, Any] = {"version": "1.0", "urls": urls}
    readme_hook.ReadmeHook(str(tmp_path), config).update(metadata)
    owner, repo = expected
    assert metadata["readme"] == {
        "content-type": "text/markdown",
        "text": f"[a](https://github.com/{owner}/{repo}/blob/v1.0/AGENTS.md)\n",
    }


@pytest.mark.parametrize(
    ("config", "urls", "message"),
    [
        ({}, {}, "repository must be a URL"),
        ({}, {"Homepage": "https://github.com/owner/repo"}, "repository must be a URL"),
        ({"repository": "https://gitlab.com/owner/repo"}, {}, "repository must be a URL"),
        ({"repository": 1}, {}, "repository must be a URL"),
        ({"repository": REPOSITORY, "tag-prefix": 1}, {}, "tag-prefix must be a string"),
    ],
)
def test_bad_options(tmp_path: Path, config: dict[str, object], urls: dict[str, str], message: str) -> None:
    (tmp_path / "README.md").write_text("")
    with pytest.raises(ValueError, match=message):
        readme_hook.ReadmeHook(str(tmp_path), config).update({"version": "1.0", "urls": urls})


def test_hatchling_finds_the_hook() -> None:
    entry_points = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["entry-points"]["hatch"]
    assert entry_points[readme_hook.PLUGIN_NAME] == "repoutils.readme_hook"
    assert readme_hook.ReadmeHook.PLUGIN_NAME == "repoutils-readme"
    assert readme_hook.get_metadata_hook() is readme_hook.ReadmeHook
    assert readme_hook.hatch_register_metadata_hook() is readme_hook.ReadmeHook
