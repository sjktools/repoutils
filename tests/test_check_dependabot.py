import subprocess
from pathlib import Path

import pytest

from repoutils import config
from repoutils.block_yaml import parse
from repoutils.commands.check_dependabot import labels, main, problems

ROOT = Path(__file__).resolve().parent.parent
LABELS = ["dependencies", "type:maintenance"]
PYPROJECT = """\
[[tool.repoutils.labels]]
name = "dependencies"

[[tool.repoutils.labels]]
name = "Type:Maintenance"
"""
STANDARD = """\
version: 2
updates:
  - package-ecosystem: github-actions
    directory: /
    ignore:
      - dependency-name: "sjktools/repoutils*"
    labels: [dependencies, "type:maintenance"]
  - package-ecosystem: uv
    directory: /
    ignore:
      - dependency-name: repoutils
    labels:
      - dependencies
      - type:maintenance
"""
DOCKER = """\
  - package-ecosystem: docker
    directories: [/, /deploy]
    groups:
      images:
        group-by: dependency-name
    ignore:
      - dependency-name: "astral-sh/uv"
    labels: [dependencies, type:maintenance]
"""


def check(text: str, dockerfiles: list[str] | None = None, required: list[str] | None = None) -> list[str]:
    return problems(parse(text), LABELS if required is None else required, dockerfiles or [])


def git_repo(root: Path, dependabot: str | None = STANDARD, pyproject: str = PYPROJECT) -> Path:
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "pyproject.toml").write_text(pyproject)
    if dependabot is not None:
        (root / ".github").mkdir()
        (root / ".github" / "dependabot.yml").write_text(dependabot)
    return root


def test_repoutils_own_config_meets_the_standard() -> None:
    assert main(root=ROOT) == 0


def test_standard_passes() -> None:
    assert check(STANDARD) == []
    assert check(STANDARD + DOCKER, ["Dockerfile"]) == []
    # A docker update isn't needed without a Dockerfile, but is still checked.
    assert check(STANDARD + DOCKER) == []


def test_missing_updates() -> None:
    assert check("version: 2\nupdates: []\n", ["Dockerfile", "a/Dockerfile.dev"]) == [
        "It has no `github-actions` update.",
        "It has no `uv` update.",
        "It has no `docker` update, which `Dockerfile` (and 1 more) needs.",
    ]
    assert check(STANDARD, ["Dockerfile"]) == ["It has no `docker` update, which `Dockerfile` needs."]


@pytest.mark.parametrize("text", ["version: 2\n", "", "- a\n", "updates: x\n"])
def test_no_updates_list(text: str) -> None:
    assert check(text) == ["It has no `updates` list."]


def test_update_without_ecosystem() -> None:
    assert check(STANDARD + "  - directory: /\n  - x\n") == [
        "Update 3 has no `package-ecosystem`.",
        "Update 4 has no `package-ecosystem`.",
    ]


def test_missing_labels() -> None:
    text = STANDARD.replace('labels: [dependencies, "type:maintenance"]', "labels: [Dependencies]")
    text = text.replace("      - type:maintenance\n", "").replace("      - dependencies\n", "")
    text += "  - package-ecosystem: npm\n    directory: /web\n"
    assert check(text) == [
        "The `github-actions` update for `/` doesn't apply the label `type:maintenance`.",
        "The `uv` update for `/` doesn't apply the labels `dependencies`, `type:maintenance`.",
        "The `npm` update for `/web` doesn't apply the labels `dependencies`, `type:maintenance`.",
    ]
    assert check(text, required=["dependencies"]) == [
        "The `uv` update for `/` doesn't apply the label `dependencies`.",
        "The `npm` update for `/web` doesn't apply the label `dependencies`.",
    ]


def test_missing_ignores() -> None:
    text = STANDARD.replace('"sjktools/repoutils*"', "sjktools/repoutils").replace(
        "      - dependency-name: repoutils\n", "      - dependency-name: repoutils\n        versions: ['>=1']\n"
    )
    docker = DOCKER.replace('    ignore:\n      - dependency-name: "astral-sh/uv"\n', "")
    assert check(text + docker, ["Dockerfile"]) == [
        "The `github-actions` update for `/` doesn't ignore `sjktools/repoutils*`,"
        " as `downstream bump` moves repoutils' actions with the package.",
        "The `uv` update for `/` ignores only some updates of `repoutils`, with `versions` or `update-types`,"
        " but must ignore all of them, as `downstream bump` bumps the package with its actions.",
        "The `docker` update for `/`, `/deploy` doesn't ignore `astral-sh/uv`,"
        " as Bump uv bumps the uv image with the project's uv.",
    ]


def test_an_ignore_of_all_updates_counts_beside_one_of_some() -> None:
    text = STANDARD.replace(
        "      - dependency-name: repoutils\n",
        "      - dependency-name: repoutils\n        update-types: [x]\n      - dependency-name: repoutils\n",
    )
    assert check(text) == []


def test_every_update_of_an_ecosystem_is_checked() -> None:
    text = STANDARD + (
        "  - package-ecosystem: uv\n    directory: /sub\n    ignore: x\n    labels: [dependencies, type:maintenance]\n"
    )
    assert check(text) == [
        "The `uv` update for `/sub` doesn't ignore `repoutils`,"
        " as `downstream bump` bumps the package with its actions."
    ]


GROUPED = STANDARD.replace(
    '    directory: /\n    ignore:\n      - dependency-name: "sjktools',
    '    directories: {directories}\n{groups}    ignore:\n      - dependency-name: "sjktools',
)
UNGROUPED = (
    "The `github-actions` update for {shown} must have one group, whose only setting is"
    " `group-by: dependency-name`, or Dependabot can open a pull request for each directory that a bump changes."
)


