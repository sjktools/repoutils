import re
from pathlib import Path
from typing import Any

import pytest

from repoutils import block_yaml, config
from repoutils.commands.check_workflows import (
    Settings,
    concurrency_problems,
    env_problems,
    extras,
    jactionlint_problems,
    main,
    permissions_problems,
    problems,
    used_actions,
    workflow_name,
)
from repoutils.config import GITHUB_RELEASES
from repoutils.workflows import workflow_jobs
from repoutils.workflows_standard import (
    BY_FILE,
    DOWNSTREAMS_SOURCE,
    GITHUB_RELEASES_SOURCE,
    JACTIONLINT,
    JACTIONLINT_FILE,
    JACTIONLINT_SOURCE,
    PYPI_PUBLICATION,
    REPOSITORY,
    WORKFLOWS,
    Workflow,
    pull_request_group,
)

ROOT = Path(__file__).resolve().parent.parent
FEATURES = frozenset(config.FEATURES) | {GITHUB_RELEASES}
ALL_FEATURES = Settings(features=FEATURES)
CONCURRENCY = (
    "concurrency:\n"
    "  group: ${{ github.event_name == 'pull_request'"
    " && format('ci.yml-{0}', github.event.pull_request.number) || github.run_id }}\n"
    "  cancel-in-progress: true\n"
)
CI = BY_FILE["ci.yml"].concurrency
ENV = 'env:\n  PYTHONUNBUFFERED: "1"\n'
PERMISSIONS = "permissions: {}\n"


CHECKOUT = "      - uses: actions/checkout@v7.0.1\n        with:\n          fetch-depth: 0\n"


def concurrency_block(standard: tuple[tuple[str, str], ...]) -> str:
    return "concurrency:\n" + "".join(f"  {key}: {value}\n" for key, value in standard) if standard else ""


def write_workflow(
    root: Path,
    workflow: Workflow,
    features: frozenset[str],
    skip: str = "",
    jobs: tuple[str, ...] = (),
    shallow: str = "",
) -> None:
    """Write a minimal copy of workflow that meets the standard, but without the action skip,
    with the standard jobs and jobs (the first job has the steps). Each job that needs the full
    history checks out with it, but for the job shallow."""

    def checkout(job: str) -> str:
        return CHECKOUT if job in workflow.full_history and job != shallow else ""

    steps = "".join(
        f"      - uses: {REPOSITORY}/.github/actions/{action}@v1.0.0\n"
        for action in workflow.standard_actions(features)
        if action != skip
    )
    path = root / ".github" / "workflows" / workflow.file
    path.parent.mkdir(parents=True, exist_ok=True)
    first, *rest = (*workflow.standard_jobs(features), *jobs) or ("job",)
    others = "".join(
        f"  {job}:\n    runs-on: ubuntu-latest\n" + (f"    steps:\n{checkout(job)}" if checkout(job) else "")
        for job in rest
    )
    concurrency = concurrency_block(workflow.concurrency)
    top = f"name: {workflow.name}\non: push\n{concurrency}{PERMISSIONS}{ENV}"
    path.write_text(f"{top}jobs:\n  {first}:\n    steps:\n{checkout(first)}{steps}{others}")


def write_standard(root: Path, features: frozenset[str] = FEATURES) -> None:
    for workflow in WORKFLOWS:
        if workflow.feature is None or workflow.feature in features:
            write_workflow(root, workflow, features)
    (root / JACTIONLINT_FILE).write_text(JACTIONLINT)


def test_repoutils_own_workflows_meet_the_standard() -> None:
    assert problems(ROOT, Settings.from_config(ROOT)) == []


def test_repoutils_own_workflows_have_the_standard_jobs() -> None:
    settings = Settings.from_config(ROOT)
    found: dict[str, list[str]] = {}
    for job in workflow_jobs(ROOT):
        found.setdefault(job.file, []).append(job.id)
    # test-macos is repoutils' own, and so is create, which tests `repoutils create`.
    found["ci.yml"].remove("test-macos")
    found["ci.yml"].remove("create")
    assert found == {workflow.file: list(workflow.standard_jobs(settings.features)) for workflow in settings.standard()}
    assert extras(ROOT, settings) == [
        "`.github/workflows/ci.yml` (CI) has more jobs than the standard: `test-macos`, `create`"
    ]


