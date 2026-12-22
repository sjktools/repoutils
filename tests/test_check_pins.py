import re
import subprocess
from pathlib import Path

import pytest

from repoutils import action_refs
from repoutils.commands import actions_lock
from repoutils.commands.check_pins import (
    BUILD_DIST,
    PREPARE_PUBLISH,
    SETUP_UV_JUST,
    TAKE_SCREENSHOTS,
    UV,
    just_minimum,
    main,
    minimums,
    pins,
    set_pins,
    steps,
)
from repoutils.config import ConfigError

WORKFLOW = """\
jobs:
  build:
    steps:
      - uses: actions/checkout@v4

      # A comment between steps
      - name: Install uv
        uses: astral-sh/setup-uv@v5
        with:
          # pinned
          version: "0.13.6"
          python-version: ${{ matrix.python-version }}

      - name: Install just
        uses: extractions/setup-just@v3
        with:
          just-version: '1.58.0'

      - name: Other
        uses: some/action@v1
        with:
          version: "9.9.9"
          args:
            - --x
            - --y
  other:
    steps:
      - uses: "astral-sh/setup-uv@v5"
      - run: echo
      - uses: astral-sh/setup-uv@v6
        with:
          version: ${{ env.UV }}  # from the environment
      - uses: astral-sh/setup-uv@v6
        with:
          version: "0.13.6 # not a comment"
"""


def test_steps_splits_outermost_items_only() -> None:
    found = steps(WORKFLOW)
    assert [s[0].strip() for s in found] == [
        "- uses: actions/checkout@v4",
        "- name: Install uv",
        "- name: Install just",
        "- name: Other",
        '- uses: "astral-sh/setup-uv@v5"',
        "- run: echo",
        "- uses: astral-sh/setup-uv@v6",
        "- uses: astral-sh/setup-uv@v6",
    ]
    assert found[3][-1].strip() == "- --y"


def test_pins_reads_each_steps_own_input() -> None:
    # The unpinned setup-uv in `other` isn't masked by `Other`'s version, and
    # an unexpected value is read as written.
    assert pins(WORKFLOW, "astral-sh/setup-uv", "version") == [
        "0.13.6",
        None,
        "${{ env.UV }}",
        "0.13.6 # not a comment",
    ]
    assert pins(WORKFLOW, "extractions/setup-just", "just-version") == ["1.58.0"]


def test_pins_ignores_with_lines_deeper_in_a_step() -> None:
    # A `with:` line in a script isn't the step's own `with:` mapping.
    workflow = """\
steps:
  - uses: astral-sh/setup-uv@v6
    env:
      SCRIPT: |
        with:
          version: "1.0"
    with:
      version: "0.13.6"
"""
    assert pins(workflow, "astral-sh/setup-uv", "version") == ["0.13.6"]


def test_pins_reads_only_a_steps_own_uses_and_wider_item_markers() -> None:
    # A `uses:` line in a script isn't the step's action, and YAML allows more
    # than one space after a step's `-`.
    workflow = """\
steps:
  - run: |
      uses: astral-sh/setup-uv@v6
  -   uses: astral-sh/setup-uv@v6
      with:
        version: "0.13.6"
  -  name: Unpinned
     uses: astral-sh/setup-uv@v6
"""
    assert pins(workflow, "astral-sh/setup-uv", "version") == ["0.13.6", None]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text('[tool.uv]\nrequired-version = ">=0.13.6"\n')
    (tmp_path / "justfile").write_text("set minimum-version := '1.58.0'\n\ndefault:\n")
    (tmp_path / "Dockerfile").write_text("FROM ghcr.io/astral-sh/uv:0.13.6 AS uv\n\nFROM python:3.14-slim\n")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    return tmp_path


def test_main_passes_when_all_pinned(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / ".github/workflows/a.yml").write_text(WORKFLOW.split("  other:")[0])
    assert main(repo) == 0
    assert (
        capsys.readouterr().out
        == "workflows and actions pin uv 0.13.6 in 1 steps and just 1.58.0 in 1 steps, and the Dockerfile uv 0.13.6\n"
    )