@pytest.mark.parametrize("directories", ["[/]", "[/, /.github/actions/a]", '["/", "/.github/actions/*"]'])
def test_several_directories_need_a_group_by_dependency_name(directories: str) -> None:
    by_name = "    groups:\n      actions:\n        group-by: dependency-name\n"
    assert check(GROUPED.format(directories=directories, groups=by_name)) == []


@pytest.mark.parametrize(
    ("directories", "shown"),
    [("[/, /a]", "`/`, `/a`"), ("[/.github/actions/*]", "`/.github/actions/*`"), ("[/a?]", "`/a?`")],
)
@pytest.mark.parametrize(
    "groups",
    [
        "",
        "    groups: x\n",
        "    groups:\n      actions:\n        patterns: ['*']\n",
        "    groups:\n      actions:\n        group-by: dependency-name\n        patterns: [a*]\n",
        "    groups:\n      actions:\n        group-by: other\n",
        # Dependabot puts a dependency in the first group that matches it.
        "    groups:\n      all:\n        patterns: ['*']\n      actions:\n        group-by: dependency-name\n",
        "    groups:\n      actions:\n        group-by: dependency-name\n      some:\n        patterns: [a*]\n",
    ],
)
def test_several_directories_without_a_group_by_dependency_name(directories: str, shown: str, groups: str) -> None:
    text = GROUPED.format(directories=directories, groups=groups)
    assert check(text) == [UNGROUPED.format(shown=shown)]


def test_labels_setting(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    assert labels(tmp_path) == LABELS
    (tmp_path / "pyproject.toml").write_text(PYPROJECT + "[tool.repoutils.dependabot]\nlabels = ['DEPENDENCIES']\n")
    assert labels(tmp_path) == ["DEPENDENCIES"]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            "",
            "Dependabot's standard labels 'dependencies', 'type:maintenance' aren't defined in"
            " [[tool.repoutils.labels]]: define them there, or list labels that it defines"
            " in [tool.repoutils.dependabot] labels",
        ),
        (
            PYPROJECT + "[tool.repoutils.dependabot]\nlabels = ['dependencies', 'other']\n",
            "[tool.repoutils.dependabot] labels has 'other', which isn't defined in [[tool.repoutils.labels]]:"
            " define it there, or change [tool.repoutils.dependabot] labels",
        ),
        (
            PYPROJECT + "[tool.repoutils.dependabot]\nlabels = []\n",
            "[tool.repoutils.dependabot] labels must list at least one label, and no empty one",
        ),
        (
            PYPROJECT + "[tool.repoutils.dependabot]\nlabels = [' ']\n",
            "[tool.repoutils.dependabot] labels must list at least one label, and no empty one",
        ),
    ],
)
def test_bad_labels_setting(tmp_path: Path, text: str, message: str) -> None:
    (tmp_path / "pyproject.toml").write_text(text)
    with pytest.raises(config.ConfigError) as error:
        labels(tmp_path)
    assert str(error.value) == message


def test_main_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = git_repo(tmp_path)
    assert main(root=root) == 0
    assert capsys.readouterr().out == "`.github/dependabot.yml` has the standard updates, labels, ignores and groups.\n"


def test_main_reads_the_yaml_extension(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = git_repo(tmp_path)
    (root / ".github" / "dependabot.yml").rename(root / ".github" / "dependabot.yaml")
    assert main(root=root) == 0
    assert "`.github/dependabot.yaml` has" in capsys.readouterr().out


def test_main_finds_tracked_dockerfiles(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = git_repo(tmp_path)
    (root / "app").mkdir()
    (root / "app" / "Dockerfile.prod").write_text("FROM scratch\n")
    # An untracked Dockerfile doesn't count.
    (root / "Dockerfile").write_text("FROM scratch\n")
    assert main(root=root) == 0
    capsys.readouterr()
    subprocess.run(["git", "add", "app/Dockerfile.prod"], cwd=root, check=True)
    assert main(root=root) == 1
    out = capsys.readouterr().out
    assert "- It has no `docker` update, which `app/Dockerfile.prod` needs.\n" in out
    assert "docs/dependabot.md#checking-the-dependabot-configuration" in out
    assert main(exit_zero=True, root=root) == 0


def test_main_without_a_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = git_repo(tmp_path, dependabot=None)
    assert main(root=root) == 1
    assert "- There's no `.github/dependabot.yml`.\n" in capsys.readouterr().out
    assert main(exit_zero=True, root=root) == 0


def test_unreadable_config_fails_even_with_exit_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = git_repo(tmp_path, dependabot="updates:\n  - a: &x 1\n")
    assert main(exit_zero=True, root=root) == 1
    assert capsys.readouterr().err.startswith("repoutils check-dependabot: ")
    (root / ".github" / "dependabot.yml").write_bytes(b"\xff\n")
    assert main(exit_zero=True, root=root) == 1
    assert "can't decode" in capsys.readouterr().err


def test_git_failure_fails_even_with_exit_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "pyproject.toml").write_text(PYPROJECT)
    # Not a Git repository: put a ceiling on the search so a parent repository isn't found.
    root = tmp_path / "not-a-repo"
    root.mkdir()
    (root / "pyproject.toml").write_text(PYPROJECT)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        assert main(exit_zero=True, root=root) == 1
    assert capsys.readouterr().err.startswith("repoutils check-dependabot: git ls-files failed: ")
