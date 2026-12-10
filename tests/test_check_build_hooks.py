import tomllib
from pathlib import Path
from typing import Any

import pytest

from repoutils import config
from repoutils.commands import check_build_hooks
from repoutils.commands.check_build_hooks import main, problems, run

ROOT = Path(__file__).resolve().parent.parent

VALID_DOWNSTREAM = """\
[project]
name = "example"
version = "0.1.0"
dynamic = ["readme"]

[build-system]
requires = ["hatchling", "repoutils==0.6.0"]
build-backend = "hatchling.build"

[tool.hatch.metadata.hooks.repoutils-readme]

[tool.hatch.build.hooks.repoutils-build-info]
file = "src/example/build_info.json"

[tool.repoutils]
features = ["pypi-publication"]
"""

VALID_UPSTREAM = """\
[project]
name = "repoutils"
version = "0.6.0"
dynamic = ["readme"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.metadata.hooks.custom]
path = "src/repoutils/readme_hook.py"

[tool.hatch.build.hooks.custom]
path = "src/repoutils/build_info_hook.py"
file = "src/repoutils/build_info.json"

[tool.repoutils]
features = ["pypi-publication"]
"""


def _parse(text: str) -> dict[str, Any]:
    return tomllib.loads(text)


def test_repoutils_own_pyproject_passes(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(root=ROOT) == 0
    assert "configured as expected" in capsys.readouterr().out


@pytest.mark.parametrize(
    "pin",
    [
        "repoutils==0.6.0",
        "repoutils==0.6.0.dev1",
        "RepoUtils == 0.6.0",
        "repoutils==0.6.0; python_version >= '3.12'",
    ],
)
def test_valid_downstream_with_pypi_publication(pin: str) -> None:
    data = _parse(VALID_DOWNSTREAM.replace("repoutils==0.6.0", pin))
    assert problems(data, required=True, upstream=False) == []


def test_downstream_pypi_publication_missing_hooks() -> None:
    data = _parse(
        """\
[project]
name = "example"

[build-system]
requires = ["hatchling", "repoutils==0.6.0"]
build-backend = "hatchling.build"
"""
    )
    found = problems(data, required=True, upstream=False)
    assert any("repoutils-readme" in item and "missing" in item for item in found)
    assert any("repoutils-build-info" in item and "missing" in item for item in found)


@pytest.mark.parametrize(
    ("bad_pin", "expected"),
    [
        ("repoutils", "doesn't pin `repoutils==<version>`"),
        ("repoutils>=0.6.0", "doesn't pin `repoutils==<version>`"),
        ("repoutils===0.6.0", "doesn't pin `repoutils==<version>`"),
        ("repoutils==0.6.*", "doesn't pin `repoutils==<version>`"),
        ("other==0.6.0", "doesn't pin `repoutils==<version>`"),
    ],
)
def test_downstream_rejects_bad_repoutils_pin(bad_pin: str, expected: str) -> None:
    data = _parse(VALID_DOWNSTREAM.replace("repoutils==0.6.0", bad_pin))
    found = problems(data, required=True, upstream=False)
    assert any(expected in item for item in found)


def test_downstream_wrong_or_missing_build_system() -> None:
    data = _parse(VALID_DOWNSTREAM)
    del data["build-system"]
    found = problems(data, required=True, upstream=False)
    assert any("`[build-system]` is missing" in item for item in found)
    assert any("must pin `repoutils==<version>`" in item for item in found)

    data = _parse(VALID_DOWNSTREAM)
    data["build-system"] = "hatchling"
    found = problems(data, required=True, upstream=False)
    assert any("`[build-system]` isn't a table" in item for item in found)

    data = _parse(VALID_DOWNSTREAM)
    del data["build-system"]["build-backend"]
    found = problems(data, required=True, upstream=False)
    assert any("has no `build-backend`" in item for item in found)

    data = _parse(VALID_DOWNSTREAM.replace("hatchling.build", "setuptools.build_meta"))
    found = problems(data, required=True, upstream=False)
    assert any("setuptools.build_meta" in item for item in found)


def test_downstream_readme_dynamic_and_static_conflict() -> None:
    data = _parse(VALID_DOWNSTREAM.replace('dynamic = ["readme"]', 'readme = "README.md"'))
    found = problems(data, required=True, upstream=False)
    assert any('doesn\'t list `"readme"`' in item for item in found)
    assert any("still sets `readme`" in item for item in found)


@pytest.mark.parametrize("bad_file", [None, "", "   ", 123])
def test_downstream_build_info_file_option(bad_file: object) -> None:
    data = _parse(VALID_DOWNSTREAM)
    hook = data["tool"]["hatch"]["build"]["hooks"]["repoutils-build-info"]
    if bad_file is None:
        del hook["file"]
    else:
        hook["file"] = bad_file
    found = problems(data, required=True, upstream=False)
    assert found == ["`[tool.hatch.build.hooks.repoutils-build-info]` must set `file` to a non-empty path."]


def test_downstream_without_pypi_publication_allows_no_hooks() -> None:
    data = _parse(
        """\
[project]
name = "example"
readme = "README.md"

[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"
"""
    )
    assert problems(data, required=False, upstream=False) == []


def test_downstream_without_pypi_publication_forbids_dynamic_readme_without_hook() -> None:
    data = _parse(
        """\
[project]
name = "example"
dynamic = ["readme"]
"""
    )
    assert problems(data, required=False, upstream=False) == [
        '`[project] dynamic` lists `"readme"`, but the readme hook isn\'t enabled.'
    ]


def test_downstream_without_pypi_publication_checks_only_build_info_hook() -> None:
    valid = _parse(
        """\
[project]
name = "example"
readme = "README.md"

[build-system]
requires = ["hatchling", "repoutils==0.6.0"]
build-backend = "hatchling.build"

[tool.hatch.build.hooks.repoutils-build-info]
file = "src/example/build_info.json"
"""
    )
    assert problems(valid, required=False, upstream=False) == []

    invalid = _parse(
        """\
[project]
name = "example"
dynamic = ["readme"]

[build-system]
requires = ["hatchling"]
build-backend = "setuptools.build_meta"

[tool.hatch.build.hooks.repoutils-build-info]
"""
    )
    found = problems(invalid, required=False, upstream=False)
    assert len(found) == 4
    assert any("setuptools.build_meta" in item for item in found)
    assert any("repoutils==<version>" in item for item in found)
    assert any("readme hook isn't enabled" in item for item in found)
    assert any("must set `file`" in item for item in found)


def test_downstream_without_pypi_publication_checks_only_readme_hook() -> None:
    valid = _parse(
        """\
[project]
name = "example"
dynamic = ["readme"]

[build-system]
requires = ["hatchling", "repoutils==0.6.0"]
build-backend = "hatchling.build"

[tool.hatch.metadata.hooks.repoutils-readme]
"""
    )
    assert problems(valid, required=False, upstream=False) == []

    invalid = _parse(
        """\
[project]
name = "example"
readme = "README.md"

[build-system]
requires = ["hatchling"]
build-backend = "flit_core.buildapi"

[tool.hatch.metadata.hooks.repoutils-readme]
"""
    )
    found = problems(invalid, required=False, upstream=False)
    assert len(found) == 4
    assert any("flit_core.buildapi" in item for item in found)
    assert any("repoutils==<version>" in item for item in found)
    assert any('doesn\'t list `"readme"`' in item for item in found)
    assert any("still sets `readme`" in item for item in found)


def test_downstream_ignores_unrelated_custom_hooks() -> None:
    data = _parse(
        """\
[project]
name = "example"

[tool.hatch.metadata.hooks.custom]
path = "hooks/meta.py"

[tool.hatch.build.hooks.custom]
path = "hooks/build.py"
"""
    )
    assert problems(data, required=False, upstream=False) == []


def test_upstream_valid_and_invalid_configurations() -> None:
    assert problems(_parse(VALID_UPSTREAM), required=True, upstream=True) == []

    # Missing custom hooks when required.
    minimal = _parse(
        """\
[project]
name = "repoutils"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
"""
    )
    found = problems(minimal, required=True, upstream=True)
    assert any("[tool.hatch.metadata.hooks.custom]` is missing" in item for item in found)
    assert any("[tool.hatch.build.hooks.custom]` is missing" in item for item in found)
    # Upstream doesn't require repoutils==<version> in [build-system] requires.
    assert not any("repoutils==<version>" in item for item in found)

    # Wrong paths in custom hooks when required.
    wrong_paths = _parse(
        VALID_UPSTREAM.replace("src/repoutils/readme_hook.py", "other.py").replace(
            "src/repoutils/build_info_hook.py", "other2.py"
        )
    )
    found = problems(wrong_paths, required=True, upstream=True)
    assert any('must set `path = "src/repoutils/readme_hook.py"`' in item for item in found)
    assert any('must set `path = "src/repoutils/build_info_hook.py"`' in item for item in found)

    # Using entry-point hooks in repoutils itself is forbidden.
    entry_points = _parse(
        """\
[project]
name = "repoutils"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.metadata.hooks.repoutils-readme]

[tool.hatch.build.hooks.repoutils-build-info]
file = "src/repoutils/build_info.json"
"""
    )
    found = problems(entry_points, required=True, upstream=True)
    assert any("repoutils-readme]` can't be used in `repoutils` itself" in item for item in found)
    assert any("repoutils-build-info]` can't be used in `repoutils` itself" in item for item in found)

    # Upstream with missing file option in custom build hook.
    no_file = _parse(VALID_UPSTREAM.replace('file = "src/repoutils/build_info.json"', ""))
    assert problems(no_file, required=True, upstream=True) == [
        "`[tool.hatch.build.hooks.custom]` must set `file` to a non-empty path."
    ]

    # Upstream without pypi-publication and unrelated custom hooks passes.
    optional_custom = _parse(
        """\
[project]
name = "repoutils"

[tool.hatch.metadata.hooks.custom]
path = "other.py"

[tool.hatch.build.hooks.custom]
path = "other2.py"
"""
    )
    assert problems(optional_custom, required=False, upstream=True) == []
    assert problems({"project": {"name": "repoutils"}, "tool": {"other": {}}}, required=False, upstream=True) == []
    assert problems({"tool": {"hatch": {"metadata": {}, "build": {}}}}, required=False, upstream=False) == []


def test_upstream_missing_build_system_does_not_ask_for_repoutils_pin() -> None:
    data = _parse(VALID_UPSTREAM)
    del data["build-system"]
    found = problems(data, required=True, upstream=True)
    assert found == ['`[build-system]` is missing; it must set `build-backend = "hatchling.build"`.']


def test_malformed_tables_and_lists_are_reported_cleanly() -> None:
    assert problems({"tool": "bad"}, required=False, upstream=False) == ["`[tool]` isn't a table."]
    assert problems({"tool": {"hatch": "bad"}}, required=False, upstream=False) == ["`[tool.hatch]` isn't a table."]
    assert problems({"tool": {"hatch": {"metadata": "bad", "build": "bad"}}}, required=False, upstream=False) == [
        "`[tool.hatch.metadata]` isn't a table.",
        "`[tool.hatch.build]` isn't a table.",
    ]
    assert problems(
        {"tool": {"hatch": {"metadata": {"hooks": "bad"}, "build": {"hooks": "bad"}}}},
        required=False,
        upstream=False,
    ) == [
        "`[tool.hatch.metadata.hooks]` isn't a table.",
        "`[tool.hatch.build.hooks]` isn't a table.",
    ]
    assert problems(
        {
            "tool": {
                "hatch": {
                    "metadata": {"hooks": {"repoutils-readme": "bad"}},
                    "build": {"hooks": {"repoutils-build-info": "bad"}},
                }
            }
        },
        required=False,
        upstream=False,
    ) == [
        "`[tool.hatch.metadata.hooks.repoutils-readme]` isn't a table.",
        "`[tool.hatch.build.hooks.repoutils-build-info]` isn't a table.",
    ]
    assert problems(
        {
            "tool": {
                "hatch": {
                    "metadata": {"hooks": {"custom": "bad"}},
                    "build": {"hooks": {"custom": "bad"}},
                }
            }
        },
        required=False,
        upstream=True,
    ) == [
        "`[tool.hatch.metadata.hooks.custom]` isn't a table.",
        "`[tool.hatch.build.hooks.custom]` isn't a table.",
    ]
    assert problems({"project": "bad"}, required=False, upstream=False) == ["`[project]` isn't a table."]
    assert problems({"project": {"dynamic": "readme"}}, required=False, upstream=False) == [
        "`[project] dynamic` isn't a list."
    ]
    data = _parse(VALID_DOWNSTREAM)
    data["build-system"]["requires"] = "repoutils==0.6.0"
    assert problems(data, required=True, upstream=False) == ["`[build-system] requires` isn't a list."]


@pytest.mark.parametrize(
    "malformed",
    [
        {"project": "bad"},
        {"project": {"dependencies": "bad", "optional-dependencies": ["bad"]}},
        {"dependency-groups": ["bad"]},
    ],
)
def test_pin_check_ignores_malformed_dependencies(malformed: dict[str, object]) -> None:
    data = _parse(VALID_DOWNSTREAM)
    data.update(malformed)
    found = problems(data, required=False, upstream=False)
    assert not any("requires" in problem for problem in found)


@pytest.mark.parametrize("exit_zero", [False, True])
def test_main_and_run_exit_zero_on_broken_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], exit_zero: bool
) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "example"\ndynamic = ["readme"]\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    argv = ["--exit-zero"] if exit_zero else []
    assert run(argv) == (0 if exit_zero else 1)
    out = capsys.readouterr().out
    assert "build-hook problems" in out
    assert check_build_hooks.DOCS in out


