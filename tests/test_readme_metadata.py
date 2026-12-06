"""Builds a wheel with repoutils' fancy-pypi-readme settings, and checks that
the long description it gives PyPI has no relative links left."""

import email
import json
import re
import tomllib
import zipfile
from pathlib import Path
from typing import Any

import pytest
from hatchling.builders.wheel import WheelBuilder

ROOT = Path(__file__).parents[1]
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())
VERSION: str = PYPROJECT["project"]["version"]
BLOB = "https://github.com/sjktools/repoutils/blob/v{version}/"
RAW = "https://raw.githubusercontent.com/sjktools/repoutils/v{version}/"

# The targets of inline links and images, of reference definitions, and of
# HTML links and images.
TARGETS = re.compile(
    r"\]\(\s*<?([^)\s>]+)|^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)|\b(?:href|src)\s*=\s*[\"']([^\"']*)",
    re.MULTILINE,
)
ABSOLUTE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*:|#")


def _toml_table(name: str, table: dict[str, Any]) -> str:
    lines = [f"[{name}]"]
    arrays: list[str] = []
    for key, value in table.items():
        if isinstance(value, list):
            for item in value:
                arrays.append(_toml_table(f"[{name}.{key}]", item))
        else:
            lines.append(f"{key} = {json.dumps(value)}")
    return "\n".join([*lines, "", *arrays])


def _description(monkeypatch: pytest.MonkeyPatch, directory: Path, readme: str, version: str = VERSION) -> str:
    """Builds a wheel of a project with this README and repoutils' hook
    settings, and returns the description in its METADATA."""
    project = directory / "project"
    (project / "src" / "example").mkdir(parents=True)
    (project / "src" / "example" / "__init__.py").write_text("")
    (project / "README.md").write_text(readme)
    hook = PYPROJECT["tool"]["hatch"]["metadata"]["hooks"]["fancy-pypi-readme"]
    (project / "pyproject.toml").write_text(
        f'[project]\nname = "example"\nversion = "{version}"\ndynamic = ["readme"]\n\n'
        + _toml_table("tool.hatch.metadata.hooks.fancy-pypi-readme", hook)
    )
    # The hook reads README.md from the current directory, as a build runs in
    # the project's.
    monkeypatch.chdir(project)
    wheel = next(WheelBuilder(str(project)).build(directory=str(directory / "dist"), versions=["standard"]))
    with zipfile.ZipFile(wheel) as archive:
        metadata = archive.read(f"example-{version}.dist-info/METADATA").decode()
    message = email.message_from_string(metadata)
    assert message["Description-Content-Type"] == "text/markdown"
    payload = message.get_payload()
    assert isinstance(payload, str)
    return payload


def _targets(text: str) -> list[str]:
    return [next(group for group in match.groups() if group is not None) for match in TARGETS.finditer(text)]


def test_readme_has_no_relative_links_on_pypi(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    readme = (ROOT / "README.md").read_text()
    description = _description(monkeypatch, tmp_path, readme)
    targets = _targets(description)
    assert len(targets) == len(_targets(readme))
    assert [target for target in targets if not ABSOLUTE.match(target)] == []
    blob = BLOB.format(version=VERSION)
    rewritten = [target.removeprefix(blob) for target in targets if target.startswith(blob)]
    assert "AGENTS.md" in rewritten
    for target in rewritten:
        assert (ROOT / target.partition("#")[0]).exists(), target
    # Only the links change.
    assert description.replace(blob, "") == readme


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("[a](AGENTS.md)", "[a]({blob}AGENTS.md)"),
        ("[a](docs/marker-comments.md#usage)", "[a]({blob}docs/marker-comments.md#usage)"),
        ("[a](/docs/marker-comments.md)", "[a]({blob}docs/marker-comments.md)"),
        ("[a](./AGENTS.md)", "[a]({blob}./AGENTS.md)"),
        ("[`a`](AGENTS.md 'title')", "[`a`]({blob}AGENTS.md 'title')"),
        ("![a](docs/logo.png)", "![a]({raw}docs/logo.png)"),
        ("[![a](logo.png)](AGENTS.md)", "[![a]({raw}logo.png)]({blob}AGENTS.md)"),
        ("[a](#commands)", "[a](#commands)"),
        ("[a](https://example.com/x.md)", "[a](https://example.com/x.md)"),
        ("[a](mailto:someone@example.com)", "[a](mailto:someone@example.com)"),
        ("[a](//example.com/x.md)", "[a](//example.com/x.md)"),
        ("![a](https://img.shields.io/pypi/v/repoutils)", "![a](https://img.shields.io/pypi/v/repoutils)"),
    ],
)
def test_links_point_at_the_release_tag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, link: str, expected: str
) -> None:
    version = "1.2.3"
    description = _description(monkeypatch, tmp_path, f"# Title\n\nSee {link}.\n", version)
    blob, raw = BLOB.format(version=version), RAW.format(version=version)
    assert description == f"# Title\n\nSee {expected.format(blob=blob, raw=raw)}.\n"