def test_repoutils_own_ruleset_requires_check_and_build_and_test_macos() -> None:
    """main's ruleset names test-macos, which tests the latest Python only, but no job of ci.yml's test matrix.

    check-and-build waits for the matrix and fails unless every job of it succeeded, so it stands for them.
    """
    workflow: Any = block_yaml.parse((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    versions = jobs["test"]["strategy"]["matrix"]["python-version"]
    macos = jobs["test-macos"]
    assert macos["name"] == f"test (macos-latest, {versions[-1]})"
    assert macos["if"] == (
        "${{ vars.MACOS_CI != 'false' && !cancelled() && "
        "!(needs.dependabot-fix.result == 'success' && needs.dependabot-fix.outputs.head) }}"
    )
    python_versions = [
        step["with"]["python-version"] for step in macos["steps"] if "python-version" in step.get("with", {})
    ]
    assert python_versions == [versions[-1]]
    build = jobs["build"]
    assert "test" in build["needs"]
    assert build["if"] == "${{ !cancelled() && needs.dependabot-push.result != 'success' }}"
    assert "test-macos" not in build["needs"]
    assert build["steps"][0]["if"] == "${{ needs.test.result != 'success' }}"
    assert build["steps"][0]["run"].rstrip().endswith("exit 1")
    rules = config.read_pyproject(ROOT / "pyproject.toml")["tool"]["repoutils"]["rulesets"]["main"]["rules"]
    required = [check["context"] for check in rules["required-status-checks"]["required-status-checks"]]
    assert [context for context in required if context.startswith("test (")] == [macos["name"]]
    assert build["name"] in required


def test_repoutils_own_jactionlint_config_is_the_standard() -> None:
    assert (ROOT / JACTIONLINT_FILE).read_text(encoding="utf-8") == JACTIONLINT


def test_jactionlint_config_may_differ_in_comments_and_whitespace(tmp_path: Path) -> None:
    (tmp_path / ".github").mkdir()
    (tmp_path / JACTIONLINT_FILE).write_text(
        "# Our own words.\n\nprofile:   default  # the default\nrules:\n    unpinned-uses: 'off'\n"
    )
    assert jactionlint_problems(tmp_path) == []


@pytest.mark.parametrize(
    "text",
    [
        "profile: correctness\nrules:\n  unpinned-uses: off\n",
        "profile: default\n",
        # The indented # line is part of the block scalar, which block_yaml doesn't keep exactly.
        "profile: |-\n  default\n  # literal content\nrules:\n  unpinned-uses: off\n",
        "profile: default\nrules:\n  unpinned-uses: off\n  artipacked: off\n",
        "",
    ],
)
def test_jactionlint_config_must_have_the_standard_contents(tmp_path: Path, text: str) -> None:
    (tmp_path / ".github").mkdir()
    (tmp_path / JACTIONLINT_FILE).write_text(text)
    assert jactionlint_problems(tmp_path) == [
        "`.github/jactionlint.yaml` differs from the standard, other than in comments, whitespace and quoting."
        f" Copy it from {JACTIONLINT_SOURCE}."
    ]


def test_missing_jactionlint_config(tmp_path: Path) -> None:
    write_standard(tmp_path)
    (tmp_path / JACTIONLINT_FILE).unlink()
    assert problems(tmp_path, ALL_FEATURES) == [
        "There's no `.github/jactionlint.yaml`, which `just lint-workflows` runs jactionlint with."
        f" Copy it from {JACTIONLINT_SOURCE}."
    ]


def test_unparsable_jactionlint_config_fails_even_with_exit_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_standard(tmp_path, frozenset())
    (tmp_path / JACTIONLINT_FILE).write_text("profile: default\n\trules: {}\n")
    assert main(exit_zero=True, root=tmp_path) == 1
    assert (
        capsys.readouterr().err == "repoutils check-workflows: .github/jactionlint.yaml: line 2: a tab in the indent\n"
    )


def test_unreadable_jactionlint_config_fails_even_with_exit_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_standard(tmp_path, frozenset())
    (tmp_path / JACTIONLINT_FILE).write_bytes(b"profile: \xff\n")
    assert main(exit_zero=True, root=tmp_path) == 1
    assert ".github/jactionlint.yaml: invalid start byte" in capsys.readouterr().err


def test_extras(tmp_path: Path) -> None:
    settings = Settings(features=frozenset({PYPI_PUBLICATION}), omit=frozenset({"bump-uv.yml"}))
    write_standard(tmp_path, settings.features)
    write_workflow(tmp_path, BY_FILE["ci.yml"], settings.features, jobs=("deploy", "lint"))
    workflows = tmp_path / ".github" / "workflows"
    (workflows / "deploy.yaml").write_text("name: Deploy\non: push\njobs:\n  ship:\n    runs-on: x\n")
    (workflows / "empty.yml").write_text("on: push\n")
    (workflows / "actions.lock").write_text("not a workflow\n")
    write_workflow(tmp_path, BY_FILE["bump-downstream.yml"], FEATURES)
    write_workflow(tmp_path, BY_FILE["bump-github-releases.yml"], FEATURES)
    assert extras(tmp_path, settings) == [
        "`.github/workflows/bump-downstream.yml` (Bump downstream), standard only with the `downstreams`"
        " feature: `plan`, `bump`, `push`, `finish`",
        "`.github/workflows/bump-github-releases.yml` (Bump GitHub releases), standard only with a table in"
        " [tool.repoutils.github-releases]: `bump`",
        "`.github/workflows/bump-uv.yml` (Bump uv), which [tool.repoutils.workflows] omit lists: `bump`, `push`",
        "`.github/workflows/ci.yml` (CI) has more jobs than the standard: `deploy`, `lint`",
        "`.github/workflows/deploy.yaml` (Deploy): `ship`",
        "`.github/workflows/empty.yml`, with no jobs that the command can read",
    ]
    # The release job is standard only with pypi-publication.
    assert "`.github/workflows/ci.yml` (CI) has more jobs than the standard: `release`, `deploy`, `lint`" in extras(
        tmp_path, Settings()
    )


def test_main_lists_extras(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_standard(tmp_path, frozenset())
    assert main(root=tmp_path, show_extras=True) == 0
    assert capsys.readouterr().out.endswith("\nThe workflows have nothing beyond the standard.\n")
    (tmp_path / ".github" / "workflows" / "deploy.yml").write_text(
        f"name: Deploy\n{PERMISSIONS}{ENV}jobs:\n  ship:\n    a: b\n"
    )
    assert main(root=tmp_path) == 0
    assert "Deploy" not in capsys.readouterr().out
    assert main(root=tmp_path, show_extras=True) == 0
    assert capsys.readouterr().out.endswith(
        "\nThe workflows have more than the standard:\n- `.github/workflows/deploy.yml` (Deploy): `ship`\n"
    )
    # The extras never change the exit code, which the problems decide.
    (tmp_path / ".github" / "workflows" / "bump-uv.yml").unlink()
    assert main(root=tmp_path, show_extras=True) == 1
    out = capsys.readouterr().out
    assert "- There's no `.github/workflows/bump-uv.yml` (Bump uv)." in out
    assert out.endswith("- `.github/workflows/deploy.yml` (Deploy): `ship`\n")
    assert main(exit_zero=True, root=tmp_path, show_extras=True) == 0


def test_unreadable_extra_workflow_fails_even_with_exit_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The command reads every workflow, for the layout of its jobs.
    write_standard(tmp_path, frozenset())
    (tmp_path / ".github" / "workflows" / "deploy.yml").write_bytes(b"name: \xff\n")
    assert main(exit_zero=True, root=tmp_path) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("repoutils check-workflows: ")
    assert captured.out == ""


def test_missing_and_omitted_jobs(tmp_path: Path) -> None:
    write_standard(tmp_path)
    ci = BY_FILE["ci.yml"]
    path = tmp_path / ".github" / "workflows" / "ci.yml"
    path.write_text(
        path.read_text().replace("  coverage:\n", "  coverage-report:\n").replace("  release:\n", "  rel:\n")
    )
    assert problems(tmp_path, ALL_FEATURES) == [
        "`.github/workflows/ci.yml` has no `coverage` job.",
        "`.github/workflows/ci.yml` has no `release` job.",
    ]
    settings = Settings(features=FEATURES, omit_jobs=(("ci.yml", frozenset({"coverage", "release"})),))
    assert problems(tmp_path, settings) == []
    assert settings.jobs(ci) == [job for job in ci.standard_jobs(FEATURES) if job not in {"coverage", "release"}]


def test_jobs_must_be_in_block_style(tmp_path: Path) -> None:
    write_standard(tmp_path)
    workflows = tmp_path / ".github" / "workflows"
    path = workflows / "fix.yml"
    path.write_text(path.read_text().replace("jobs:\n  fix:\n", "jobs:\n  extra: {runs-on: x}\n  fix:\n"))
    (workflows / "deploy.yml").write_text(f"name: Deploy\n{PERMISSIONS}{ENV}jobs: {{ship: {{runs-on: x}}}}\n")
    uv = concurrency_block(BY_FILE["bump-uv.yml"].concurrency)
    (workflows / "bump-uv.yml").write_text(f"name: Bump uv\n{uv}{PERMISSIONS}{ENV}jobs: {{bump: {{}}, push: {{}}}}\n")
    assert problems(tmp_path, ALL_FEATURES) == [
        "`.github/workflows/bump-uv.yml` has no top-level `jobs:` on a line of its own, with its jobs in block style"
        " under it.",
        "`.github/workflows/deploy.yml` has no top-level `jobs:` on a line of its own, with its jobs in block style"
        " under it.",
        "`.github/workflows/fix.yml` writes the job `extra` as a flow mapping, on one line.",
        # bump-uv.yml's jobs can't be read, so the command reports no missing job of it.
        "`.github/workflows/bump-uv.yml` doesn't use the `uv-bump` action.",
        "`.github/workflows/bump-uv.yml` doesn't use the `uv-bump-push` action.",
    ]


def test_standard_workflows_pass(tmp_path: Path) -> None:
    write_standard(tmp_path)
    assert problems(tmp_path, ALL_FEATURES) == []


def test_missing_workflow(tmp_path: Path) -> None:
    write_standard(tmp_path)
    (tmp_path / ".github" / "workflows" / "fix.yml").unlink()
    assert problems(tmp_path, ALL_FEATURES) == ["There's no `.github/workflows/fix.yml` (PR Fixes)."]


def test_wrong_and_missing_name(tmp_path: Path) -> None:
    write_standard(tmp_path)
    workflows = tmp_path / ".github" / "workflows"
    path = workflows / "ci.yml"
    path.write_text(path.read_text().replace("name: CI", "name: 'Build'  # old name"))
    path = workflows / "fix.yml"
    path.write_text(path.read_text().replace("name: PR Fixes\n", "# name: PR Fixes\n"))
    assert problems(tmp_path, ALL_FEATURES) == [
        "`.github/workflows/ci.yml` is named `Build`, not `CI`.",
        "`.github/workflows/fix.yml` has no `name`, not `PR Fixes`.",
    ]


def test_missing_action(tmp_path: Path) -> None:
    write_standard(tmp_path)
    write_workflow(tmp_path, BY_FILE["fix.yml"], frozenset(), skip="autofix-merge")
    assert problems(tmp_path, ALL_FEATURES) == ["`.github/workflows/fix.yml` doesn't use the `autofix-merge` action."]


def test_feature_decides_workflows_and_actions(tmp_path: Path) -> None:
    write_standard(tmp_path, frozenset())
    assert problems(tmp_path, Settings()) == []
    assert problems(tmp_path, ALL_FEATURES) == [
        "`.github/workflows/ci.yml` doesn't use the `release-tag` action.",
        "`.github/workflows/ci.yml` doesn't use the `take-screenshots` action.",
        "`.github/workflows/ci.yml` doesn't use the `post-screenshots` action.",
        "`.github/workflows/ci.yml` has no `release` job.",
        "`.github/workflows/ci.yml` has no `screenshots` job.",
        "`.github/workflows/ci.yml` has no `post-screenshots` job.",
        "There's no `.github/workflows/publish-pypi.yml` (Publish).",
        "There's no `.github/workflows/bump-version.yml` (Bump Version).",
        "There's no `.github/workflows/testpypi-comment.yml` (TestPyPI comment).",
        "There's no `.github/workflows/attestations.yml` (Attestations).",
        f"There's no `.github/workflows/bump-downstream.yml` (Bump downstream). Copy it from {DOWNSTREAMS_SOURCE}.",
        f"There's no `.github/workflows/upgrade-issues.yml` (Upgrade issues). Copy it from {DOWNSTREAMS_SOURCE}.",
        "There's no `.github/workflows/bump-github-releases.yml` (Bump GitHub releases)."
        f" Copy it from {GITHUB_RELEASES_SOURCE}.",
    ]


def test_screenshots_feature_needs_its_action_and_jobs_in_ci(tmp_path: Path) -> None:
    # repoutils takes no screenshots, so its own workflows can't show this feature.
    screenshots = frozenset({"screenshots"})
    write_standard(tmp_path, frozenset())
    assert problems(tmp_path, Settings(screenshots)) == [
        "`.github/workflows/ci.yml` doesn't use the `take-screenshots` action.",
        "`.github/workflows/ci.yml` doesn't use the `post-screenshots` action.",
        "`.github/workflows/ci.yml` has no `screenshots` job.",
        "`.github/workflows/ci.yml` has no `post-screenshots` job.",
    ]
    write_standard(tmp_path, screenshots)
    assert problems(tmp_path, Settings(screenshots)) == []


def test_github_releases_tables_need_the_bump_workflow(tmp_path: Path) -> None:
    # repoutils pins no releases, so its own workflows can't show this.
    write_standard(tmp_path, frozenset())
    assert problems(tmp_path, Settings.from_config(tmp_path)) == []
    (tmp_path / "pyproject.toml").write_text(
        "[tool.repoutils.github-releases.sonarlint]\n"
        'repo = "SonarSource/sonarlint-vscode"\nfile = "sonarlint.toml"\nassets = ["*.vsix"]\n'
    )
    settings = Settings.from_config(tmp_path)
    assert settings.features == {GITHUB_RELEASES}
    assert problems(tmp_path, settings) == [
        "There's no `.github/workflows/bump-github-releases.yml` (Bump GitHub releases)."
        f" Copy it from {GITHUB_RELEASES_SOURCE}."
    ]
    write_workflow(tmp_path, BY_FILE["bump-github-releases.yml"], settings.features, skip="github-releases-bump")
    assert problems(tmp_path, settings) == [
        "`.github/workflows/bump-github-releases.yml` doesn't use the `github-releases-bump` action."
    ]
    write_workflow(tmp_path, BY_FILE["bump-github-releases.yml"], settings.features)
    assert problems(tmp_path, settings) == []


def test_github_releases_is_not_a_feature_to_list(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.repoutils]\nfeatures = ["github-releases"]\n')
    with pytest.raises(config.ConfigError, match="unknown 'github-releases'"):
        Settings.from_config(tmp_path)


def test_downstreams_feature_needs_the_bump_workflow(tmp_path: Path) -> None:
    # Not repoutils, so its workflows must use the actions by repository and tag.
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "exolot"\n[tool.repoutils]\nfeatures = ["pypi-publication", "downstreams"]\n'
    )
    settings = Settings.from_config(tmp_path)
    write_standard(tmp_path, frozenset({"pypi-publication"}))
    assert problems(tmp_path, settings) == [
        f"There's no `.github/workflows/bump-downstream.yml` (Bump downstream). Copy it from {DOWNSTREAMS_SOURCE}.",
        f"There's no `.github/workflows/upgrade-issues.yml` (Upgrade issues). Copy it from {DOWNSTREAMS_SOURCE}.",
    ]
    write_workflow(tmp_path, BY_FILE["bump-downstream.yml"], settings.features, skip="downstream-finish")
    write_workflow(tmp_path, BY_FILE["upgrade-issues.yml"], settings.features)
    assert problems(tmp_path, settings) == [
        "`.github/workflows/bump-downstream.yml` doesn't use the `downstream-finish` action."
    ]
    write_workflow(tmp_path, BY_FILE["bump-downstream.yml"], settings.features)
    assert problems(tmp_path, settings) == []
    # bump and push check that a release contains the commit of a pin they move.
    for job in ("plan", "bump", "push"):
        write_workflow(tmp_path, BY_FILE["bump-downstream.yml"], settings.features, shallow=job)
        assert problems(tmp_path, settings) == [
            f"`.github/workflows/bump-downstream.yml`'s `{job}` job doesn't check out with `fetch-depth: 0`,"
            " so its checkout lacks the history it needs."
        ]
    write_workflow(tmp_path, BY_FILE["bump-downstream.yml"], settings.features)
    path = tmp_path / ".github/workflows/bump-downstream.yml"
    path.write_text(path.read_text().replace("fetch-depth: 0", "'fetch-depth': \"0\""))
    assert problems(tmp_path, settings) == []
    path.write_text(path.read_text().replace('"0"', "1"))
    assert len(problems(tmp_path, settings)) == 3
    write_workflow(tmp_path, BY_FILE["bump-downstream.yml"], settings.features)
    write_workflow(tmp_path, BY_FILE["upgrade-issues.yml"], settings.features, skip="downstream-upgrade-issues")
    assert problems(tmp_path, settings) == [
        "`.github/workflows/upgrade-issues.yml` doesn't use the `downstream-upgrade-issues` action."
    ]


def test_downstreams_feature_needs_pypi_publication(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.repoutils]\nfeatures = ["downstreams"]\n')
    with pytest.raises(
        config.ConfigError, match=re.escape("features has 'downstreams', which needs 'pypi-publication' too")
    ):
        Settings.from_config(tmp_path)


def test_omit_and_omit_actions(tmp_path: Path) -> None:
    write_standard(tmp_path)
    (tmp_path / ".github" / "workflows" / "claude.yml").unlink()
    write_workflow(tmp_path, BY_FILE["ci.yml"], ALL_FEATURES.features, skip="release-tag")
    settings = Settings(ALL_FEATURES.features, frozenset({"claude.yml"}), (("ci.yml", frozenset({"release-tag"})),))
    assert problems(tmp_path, settings) == []


def test_standard_workflows_must_have_their_standard_concurrency(tmp_path: Path) -> None:
    write_standard(tmp_path)
    path = tmp_path / ".github" / "workflows" / "ci.yml"
    path.write_text(path.read_text().replace(CONCURRENCY, ""))
    expected = ", ".join(f"`{key}: {value}`" for key, value in CI)
    assert problems(tmp_path, ALL_FEATURES) == [
        f"`.github/workflows/ci.yml` has no top-level `concurrency`: the standard one sets {expected}."
    ]
    assert problems(tmp_path, Settings(features=FEATURES, omit=frozenset({"ci.yml"}))) == []
    omit_checks = (("ci.yml", frozenset({"concurrency"})),)
    assert problems(tmp_path, Settings(features=FEATURES, omit_checks=omit_checks)) == []
    bump = tmp_path / ".github" / "workflows" / "bump-downstream.yml"
    bump.write_text(bump.read_text().replace("  queue: max\n", ""))
    assert problems(tmp_path, Settings(features=FEATURES, omit_checks=omit_checks)) == [
        "`.github/workflows/bump-downstream.yml` doesn't set `queue: max` in its top-level `concurrency`."
    ]


def test_a_workflow_without_a_standard_concurrency_may_have_any(tmp_path: Path) -> None:
    write_standard(tmp_path)
    assert BY_FILE["bump-version.yml"].concurrency == ()
    path = tmp_path / ".github" / "workflows" / "bump-version.yml"
    path.write_text(path.read_text().replace("on: push\n", "on: push\nconcurrency: anything\n"))
    assert problems(tmp_path, ALL_FEATURES) == []


def test_omit_checks_setting(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.repoutils.workflows.omit-checks]\n"ci.yml" = ["concurrency"]\n')
    assert Settings.from_config(tmp_path).omit_checks == (("ci.yml", frozenset({"concurrency"})),)
    for table, error in (
        ('"ci.yml" = ["timeouts"]', "omit-checks ci.yml has 'timeouts', which aren't standard checks of ci.yml"),
        ('"bump-version.yml" = ["concurrency"]', "which aren't standard checks of bump-version.yml"),
        ('"other.yml" = ["concurrency"]', "omit-checks has 'other.yml', which isn't a standard workflow"),
    ):
        (tmp_path / "pyproject.toml").write_text(f"[tool.repoutils.workflows.omit-checks]\n{table}\n")
        with pytest.raises(config.ConfigError, match=re.escape(error)):
            Settings.from_config(tmp_path)


def lines(text: str) -> list[str]:
    return text.splitlines()


def ci(lines: list[str]) -> list[str]:
    return concurrency_problems(lines, CI)


def test_standard_concurrency_of_each_workflow() -> None:
    by_file = {workflow.file: dict(workflow.concurrency) for workflow in WORKFLOWS}
    assert by_file["ci.yml"] == {"group": pull_request_group("ci.yml"), "cancel-in-progress": "true"}
    assert by_file["claude.yml"]["group"] == pull_request_group("claude.yml", "self-test-")
    # Every group names its workflow, as every workflow of a repository shares its groups.
    for file, values in by_file.items():
        assert not values or file.removesuffix(".yml") in values["group"]
    # These runs wait their turn, so the group keeps every waiting run.
    queued = {file for file, values in by_file.items() if values.get("queue") == "max"}
    assert queued == {
        "autofix-comment.yml",
        "publish-pypi.yml",
        "testpypi-comment.yml",
        "bump-downstream.yml",
        "upgrade-issues.yml",
    }
    assert all(by_file[file]["cancel-in-progress"] == "false" for file in queued)
    assert {file for file, values in by_file.items() if not values} == {
        "inspect-secrets.yml",
        "export-secrets.yml",
        "bump-version.yml",
    }


def test_concurrency_problems() -> None:
    assert ci(lines(CONCURRENCY)) == []
    assert concurrency_block(CI) == CONCURRENCY
    # Quotes and spacing don't count.
    spaced = CONCURRENCY.replace("group: ", "'group':   \"").replace("}}\n", '  }}"\n', 1)
    assert ci(lines(spaced.replace("cancel-in-progress: true", "\"cancel-in-progress\": 'true'"))) == []
    expected = ", ".join(f"`{key}: {value}`" for key, value in CI)
    # A job's own concurrency isn't the workflow's.
    assert ci(lines("jobs:\n  test:\n" + "".join(f"    {line}\n" for line in lines(CONCURRENCY)))) == [
        f"has no top-level `concurrency`: the standard one sets {expected}"
    ]
    assert ci(lines("concurrency: ci-${{ github.ref }}\n")) == [
        f"has its top-level `concurrency` on one line: write it as a block that sets {expected}"
    ]
    standard = pull_request_group("ci.yml")

    def group(found: str) -> str:
        return f"sets `group: {found}` in its top-level `concurrency`, not the standard `group: {standard}`"

    missing_cancel = "doesn't set `cancel-in-progress: true` in its top-level `concurrency`"
    true = "  cancel-in-progress: true\n"
    # A group copied from another workflow, without its file name changed.
    assert ci(lines(CONCURRENCY.replace("ci.yml-", "attestations.yml-"))) == [
        group(pull_request_group("attestations.yml"))
    ]
    # A group by ref drops runs on main; one with the run ID on a pull request cancels nothing.
    by_ref = "${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}"
    assert ci(lines(f"concurrency:\n  group: {by_ref}\n{true}")) == [group(by_ref)]
    # A folded or multi-line group is its lines joined.
    head, tail = standard.split(" && ", 1)
    assert ci(lines(f"concurrency:\n  group: >-\n    {head} &&\n    {tail}\n{true}")) == []
    assert ci(lines(f"concurrency:\n  group: {head} &&\n      {tail}\n{true}")) == []
    assert ci(lines(CONCURRENCY.replace("true", "false"))) == [
        "sets `cancel-in-progress: false` in its top-level `concurrency`, not the standard `cancel-in-progress: true`"
    ]
    assert ci(lines(CONCURRENCY + "  queue: max\n")) == [
        "sets `queue` in its top-level `concurrency`, which the standard one doesn't"
    ]
    # The block ends at the next top-level key, and a line in it that isn't a key counts for nothing.
    assert ci(lines("concurrency:\n\n  - group: x\njobs:\n  cancel-in-progress: true\n")) == [
        f"doesn't set `group: {standard}` in its top-level `concurrency`",
        missing_cancel,
    ]
    # A line of a folded group isn't a key of the block, and only the first of a repeated key counts.
    queued = (("group", "bump-downstream"), ("cancel-in-progress", "false"), ("queue", "max"))
    folded = "concurrency:\n  group: >-\n    bump-downstream\n    queue: max\n  cancel-in-progress: false\n"
    assert concurrency_problems(lines(folded), queued) == [
        "sets `group: bump-downstream queue: max` in its top-level `concurrency`,"
        " not the standard `group: bump-downstream`",
        "doesn't set `queue: max` in its top-level `concurrency`",
    ]
    repeated = "concurrency:\n  group: bump-downstream\n  cancel-in-progress: false\n  queue: max\n  queue: 1\n    x\n"
    assert concurrency_problems(lines(repeated), queued) == []


def test_workflows_must_set_unbuffered_env(tmp_path: Path) -> None:
    write_standard(tmp_path)
    path = tmp_path / ".github" / "workflows" / "fix.yml"
    path.write_text(path.read_text().replace(ENV, ""))
    assert problems(tmp_path, ALL_FEATURES) == [
        '`.github/workflows/fix.yml` has no top-level `env` setting `PYTHONUNBUFFERED: "1"`.'
    ]
    # fix.yml is no longer standard when omitted, but every workflow must still set it.
    assert problems(tmp_path, Settings(features=FEATURES, omit=frozenset({"fix.yml"}))) == [
        '`.github/workflows/fix.yml` has no top-level `env` setting `PYTHONUNBUFFERED: "1"`.'
    ]


def test_every_workflow_must_set_unbuffered_env_and_empty_permissions(tmp_path: Path) -> None:
    write_standard(tmp_path)
    workflows = tmp_path / ".github" / "workflows"
    (workflows / "own.yml").write_text(f"name: Own\non: push\n{PERMISSIONS}{ENV}jobs:\n  job:\n    runs-on: x\n")
    assert problems(tmp_path, ALL_FEATURES) == []
    (workflows / "env.yaml").write_text(f"name: Env\non: push\n{PERMISSIONS}jobs:\n  job:\n    runs-on: x\n")
    (workflows / "permissions.yml").write_text(
        f"name: Permissions\non: push\npermissions:\n  contents: read\n{ENV}jobs:\n  job:\n    runs-on: x\n"
    )
    assert problems(tmp_path, ALL_FEATURES) == [
        '`.github/workflows/env.yaml` has no top-level `env` setting `PYTHONUNBUFFERED: "1"`.',
        "`.github/workflows/permissions.yml` has a top-level `permissions` other than `{}`:"
        " give each job its own `permissions` instead.",
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (ENV, []),
        ("env:\n  'PYTHONUNBUFFERED': '1'\n", []),
        ("env:\n\n  OTHER: foo\n  PYTHONUNBUFFERED: 1\n", []),
        ("name: CI\non: push\n", ['has no top-level `env` setting `PYTHONUNBUFFERED: "1"`']),
        (
            'jobs:\n  test:\n    env:\n      PYTHONUNBUFFERED: "1"\n',
            ['has no top-level `env` setting `PYTHONUNBUFFERED: "1"`'],
        ),
        (
            'env: {PYTHONUNBUFFERED: "1"}\n',
            ['has its top-level `env` on one line: write it as a block setting `PYTHONUNBUFFERED: "1"`'],
        ),
        ('env:\n  OTHER: "1"\n', ['doesn\'t set `PYTHONUNBUFFERED: "1"` in its top-level `env`']),
        ('env:\n  PYTHONUNBUFFERED: "0"\n', ['doesn\'t set `PYTHONUNBUFFERED: "1"` in its top-level `env`']),
        ("env:\n  PYTHONUNBUFFERED: \n", ['doesn\'t set `PYTHONUNBUFFERED: "1"` in its top-level `env`']),
        ('env:\n  - PYTHONUNBUFFERED: "1"\n', ['doesn\'t set `PYTHONUNBUFFERED: "1"` in its top-level `env`']),
        (
            'env:\n  OTHER: "1"\njobs:\n  PYTHONUNBUFFERED: "1"\n',
            ['doesn\'t set `PYTHONUNBUFFERED: "1"` in its top-level `env`'],
        ),
        (
            'env:\n  FOO: |\n    PYTHONUNBUFFERED: "1"\n',
            ['doesn\'t set `PYTHONUNBUFFERED: "1"` in its top-level `env`'],
        ),
    ],
)
def test_env_problems(text: str, expected: list[str]) -> None:
    assert env_problems(lines(text), (("PYTHONUNBUFFERED", "1"),)) == expected


def test_env_problems_with_nothing_required() -> None:
    assert env_problems(lines("name: CI\non: push\n"), ()) == []


def test_workflows_must_set_empty_permissions(tmp_path: Path) -> None:
    write_standard(tmp_path)
    path = tmp_path / ".github" / "workflows" / "fix.yml"
    path.write_text(path.read_text().replace(PERMISSIONS, ""))
    assert problems(tmp_path, ALL_FEATURES) == [
        "`.github/workflows/fix.yml` has no top-level `permissions: {}`, so a job without its own `permissions`"
        " gets the repository's default `GITHUB_TOKEN` permissions."
    ]
    # fix.yml is no longer standard when omitted, but every workflow must still set it.
    assert problems(tmp_path, Settings(features=FEATURES, omit=frozenset({"fix.yml"}))) == [
        "`.github/workflows/fix.yml` has no top-level `permissions: {}`, so a job without its own `permissions`"
        " gets the repository's default `GITHUB_TOKEN` permissions."
    ]


MISSING_PERMISSIONS = (
    "has no top-level `permissions: {}`, so a job without its own `permissions`"
    " gets the repository's default `GITHUB_TOKEN` permissions"
)
OTHER_PERMISSIONS = "has a top-level `permissions` other than `{}`: give each job its own `permissions` instead"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (PERMISSIONS, []),
        ("permissions: { }  \n", []),
        ("'permissions': {}\n", []),
        ("name: CI\non: push\n", [MISSING_PERMISSIONS]),
        ("jobs:\n  test:\n    permissions: {}\n", [MISSING_PERMISSIONS]),
        ("permissions:\n  contents: read\n", [OTHER_PERMISSIONS]),
        ("permissions: read-all\n", [OTHER_PERMISSIONS]),
        ("permissions: {contents: read}\n", [OTHER_PERMISSIONS]),
        ("permissions: '{}'\n", [OTHER_PERMISSIONS]),
    ],
)
def test_permissions_problems(text: str, expected: list[str]) -> None:
    assert permissions_problems(lines(text)) == expected