@pytest.mark.parametrize("exit_zero", [False, True])
def test_main_fails_on_missing_pyproject_even_with_exit_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], exit_zero: bool
) -> None:
    assert main(exit_zero=exit_zero, root=tmp_path) == 1
    assert "repoutils check-build-hooks:" in capsys.readouterr().err


@pytest.mark.parametrize("exit_zero", [False, True])
def test_main_fails_on_unreadable_pyproject_even_with_exit_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], exit_zero: bool
) -> None:
    (tmp_path / "pyproject.toml").mkdir()
    assert main(exit_zero=exit_zero, root=tmp_path) == 1
    assert "repoutils check-build-hooks:" in capsys.readouterr().err


@pytest.mark.parametrize("exit_zero", [False, True])
@pytest.mark.parametrize(
    "content",
    [
        b"[project\n",
        b'[project]\nname = "\xff"\n',
        b'[tool.repoutils]\nfeatures = ["unknown"]\n',
    ],
)
def test_main_raises_config_error_even_with_exit_zero(tmp_path: Path, exit_zero: bool, content: bytes) -> None:
    (tmp_path / "pyproject.toml").write_bytes(content)
    with pytest.raises(config.ConfigError):
        main(exit_zero=exit_zero, root=tmp_path)


@pytest.mark.parametrize("upstream", [False, True])
def test_build_info_hook_disabled_by_default_counts_as_missing(upstream: bool) -> None:
    data = _parse(VALID_UPSTREAM if upstream else VALID_DOWNSTREAM)
    hooks = data["tool"]["hatch"]["build"]["hooks"]
    table = "custom" if upstream else "repoutils-build-info"
    hooks[table]["enable-by-default"] = False
    assert problems(data, required=True, upstream=upstream) == [
        f"`[tool.hatch.build.hooks.{table}]` sets `enable-by-default = false`, so an ordinary build skips it."
    ]
    assert problems(data, required=False, upstream=upstream) == []
