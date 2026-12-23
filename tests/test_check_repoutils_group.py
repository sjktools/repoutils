import tomllib
from pathlib import Path
from typing import Any

import pytest

from repoutils import build_info
from repoutils.commands import check_repoutils_group
from repoutils.commands.check_repoutils_group import expected, main, problems, run

VALID = """\
[project]
name = "example"

[dependency-groups]
repoutils = ["repoutils>=0.6.5"]
dev = [
    { include-group = "repoutils" },
    "pytest>=9",
]
"""


def _parse(text: str) -> dict[str, Any]:
    return tomllib.loads(text)


def _write(root: Path, text: str) -> None:
    (root / "pyproject.toml").write_text(text, encoding="utf-8")


def test_valid_layout_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, VALID)
    assert main(root=tmp_path) == 0
    assert "has the `repoutils` dependency group, included in `dev`" in capsys.readouterr().out


@pytest.mark.parametrize(
    "requirement",
    ["repoutils", "repoutils==0.6.5", "RepoUtils >= 0.1, <1", "repoutils[x]>=0.1; python_version >= '3.12'"],
)
def test_any_requirement_on_repoutils_passes(requirement: str) -> None:
    text = VALID.replace('"repoutils>=0.6.5"', f'"{requirement}"')
    assert problems(_parse(text)) == []


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ('[project]\nname = "example"\n', "`[dependency-groups]` is missing."),
        ('dependency-groups = "x"\n', "`[dependency-groups]` isn't a table."),
    ],
)
def test_no_groups_table(text: str, problem: str) -> None:
    assert problems(_parse(text)) == [problem]


def test_missing_group_and_dev() -> None:
    assert problems(_parse('[dependency-groups]\ntest = ["pytest"]\n')) == [
        "`[dependency-groups] repoutils` is missing.",
        '`[dependency-groups] dev` is missing; it must include `{ include-group = "repoutils" }`.',
    ]


def test_groups_that_are_not_lists() -> None:
    assert problems(_parse('[dependency-groups]\nrepoutils = "repoutils"\ndev = "x"\n')) == [
        "`[dependency-groups] repoutils` isn't a list.",
        "`[dependency-groups] dev` isn't a list.",
    ]


def test_group_without_repoutils() -> None:
    assert problems(_parse('[dependency-groups]\nrepoutils = []\ndev = [{ include-group = "repoutils" }]\n')) == [
        "`[dependency-groups] repoutils` must have exactly one requirement on `repoutils`, not 0."
    ]


def test_group_with_two_repoutils_requirements() -> None:
    text = (
        '[dependency-groups]\nrepoutils = ["repoutils>=0.6", "repoutils<1"]\ndev = [{ include-group = "repoutils" }]\n'
    )
    assert problems(_parse(text)) == [
        "`[dependency-groups] repoutils` must have exactly one requirement on `repoutils`, not 2."
    ]


@pytest.mark.parametrize("entry", ["repoutils_", "repoutils-extra", "repoutils2>=1"])
def test_other_packages_are_not_repoutils(entry: str) -> None:
    text = VALID.replace('"repoutils>=0.6.5"', f'"repoutils>=0.6.5", "{entry}"')
    assert len(problems(_parse(text))) == 1


def test_group_with_other_entries() -> None:
    text = (
        "[dependency-groups]\n"
        'repoutils = ["repoutils>=0.6", "repoutils-extra", { include-group = "lint" }]\n'
        'dev = [{ include-group = "repoutils" }]\n'
    )
    assert problems(_parse(text)) == [
        "`[dependency-groups] repoutils` must hold only `repoutils`, as CI jobs that hold write-capable tokens"
        ' install only it, but it also has `"repoutils-extra"`, `{ include-group = "lint" }`.'
    ]


def test_dev_without_include() -> None:
    text = '[dependency-groups]\nrepoutils = ["repoutils>=0.6"]\ndev = ["repoutils>=0.6", "pytest"]\n'
    assert problems(_parse(text)) == ['`[dependency-groups] dev` doesn\'t include `{ include-group = "repoutils" }`.']