def test_workflow_name() -> None:
    assert workflow_name(["on: push", 'name: "PR Fixes"']) == "PR Fixes"
    assert workflow_name(['"name": CI']) == "CI"
    # An indented name is a job's or a step's, not the workflow's.
    assert workflow_name(["jobs:", "  job:", "    name: CI"]) is None


def test_used_actions() -> None:
    lines = [
        f"      - uses: {REPOSITORY}/.github/actions/push-bundle@v1.0.0",
        f"        uses: '{REPOSITORY.upper()}/.github/actions/post-comment@0123abc'",
        "      - uses: $/.github/actions/autofix-check",
        "      - uses: ./.github/actions/autofix-merge",
        "      - uses: other/repo/.github/actions/autofix-start@v1",
        f"      - uses: {REPOSITORY}/.github/actions/no-ref",
        f"      - run: echo uses: {REPOSITORY}/.github/actions/release-tag@v1",
        "      - run: |",
        f"          uses: {REPOSITORY}/.github/actions/autofix-resolve@v1",
        "",
        f"          uses: {REPOSITORY}/.github/actions/autofix-relock@v1",
        "        with:",
        "          script: >-",
        f"            uses: {REPOSITORY}/.github/actions/uv-bump@v1",
        f"      - 'uses': \"{REPOSITORY}/.github/actions/uv-bump-push@v1\"",
        "      - name: |",
        "          Release",
        f"        uses: {REPOSITORY}/.github/actions/release-tag@v1",
    ]
    assert used_actions(lines) == {"push-bundle", "post-comment", "uv-bump-push", "release-tag"}
    # Only repoutils' own workflows use its actions by path.
    assert used_actions(lines, upstream=True) == {
        "push-bundle",
        "post-comment",
        "uv-bump-push",
        "release-tag",
        "autofix-check",
        "autofix-merge",
    }