def test_main_reports_unpinned_and_mismatched_in_yaml_files(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / ".github/workflows/a.yaml").write_text(WORKFLOW.replace("'1.58.0'", "1.57.0"))
    assert main(repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        ".github/workflows/a.yaml: a astral-sh/setup-uv step has no version, not 0.13.6",
        ".github/workflows/a.yaml: a astral-sh/setup-uv step has version: ${{ env.UV }}, not 0.13.6",
        ".github/workflows/a.yaml: a astral-sh/setup-uv step has version: 0.13.6 # not a comment, not 0.13.6",
        ".github/workflows/a.yaml: a extractions/setup-just step has just-version: 1.57.0, not 1.58.0",
        "astral-sh/setup-uv uses multiple refs: v5 (.github/workflows/a.yaml:8, .github/workflows/a.yaml:28), "
        "v6 (.github/workflows/a.yaml:30, .github/workflows/a.yaml:33)",
    ]


ACTION = """\
name: Setup
runs:
  using: composite
  steps:
    - uses: astral-sh/setup-uv@v5
      with:
        version: "0.13.5"
    - uses: extractions/setup-just@v3
      with:
        just-version: "1.58.0"
"""


def test_main_reads_composite_actions_too(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Only action.yml/action.yaml under .github/actions count, in any subdirectory.
    (repo / ".github/workflows/a.yml").write_text(WORKFLOW.split("  other:")[0])
    (repo / ".github/actions/setup").mkdir(parents=True)
    (repo / ".github/actions/setup/action.yml").write_text(ACTION)
    (repo / ".github/actions/nested/deeper").mkdir(parents=True)
    (repo / ".github/actions/nested/deeper/action.yaml").write_text(ACTION.replace("0.13.5", "0.13.6"))
    (repo / ".github/actions/setup/other.yml").write_text(ACTION)
    assert main(repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        ".github/actions/setup/action.yml: a astral-sh/setup-uv step has version: 0.13.5, not 0.13.6",
    ]
    (repo / ".github/actions/setup/action.yml").write_text(ACTION.replace("0.13.5", "0.13.6"))
    assert main(repo) == 0
    assert (
        capsys.readouterr().out
        == "workflows and actions pin uv 0.13.6 in 3 steps and just 1.58.0 in 3 steps, and the Dockerfile uv 0.13.6\n"
    )


def test_main_fails_when_no_step_is_recognized(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / ".github/workflows/a.yml").write_text("jobs:\n  a:\n    steps:\n      - run: echo\n")
    assert main(repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        "no workflow or action has a astral-sh/setup-uv step",
        "no workflow or action has a extractions/setup-just step",
    ]


def test_main_rejects_unexpected_minimums(repo: Path) -> None:
    (repo / "pyproject.toml").write_text('[tool.uv]\nrequired-version = "==0.13.6"\n')
    with pytest.raises(
        ConfigError, match=r"pyproject\.toml: \[tool\.uv\] required-version '==0\.13\.6' isn't of the form"
    ):
        main(repo)
    (repo / "pyproject.toml").write_text("[tool.uv]\nrequired-version = 3\n")
    with pytest.raises(ConfigError, match="required-version 3 isn't of the form"):
        minimums(repo)
    for empty in (">=", ">= , <0.14"):
        (repo / "pyproject.toml").write_text(f'[tool.uv]\nrequired-version = "{empty}"\n')
        with pytest.raises(ConfigError, match=re.escape(f"required-version '{empty}' isn't of the form")):
            minimums(repo)
    for text in ("", "tool = 3\n", "[tool]\nuv = 3\n", "[tool.uv]\n"):
        (repo / "pyproject.toml").write_text(text)
        with pytest.raises(ConfigError, match="required-version is missing"):
            minimums(repo)
    (repo / "pyproject.toml").write_text('[tool.uv]\nrequired-version = ">=0.13.6, <0.14"\n')
    assert minimums(repo)[UV] == "0.13.6"
    (repo / "justfile").write_text("default:\n")
    with pytest.raises(ValueError, match="no `set minimum-version"):
        main(repo)


def test_main_checks_the_dockerfile_uv_stage(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / ".github/workflows/a.yml").write_text(WORKFLOW.split("  other:")[0])
    (repo / "Dockerfile").write_text(
        "FROM ghcr.io/astral-sh/uv:0.13.5 AS uv\nfrom ghcr.io/astral-sh/uv:0.13.6@sha256:abc AS uv2\n"
        "FROM --platform=$BUILDPLATFORM ghcr.io/astral-sh/uv:0.13.4 AS uv3\n"
    )
    assert main(repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        "Dockerfile: FROM ghcr.io/astral-sh/uv:0.13.5, not 0.13.6",
        "Dockerfile: FROM ghcr.io/astral-sh/uv:0.13.4, not 0.13.6",
    ]
    (repo / "Dockerfile").write_text("FROM python:3.14-slim\n")
    assert main(repo) == 1
    assert capsys.readouterr().err.splitlines() == ["Dockerfile has no FROM ghcr.io/astral-sh/uv:<version> stage"]


def test_repo_pins_pass() -> None:
    assert main(Path(__file__).parents[1]) == 0


def test_set_pins_changes_only_the_matching_input() -> None:
    text, changed = set_pins(WORKFLOW, *UV, "0.13.6", "0.13.7")
    assert changed == 1
    # Not the other action's `version`, nor a value that only starts with 0.13.6.
    assert text == WORKFLOW.replace('# pinned\n          version: "0.13.6"', '# pinned\n          version: "0.13.7"')
    assert pins(text, *UV) == ["0.13.7", None, "${{ env.UV }}", "0.13.6 # not a comment"]


def test_set_pins_keeps_line_endings_and_plain_values() -> None:
    # It also skips other inputs, and a line after the last step.
    workflow = (
        "steps:\r\n  - uses: astral-sh/setup-uv@v7\r\n    with:\r\n      enable-cache: false\r\n"
        "      version: 0.13.6 # pin\r\nafter: steps\r\n"
    )
    text, changed = set_pins(workflow, *UV, "0.13.6", "0.13.7")
    assert (text, changed) == (workflow.replace("0.13.6", "0.13.7"), 1)


INPUT_ACTION = """\
name: Setup
inputs:
  # The uv to install.
  uv-version:
    description: >-
      default: "9.9.9"
    required: false

    default: '0.13.5'  # keep in step
  just-version:
    required: true
  default:
    description: Not the default of any input.
runs:
  using: composite
  steps:
    - uses: astral-sh/setup-uv@v7
      with:
        version: ${{ inputs.uv-version }}
    - uses: astral-sh/setup-uv@v7
      with:
        version: ${{inputs.uv-version}}
    - uses: extractions/setup-just@v3
      with:
        just-version: ${{ inputs.just-version }}
"""


def test_pins_reads_a_composite_actions_input_default() -> None:
    # Both steps take uv-version's own default, not the line in its
    # description; just-version has none, so its value is read as written.
    assert pins(INPUT_ACTION, *UV) == ["0.13.5", "0.13.5"]
    assert pins(INPUT_ACTION, "extractions/setup-just", "just-version") == ["${{ inputs.just-version }}"]
    # A workflow's steps have no top-level inputs: to take a default from.
    assert pins("steps:\n  - uses: astral-sh/setup-uv@v7\n    with:\n      version: ${{ inputs.v }}\n", *UV) == [
        "${{ inputs.v }}"
    ]


def test_set_pins_changes_an_input_default_once() -> None:
    text, changed = set_pins(INPUT_ACTION, *UV, "0.13.5", "0.13.6")
    assert (text, changed) == (INPUT_ACTION.replace("'0.13.5'", "'0.13.6'"), 1)
    assert set_pins(INPUT_ACTION, *UV, "0.13.4", "0.13.6") == (INPUT_ACTION, 0)


def test_main_checks_composite_action_input_defaults(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / ".github/actions/setup").mkdir(parents=True)
    (repo / ".github/actions/setup/action.yml").write_text(INPUT_ACTION)
    assert main(repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        ".github/actions/setup/action.yml: a astral-sh/setup-uv step has version from input uv-version,"
        " whose default is 0.13.5, not 0.13.6",
    ] * 2 + [
        ".github/actions/setup/action.yml: a extractions/setup-just step has"
        " just-version: ${{ inputs.just-version }}, not 1.58.0",
    ]


def test_main_checks_callers_overriding_a_checked_input_default(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # A local caller that leaves the input out takes the checked default, and
    # one that sets it must set the minimum too, given as $/ or ./.
    (repo / ".github/actions/setup").mkdir(parents=True)
    (repo / ".github/actions/setup/action.yml").write_text(
        INPUT_ACTION.replace("'0.13.5'", "'0.13.6'").replace("${{ inputs.just-version }}", "1.58.0")
    )
    (repo / ".github/workflows/a.yml").write_text(
        "jobs:\n  a:\n    steps:\n"
        "      - uses: $/.github/actions/setup\n"
        "      - uses: $/.github/actions/setup\n        with:\n          uv-version: 0.13.6\n"
        "      - uses: './.github/actions/setup/'  # trailing slash\n        with:\n          uv-version: 0.13.5\n"
        "      - uses: ./.github/actions/other\n        with:\n          uv-version: 0.13.5\n"
    )
    assert main(repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        ".github/workflows/a.yml: a ./.github/actions/setup step has uv-version: 0.13.5, not 0.13.6",
    ]


WRAPPER = """\
inputs:
  version:
    default: "0.13.6"
runs:
  using: composite
  steps:
    - uses: $/.github/actions/{target}
      with:
        {key}: ${{{{ inputs.version }}}}
"""


def test_main_checks_callers_of_wrappers_of_a_checked_action(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # outer -> wrapper -> setup: a caller of outer is checked, and cycle,
    # which outer's input reaches and which calls itself, ends the search.
    (repo / ".github/actions/setup").mkdir(parents=True)
    (repo / ".github/actions/setup/action.yml").write_text(
        INPUT_ACTION.replace("'0.13.5'", "'0.13.6'").replace("${{ inputs.just-version }}", "1.58.0")
    )
    for name, target, key in (("wrapper", "setup", "uv-version"), ("outer", "wrapper", "version")):
        (repo / f".github/actions/{name}").mkdir()
        (repo / f".github/actions/{name}/action.yml").write_text(WRAPPER.format(target=target, key=key))
    (repo / ".github/actions/cycle").mkdir()
    cycle = WRAPPER.format(target="outer", key="version")
    (repo / ".github/actions/cycle/action.yml").write_text(
        cycle + cycle.split("  steps:\n")[1].replace("outer", "cycle")
    )
    (repo / ".github/workflows/a.yml").write_text(
        "jobs:\n  a:\n    steps:\n"
        "      - uses: $/.github/actions/outer\n        with:\n          version: 0.13.5\n"
        "      - uses: $/.github/actions/cycle\n        with:\n          version: 0.13.4\n"
    )
    assert main(repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        ".github/workflows/a.yml: a ./.github/actions/outer step has version: 0.13.5, not 0.13.6",
        ".github/workflows/a.yml: a ./.github/actions/cycle step has version: 0.13.4, not 0.13.6",
    ]


PUBLISH_WORKFLOW = """\
jobs:
  publish:
    steps:
      - uses: {action}@v1.0.0
        with:
          uv-version: "0.13.6"
          just-version: "1.58.0"
      - uses: {action}@v1.0.0
        with:
          just-version: "1.57.0"
      - uses: other/repo/.github/actions/{name}@v1.0.0
"""


@pytest.mark.parametrize("action", [PREPARE_PUBLISH, SETUP_UV_JUST, TAKE_SCREENSHOTS])
def test_main_checks_repoutils_action_inputs(repo: Path, capsys: pytest.CaptureFixture[str], action: str) -> None:
    workflow = PUBLISH_WORKFLOW.format(action=action, name=action.rsplit("/", 1)[1])
    # Its inputs count as steps pinning uv and just, so a project with no
    # setup-uv or setup-just step of its own passes.
    passing = "\n".join(workflow.splitlines()[:7]) + "\n"
    (repo / ".github/workflows/publish.yml").write_text(passing)
    assert main(repo) == 0
    assert capsys.readouterr().out.startswith(
        "workflows and actions pin uv 0.13.6 in 1 steps and just 1.58.0 in 1 steps"
    )
    (repo / ".github/workflows/publish.yml").write_text(workflow)
    assert main(repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        f".github/workflows/publish.yml: a {action} step has no uv-version, not 0.13.6",
        f".github/workflows/publish.yml: a {action} step has just-version: 1.57.0, not 1.58.0",
    ]


def test_main_checks_build_dist_uv_version(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # build-dist installs uv only, so its uv-version counts, and the project
    # still needs a setup-just step for just.
    workflow = f"""\
jobs:
  build:
    steps:
      - uses: extractions/setup-just@v4.0.0
        with:
          just-version: "1.58.0"
      - uses: {BUILD_DIST}@v1.0.0
        with:
          uv-version: "0.13.6"
"""
    (repo / ".github/workflows/publish.yml").write_text(workflow)
    assert main(repo) == 0
    assert capsys.readouterr().out.startswith(
        "workflows and actions pin uv 0.13.6 in 1 steps and just 1.58.0 in 1 steps"
    )
    (repo / ".github/workflows/publish.yml").write_text(workflow + f"      - uses: {BUILD_DIST}@v1.0.0\n")
    assert main(repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        f".github/workflows/publish.yml: a {BUILD_DIST} step has no uv-version, not 0.13.6",
    ]


def test_just_minimum(tmp_path: Path) -> None:
    assert just_minimum(tmp_path) is None
    (tmp_path / "justfile").write_text("default:\n")
    assert just_minimum(tmp_path) is None
    (tmp_path / "justfile").write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        just_minimum(tmp_path)
    (tmp_path / "justfile").write_text("set minimum-version := '1.58.0'\n\ndefault:\n")
    assert just_minimum(tmp_path) == "1.58.0"
    (tmp_path / "justfile").write_text('set minimum-version := "1.59.0"\n')
    assert just_minimum(tmp_path) == "1.59.0"
    (tmp_path / "justfile").write_text("set minimum-version := '1.59.0\"\n")
    assert just_minimum(tmp_path) is None


def test_minimums_raises_when_justfile_missing(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.uv]\nrequired-version = ">=0.13.6"\n')
    with pytest.raises(FileNotFoundError):
        minimums(tmp_path)


def test_main_fails_on_mismatched_action_refs_and_fix_updates_composite_actions(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / ".github/workflows/a.yml").write_text(
        "jobs:\n"
        "  a:\n"
        "    steps:\n"
        "      - uses: astral-sh/setup-uv@v10.4.1\n"
        "        with:\n"
        '          version: "0.13.6"\n'
        "      - uses: extractions/setup-just@v3\n"
        "        with:\n"
        '          just-version: "1.58.0"\n'
    )
    (repo / ".github/actions/setup").mkdir(parents=True)
    action_path = repo / ".github/actions/setup/action.yml"
    action_path.write_text(
        "runs:\n"
        "  using: composite\n"
        "  steps:\n"
        "    - uses: astral-sh/setup-uv@v10.4.0\n"
        "      with:\n"
        '        version: "0.13.6"\n'
    )

    assert main(repo) == 1
    assert capsys.readouterr().err.splitlines() == [
        "astral-sh/setup-uv uses multiple refs: v10.4.0 (.github/actions/setup/action.yml:4), "
        "v10.4.1 (.github/workflows/a.yml:4)"
    ]

    locked: list[tuple[Path, bool]] = []

    def fake_lock(root: Path, *, create: bool = True) -> bool:
        locked.append((root, create))
        return True

    monkeypatch.setattr(actions_lock, "lock", fake_lock)

    assert main(repo, fix=True) == 0
    assert locked == [(repo, False)]
    assert capsys.readouterr().out == "updated 1 composite action reference in .github/actions/setup/action.yml\n"
    assert "astral-sh/setup-uv@v10.4.1" in action_path.read_text()

    # Now check passes, and a second --fix does not call actions_lock.lock.
    assert main(repo) == 0
    capsys.readouterr()
    assert main(repo, fix=True) == 0
    assert len(locked) == 1
    assert capsys.readouterr().out == "no action references needed updating\n"


def test_main_fix_leaves_workflow_mismatch_and_reports_to_stderr(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow_path = repo / ".github/workflows/a.yml"
    workflow_path.write_text(
        "jobs:\n"
        "  a:\n"
        "    steps:\n"
        "      - uses: astral-sh/setup-uv@v10.4.0\n"
        "        with:\n"
        '          version: "0.13.6"\n'
        "      - uses: extractions/setup-just@v3\n"
        "        with:\n"
        '          just-version: "1.58.0"\n'
    )
    (repo / ".github/actions/setup").mkdir(parents=True)
    (repo / ".github/actions/setup/action.yml").write_text(
        "runs:\n"
        "  using: composite\n"
        "  steps:\n"
        "    - uses: astral-sh/setup-uv@v10.4.1\n"
        "      with:\n"
        '        version: "0.13.6"\n'
    )

    def fail_if_called(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("actions_lock.lock should not run when no composite action changed")

    monkeypatch.setattr(actions_lock, "lock", fail_if_called)

    assert main(repo, fix=True) == 0
    captured = capsys.readouterr()
    assert captured.out == "no action references needed updating\n"
    assert "skipping astral-sh/setup-uv in workflow files (update to v10.4.1 by hand)" in captured.err
    assert "v10.4.0" in workflow_path.read_text()
    # The check still fails on the workflow mismatch.
    assert main(repo) == 1


def test_main_fix_reports_actions_lock_and_action_refs_errors(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / ".github/workflows/a.yml").write_text("jobs:\n  a:\n    steps:\n      - uses: a/b@v2\n")
    (repo / ".github/actions/setup").mkdir(parents=True)
    action_path = repo / ".github/actions/setup/action.yml"
    action_path.write_text("runs:\n  using: composite\n  steps:\n    - uses: a/b@v1\n")

    def fail_lock_process(*_args: object, **_kwargs: object) -> bool:
        raise subprocess.CalledProcessError(1, ["gh", "actions-lock"], stderr="lock failed\n")

    monkeypatch.setattr(actions_lock, "lock", fail_lock_process)
    assert main(repo, fix=True) == 1
    captured = capsys.readouterr()
    assert captured.err == (
        "lock failed\nput back .github/actions/setup/action.yml, as actions.lock couldn't be regenerated\n"
    )
    assert captured.out == ""
    # The composite action is put back, so a later --fix moves it and relocks again.
    assert action_path.read_text() == "runs:\n  using: composite\n  steps:\n    - uses: a/b@v1\n"

    def fail_lock_runtime(*_args: object, **_kwargs: object) -> bool:
        raise RuntimeError("moved commit")

    monkeypatch.setattr(actions_lock, "lock", fail_lock_runtime)
    assert main(repo, fix=True) == 1
    assert capsys.readouterr().err.startswith("moved commit\nput back ")

    # Test unreadable workflow file in fix mode.
    (repo / ".github/workflows/bad.yml").write_bytes(b"\xff")
    assert main(repo, fix=True) == 1
    assert "not valid UTF-8" in capsys.readouterr().err


def test_main_reports_action_refs_check_error(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / ".github/workflows/a.yml").write_text(WORKFLOW.split("  other:")[0])

    def fail_check(_root: Path) -> list[str]:
        raise ValueError("bad workflow encoding")

    monkeypatch.setattr(action_refs, "check", fail_check)
    assert main(repo) == 1
    assert capsys.readouterr().err == "bad workflow encoding\n"