def test_failure_prints_expected_toml_that_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(
        tmp_path,
        '[project]\nname = "example"\n\n[dependency-groups]\ndev = ["pytest>=9", "repoutils>=0.6.1", "caf\\u00e9"]\n',
    )
    assert main(root=tmp_path, installed="9.9.9") == 1
    out = capsys.readouterr().out
    assert "- `[dependency-groups] repoutils` is missing." in out
    toml = (
        "[dependency-groups]\n"
        'repoutils = ["repoutils>=0.6.1"]\n'
        "dev = [\n"
        '    { include-group = "repoutils" },\n'
        '    "pytest>=9",\n'
        '    "café",\n'
        "]\n"
    )
    assert toml in out
    assert problems(tomllib.loads(toml)) == []
    assert check_repoutils_group.DOCS in out


def test_expected_uses_installed_version_without_a_requirement() -> None:
    assert expected({}, "1.2.3") == (
        '[dependency-groups]\nrepoutils = ["repoutils>=1.2.3"]\ndev = [\n    { include-group = "repoutils" },\n]'
    )


def test_expected_renders_other_values() -> None:
    pyproject = {"dependency-groups": {"dev": [{"a b": [1, 2.5, True, False], "c": {}}, "x\x7f"]}}
    text = expected(pyproject, "1.0.0")
    assert '    { "a b" = [1, 2.5, true, false], c = {} },' in text
    assert '    "x\\u007f",' in text
    assert tomllib.loads(text)["dependency-groups"]["dev"][2] == "x\x7f"


def test_expected_without_a_known_version() -> None:
    assert 'repoutils = ["repoutils"]' in expected({}, None)


def test_main_uses_the_installed_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    info = build_info.BuildInfo("1.2.3", None, None, None, None, None)
    monkeypatch.setattr(build_info, "read", lambda: info)
    _write(tmp_path, '[project]\nname = "example"\n')
    assert main(root=tmp_path) == 1
    assert 'repoutils = ["repoutils>=1.2.3"]' in capsys.readouterr().out


def test_exit_zero_reports_but_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, '[project]\nname = "example"\n')
    assert main(exit_zero=True, root=tmp_path) == 0
    assert "`[dependency-groups]` is missing." in capsys.readouterr().out


def test_exit_zero_still_fails_on_unreadable_pyproject(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(exit_zero=True, root=tmp_path) == 1
    assert "repoutils check-repoutils-group:" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["repoutils", "RepoUtils"])
def test_skipped_in_repoutils_itself(tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str) -> None:
    _write(tmp_path, f'[project]\nname = "{name}"\n')
    assert main(root=tmp_path) == 0
    assert "`repoutils` itself" in capsys.readouterr().out


def test_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, '[project]\nname = "example"\n')
    assert run([]) == 1
    assert run(["--exit-zero"]) == 0


def test_group_names_are_normalized() -> None:
    text = '[dependency-groups]\nRepoUtils = ["repoutils>=0.6"]\nDev = ["pytest", { include-group = "REPOUTILS" }]\n'
    assert problems(_parse(text)) == []


def test_include_with_other_keys_does_not_count() -> None:
    text = '[dependency-groups]\nrepoutils = ["repoutils>=0.6"]\ndev = [{ include-group = "repoutils", x = 1 }]\n'
    assert problems(_parse(text)) == ['`[dependency-groups] dev` doesn\'t include `{ include-group = "repoutils" }`.']


def test_expected_keeps_devs_own_constraint_when_the_group_has_one() -> None:
    pyproject = _parse('[dependency-groups]\nrepoutils = ["repoutils>=0.6"]\ndev = ["repoutils<1", "pytest"]\n')
    assert expected(pyproject, "9.9.9") == (
        '[dependency-groups]\nrepoutils = ["repoutils>=0.6"]\ndev = [\n'
        '    { include-group = "repoutils" },\n    "repoutils<1",\n    "pytest",\n]'
    )


def test_duplicate_normalized_group_names() -> None:
    text = VALID.replace('repoutils = ["repoutils>=0.6.5"]', 'repoutils = ["repoutils>=0.6.5"]\nRepoUtils = ["pytest"]')
    assert problems(_parse(text)) == [
        "`[dependency-groups]` has `repoutils`, `RepoUtils`, which are all the `repoutils` group; keep one."
    ]