def test_upstream_from_project_name(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "repoutils"\n')
    assert Settings.from_config(tmp_path).upstream
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "exolot"\n')
    assert not Settings.from_config(tmp_path).upstream
    (tmp_path / "pyproject.toml").unlink()
    assert not Settings.from_config(tmp_path).upstream


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("omit = 'ci.yml'", "[tool.repoutils.workflows] omit must be a list of strings"),
        ("omit = ['build.yml']", "[tool.repoutils.workflows] omit has 'build.yml', which aren't standard workflows"),
        ("omit-actions = 3", "[tool.repoutils.workflows] omit-actions must be a table"),
        (
            "omit-actions = { 'build.yml' = [] }",
            "[tool.repoutils.workflows] omit-actions has 'build.yml', which isn't a standard workflow",
        ),
        (
            "omit-actions = { 'fix.yml' = ['release-tag'] }",
            "[tool.repoutils.workflows] omit-actions fix.yml has 'release-tag',"
            " which aren't standard actions of fix.yml",
        ),
        ("omit-jobs = []", "[tool.repoutils.workflows] omit-jobs must be a table"),
        (
            "omit-jobs = { 'fix.yml' = ['release'] }",
            "[tool.repoutils.workflows] omit-jobs fix.yml has 'release', which aren't standard jobs of fix.yml",
        ),
    ],
)
def test_bad_settings(tmp_path: Path, text: str, message: str) -> None:
    (tmp_path / "pyproject.toml").write_text(f"[tool.repoutils.workflows]\n{text}\n")
    with pytest.raises(config.ConfigError) as error:
        Settings.from_config(tmp_path)
    assert str(error.value) == message


def test_feature_action_can_be_omitted(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.repoutils.workflows]\nomit-actions = { 'ci.yml' = ['release-tag'] }\n"
    )
    assert Settings.from_config(tmp_path).actions(BY_FILE["ci.yml"]) == list(BY_FILE["ci.yml"].actions)


def test_feature_job_can_be_omitted(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.repoutils]\nfeatures = ["pypi-publication"]\n'
        "[tool.repoutils.workflows]\nomit-jobs = { 'ci.yml' = ['release', 'test'] }\n"
    )
    ci = BY_FILE["ci.yml"]
    assert Settings.from_config(tmp_path).jobs(ci) == [job for job in ci.jobs if job != "test"]


def test_main(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_standard(tmp_path, frozenset())
    assert main(root=tmp_path) == 0
    assert (
        "has the standard workflows, with their names, actions, jobs and concurrency,"
        " and the standard jactionlint config." in capsys.readouterr().out
    )
    (tmp_path / ".github" / "workflows" / "bump-uv.yml").unlink()
    assert main(root=tmp_path) == 1
    out = capsys.readouterr().out
    assert "- There's no `.github/workflows/bump-uv.yml` (Bump uv)." in out
    assert f"uses: {REPOSITORY}/.github/actions/<action>@<tag>" in out
    assert main(exit_zero=True, root=tmp_path) == 0


def test_unreadable_workflow_fails_even_with_exit_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_standard(tmp_path, frozenset())
    (tmp_path / ".github" / "workflows" / "ci.yml").write_bytes(b"name: \xff\n")
    assert main(exit_zero=True, root=tmp_path) == 1
    assert capsys.readouterr().err.startswith("repoutils check-workflows: ")


def test_unsearchable_directory_fails_even_with_exit_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write_standard(tmp_path, frozenset())

    def refuse(self: Path, encoding: str) -> str:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "read_text", refuse)
    assert main(exit_zero=True, root=tmp_path) == 1
    assert "Permission denied" in capsys.readouterr().err


def test_standard_actions_exist() -> None:
    for workflow in WORKFLOWS:
        for action in workflow.standard_actions(FEATURES):
            assert (ROOT / ".github" / "actions" / action / "action.yml").is_file(), action
