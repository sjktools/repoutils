"""Runs each command through ``repoutils <command>``, with arguments for which
it returns rather than exits, and which need no network and change nothing, so
every command's ``run()`` is covered and a mistake in it (e.g. dropping the
exit code) fails a test."""

import importlib
import io
import json
import os
import select
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from repoutils import cli, github
from repoutils.commands import actions_settings
from repoutils.commands.deploy_keys import DeployKey, Secret, load_deploy_keys
from repoutils.commands.environments import load_environments
from repoutils.commands.labels import load_labels
from repoutils.commands.repo_settings import load_settings
from repoutils.commands.security_settings import load_settings as load_security_settings
from repoutils.commands.variables import load as load_variables
from repoutils.ruleset_format import load_rulesets
from repoutils.secret_lists import load_secrets

ROOT = Path(__file__).parents[1]


def test_help_lists_every_command_by_group(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "Repo hygiene:" in out
    for name in cli.COMMANDS:
        assert f"    {name} " in out
    assert "Wait for a PR base's coverage/project status" in out


def test_no_arguments_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 2
    assert "usage: repoutils <command>" in capsys.readouterr().out


def test_unknown_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["nope"]) == 2
    assert "unknown command 'nope'" in capsys.readouterr().err


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("repoutils ")
    assert cli.main(["version"]) == 0
    assert capsys.readouterr().out.startswith("Version: ")


def test_every_command_module_has_run() -> None:
    for name in cli.COMMANDS:
        assert callable(cli.load(name)), name


@pytest.mark.parametrize("name", sorted(cli.COMMANDS))
def test_every_command_has_help(name: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main([name, "--help"])
    assert exit_info.value.code == 0
    assert f"usage: repoutils {name}" in capsys.readouterr().out


@pytest.mark.parametrize("name", sorted(cli.COMMANDS))
def test_every_command_has_help_without_docstrings(
    name: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # As under python -OO, which strips docstrings.
    monkeypatch.setattr(importlib.import_module(f"repoutils.commands.{cli.COMMANDS[name].module}"), "__doc__", None)
    with pytest.raises(SystemExit) as exit_info:
        cli.main([name, "--help"])
    assert exit_info.value.code == 0
    assert f"usage: repoutils {name}" in capsys.readouterr().out


def test_python_dash_m(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "repoutils", "--version"], capture_output=True, text=True, check=False, cwd=tmp_path
    )
    assert (result.returncode, result.stdout.split()[0]) == (0, "repoutils")


def test_stdout_is_line_buffered_on_a_pipe() -> None:
    # Strip PYTHONUNBUFFERED so the child only flushes per line because cli.main() reconfigured stdout.
    env = {key: value for key, value in os.environ.items() if key != "PYTHONUNBUFFERED"}
    script = (
        "import sys\n"
        "from repoutils import cli\n"
        "def run(argv):\n"
        "    print(f'ready line_buffering={sys.stdout.line_buffering}')\n"
        "    sys.stdin.read()\n"
        "    return 0\n"
        "cli.load = lambda name: run\n"
        "raise SystemExit(cli.main(['version']))\n"
    )
    with subprocess.Popen(
        [sys.executable, "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    ) as proc:
        assert proc.stdin is not None and proc.stdout is not None
        try:
            ready, _, _ = select.select([proc.stdout], [], [], 5)
            assert ready, "stdout stayed buffered on a pipe while the command was still running"
            assert proc.stdout.readline() == "ready line_buffering=True\n"
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)
        assert proc.returncode == 0


def test_non_text_io_wrapper_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    assert cli.main(["--version"]) == 0
    assert buf.getvalue().startswith("repoutils ")


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["check-checkout-credentials"], "set persist-credentials"),
        (["check-pins"], "pin uv"),
        (["check-pins", "--fix"], "no action references needed updating"),
        (["check-prose", "--exit-zero"], "sentences"),
        (["check-sentence-per-line"], "one-sentence-per-line"),
        (["check-sentence-per-line", "README.md"], "one-sentence-per-line"),
        (["check-links"], "no broken relative links"),
        (["check-doubled-spaces"], "no doubled spaces"),
        (["check-whitespace"], "clean whitespace"),
        (["long-files", "--base", ""], "600"),
        (["added-strings", "--base", "HEAD"], "Strings to double check"),
        (["requirements-min-versions", "check"], "Dependency minimum versions match uv.lock."),
        (["check-lock-platforms"], "uv.lock"),
        (["check-justfile"], "standard recipes"),
        (["check-workflows"], "standard workflows"),
        (["check-dependabot"], "standard updates"),
        (["check-build-hooks"], "configured as expected"),
        (["check-repoutils-group"], "`repoutils` itself"),
        (["check-labels"], "defines the labels a repoutils project needs"),
        (["check-agents-md"], "within the 32,768-byte limit"),
    ],
)
def test_repo_checks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str], expected: str
) -> None:
    # They check the repo in the current directory: this one.
    monkeypatch.chdir(ROOT)
    assert cli.main(args) == 0
    assert expected in capsys.readouterr().out


def test_check_blame_ignore_revs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The directory has no .git-blame-ignore-revs, which the check reports.
    monkeypatch.chdir(tmp_path)
    assert cli.main(["check-blame-ignore-revs", "no-such-ref"]) == 1
    assert "Problems in .git-blame-ignore-revs" in capsys.readouterr().out


def test_check_screenshots_dir(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # This repo has no screenshots directory, which the check reports.
    monkeypatch.chdir(ROOT)
    assert cli.main(["check-screenshots-dir", "--dir", "no-such-dir"]) == 1
    assert "no-such-dir/.gitignore isn't tracked" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("args", "usage"),
    [
        (["check-blame-ignore-revs", "a", "b"], "[target]"),
        (["dependabot-relock"], "base-ref"),
        (["dependabot-uv"], "{show,check,bump}"),
        (["dependabot-merge", "--retries", "10"], "--retries"),
        (["github-releases"], "{check,bump}"),
        (["just-version"], "{check,bump}"),
        (["downstream"], "{list,plan,bump,finish,upgrade-issues}"),
        (["requirements-min-versions", "neither"], "{check,fix}"),
        (["check-attestations", "a", "b"], "[dist]"),
        (["labels"], "{check,ensure,dump}"),
        (["issues"], "{check}"),
        (["github-settings"], "{check,ensure,dump}"),
        (["repo-settings"], "{check,ensure,dump}"),
        (["secrets"], "{check,dump,check-workflows,environments,inspect,inspect-remote,export,export-remote,copy}"),
        (["variables"], "{check,dump,check-workflows}"),
        (["environments"], "{check,ensure,dump}"),
        (["deploy-keys"], "{check,ensure,dump}"),
        (["rulesets"], "{check,ensure,dump}"),
        (["actions-settings"], "{check,ensure,dump}"),
        (["security-settings"], "{check,ensure,dump}"),
    ],
)
def test_usage_errors(capsys: pytest.CaptureFixture[str], args: list[str], usage: str) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(args)
    assert exit_info.value.code == 2
    assert usage in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [
        ["post-comment", "1", "--name", "x"],
        ["post-patch-coverage", "1", "--report"],
        ["post-screenshots", "1", "--dir"],
    ],
)
def test_comment_posters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    # A missing report fails before anything talks to GitHub.
    monkeypatch.setenv("GITHUB_TOKEN", "unused")
    monkeypatch.setenv("SCREENSHOTS_TOKEN", "unused")
    assert cli.main([*args, str(tmp_path / "missing")]) == 1
    assert "missing" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("args", "config_text", "message", "needs_lock"),
    [
        (
            ["check-prose"],
            "[tool.repoutils.prose]\nfiles = 'README.md'\n",
            "[tool.repoutils.prose] files must be a list of strings",
            False,
        ),
        (
            ["check-prose", "--exit-zero"],
            "[tool.repoutils.prose]\nfiles = 'README.md'\n",
            "[tool.repoutils.prose] files must be a list of strings",
            False,
        ),
        (
            ["check-sentence-per-line"],
            "[tool.repoutils.sentence-per-line]\nfiles = 3\n",
            "[tool.repoutils.sentence-per-line] files must be a list of strings",
            False,
        ),
        (
            ["check-links"],
            "[tool.repoutils.links]\nfiles = 3\n",
            "[tool.repoutils.links] files must be a list of strings",
            False,
        ),
        (
            ["check-doubled-spaces"],
            "[tool.repoutils.doubled-spaces]\nfiles = 3\n",
            "[tool.repoutils.doubled-spaces] files must be a list of strings",
            False,
        ),
        (
            ["check-screenshots-dir"],
            "[tool.repoutils.screenshots]\ndir = 3\n",
            "[tool.repoutils.screenshots] dir must be a non-empty string",
            False,
        ),
        (
            ["check-justfile", "--exit-zero"],
            "[tool.repoutils.justfile]\nomit = 'lint'\n",
            "[tool.repoutils.justfile] omit must be a list of strings",
            False,
        ),
        (
            ["check-workflows", "--exit-zero"],
            "[tool.repoutils.workflows]\nomit = 'ci.yml'\n",
            "[tool.repoutils.workflows] omit must be a list of strings",
            False,
        ),
        (
            ["check-dependabot", "--exit-zero"],
            "[tool.repoutils.dependabot]\nlabels = 'dependencies'\n",
            "[tool.repoutils.dependabot] labels must be a list of strings",
            False,
        ),
        (
            ["check-build-hooks", "--exit-zero"],
            "[tool.repoutils]\nfeatures = 'pypi-publication'\n",
            "[tool.repoutils] features must be a list of strings",
            False,
        ),
        (
            ["check-labels", "--exit-zero"],
            "[tool.repoutils]\nlabels = 'upgrade:repoutils'\n",
            "[[tool.repoutils.labels]] must be an array of tables",
            False,
        ),
        (
            ["check-agents-md", "--exit-zero"],
            "[tool.repoutils.agents-md]\nmax-bytes = 'big'\n",
            "[tool.repoutils.agents-md] max-bytes must be a whole number, 0 or more",
            False,
        ),
        (
            ["check-duplicate-code", "--exit-zero"],
            "[tool.repoutils.duplicate-code]\nmin-similarity-lines = 0\n",
            "[tool.repoutils.duplicate-code] min-similarity-lines must be a whole number, 1 or more",
            False,
        ),
        (
            ["check-lock-platforms"],
            "[tool.repoutils.lock-platforms]\nsupported = 3\n",
            "[tool.repoutils.lock-platforms] supported must be a list of strings",
            True,
        ),
        (
            ["github-releases", "check"],
            '[tool.repoutils.github-releases.x]\nrepo = "o/r"\nfile = "pins.toml"\nassets = []\n',
            "[tool.repoutils.github-releases.x] assets must list at least one glob pattern",
            False,
        ),
        (
            ["post-comment", "1", "report.md", "--name", "x"],
            "[tool.repoutils]\ncomment-prefix = 3\n",
            "[tool.repoutils] comment-prefix must be a non-empty string without '-->'",
            False,
        ),
        (
            ["post-patch-coverage", "1"],
            "[tool.repoutils]\ncomment-prefix = 3\n",
            "[tool.repoutils] comment-prefix must be a non-empty string without '-->'",
            False,
        ),
        (
            ["post-screenshots", "1"],
            "[tool.repoutils]\ncomment-prefix = 3\n",
            "[tool.repoutils] comment-prefix must be a non-empty string without '-->'",
            False,
        ),
        (
            ["post-coverage-status", "0" * 40],
            "[tool.repoutils.coverage]\nproject-status = 3\n",
            "[tool.repoutils.coverage] project-status must be a non-empty string of 255 characters at most",
            False,
        ),
        (
            ["wait-for-base-coverage", "o/r", "abc"],
            "[tool.repoutils.coverage]\nproject-status = 3\n",
            "[tool.repoutils.coverage] project-status must be a non-empty string of 255 characters at most",
            False,
        ),
    ],
)
def test_bad_pyproject_setting_prints_one_line_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    config_text: str,
    message: str,
    needs_lock: bool,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text(config_text)
    if needs_lock:
        (tmp_path / "uv.lock").write_text("version = 1\n")
    assert cli.main(args) == 1
    assert capsys.readouterr().err == f"{message}\n"


@pytest.mark.parametrize(
    ("args", "needs_lock"),
    [
        (["check-prose"], False),
        (["check-prose", "--exit-zero"], False),
        (["check-justfile", "--exit-zero"], False),
        (["check-workflows", "--exit-zero"], False),
        (["check-dependabot", "--exit-zero"], False),
        (["check-build-hooks", "--exit-zero"], False),
        (["check-labels", "--exit-zero"], False),
        (["check-sentence-per-line"], False),
        (["check-links"], False),
        (["check-doubled-spaces"], False),
        (["check-screenshots-dir"], False),
        (["check-lock-platforms"], True),
        (["post-comment", "1", "report.md", "--name", "x"], False),
        (["post-patch-coverage", "1"], False),
        (["post-screenshots", "1"], False),
        (["post-coverage-status", "0" * 40], False),
        (["wait-for-base-coverage", "o/r", "abc"], False),
        # These read other tables of pyproject.toml, not [tool.repoutils].
        (["check-pins"], False),
        (["check-repoutils-group", "--exit-zero"], False),
        (["requirements-min-versions", "check"], True),
    ],
)
@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"[tool.repoutils\n", "pyproject.toml: Expected ']' at the end of a table declaration (at line 1, column 16)"),
        (b'[tool.repoutils]\nx = "\xff"\n', "pyproject.toml: not valid UTF-8"),
    ],
)
def test_unparsable_pyproject_prints_one_line_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    needs_lock: bool,
    content: bytes,
    message: str,
) -> None:
    # The message names the file, and --exit-zero doesn't forgive it.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_bytes(content)
    if needs_lock:
        (tmp_path / "uv.lock").write_text("version = 1\n")
    assert cli.main(args) == 1
    assert capsys.readouterr().err == f"{message}\n"


def test_other_value_error_keeps_its_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Only a ConfigError is the project's mistake: any other ValueError is a bug, so it isn't swallowed.
    def run(argv: list[str]) -> int:
        raise ValueError("a bug")

    monkeypatch.setattr(cli, "load", lambda name: run)
    with pytest.raises(ValueError, match="a bug"):
        cli.main(["check-prose"])


def test_ctrl_c_keeps_its_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    # The traceback shows where a command that hung was, so it isn't swallowed.
    def run(argv: list[str]) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "load", lambda name: run)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["agy-usage"])


def test_labels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # A project with no labels fails before anything talks to GitHub.
    monkeypatch.chdir(tmp_path)
    assert cli.main(["labels", "check"]) == 1
    assert "No labels are defined" in capsys.readouterr().err


def test_repo_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # A project with no settings fails before anything talks to GitHub.
    monkeypatch.chdir(tmp_path)
    assert cli.main(["repo-settings", "check"]) == 1
    assert "No repository settings are defined" in capsys.readouterr().err


def test_actions_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # A project with no Actions settings fails before anything talks to GitHub.
    monkeypatch.chdir(tmp_path)
    assert cli.main(["actions-settings", "check"]) == 1
    assert "No Actions settings are defined" in capsys.readouterr().err


def test_security_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # A project with no security settings fails before anything talks to GitHub.
    monkeypatch.chdir(tmp_path)
    assert cli.main(["security-settings", "check"]) == 1
    assert "No security settings are defined" in capsys.readouterr().err


def test_this_repos_security_settings_load() -> None:
    settings = {setting.key: value for setting, value in load_security_settings(ROOT).items()}
    assert settings["secret-protection"] is True


def test_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # A project with no secrets listed fails before anything talks to GitHub.
    monkeypatch.chdir(tmp_path)
    assert cli.main(["secrets", "check"]) == 1
    assert "No secrets are listed" in capsys.readouterr().err


def test_this_repos_secrets_match_its_workflows(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(ROOT)
    assert cli.main(["secrets", "check-workflows"]) == 0
    assert "The workflows use exactly the" in capsys.readouterr().out
    assert load_secrets(ROOT)["dependabot"] == ["DEPENDABOT_FIX_TOKEN"]


def test_variables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # A project with no variables listed fails before anything talks to GitHub.
    monkeypatch.chdir(tmp_path)
    assert cli.main(["variables", "check"]) == 1
    assert "No variables are listed" in capsys.readouterr().err


def test_this_repos_variables_match_its_workflows(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(ROOT)
    assert cli.main(["variables", "check-workflows"]) == 0
    assert "The workflows use exactly the" in capsys.readouterr().out
    assert load_variables(ROOT).lists == {"actions": ["DOWNSTREAM_REPOS", "MACOS_CI", "SECRETS_EXPORT_KEY"]}


def test_environments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # A project with no environments fails before anything talks to GitHub.
    monkeypatch.chdir(tmp_path)
    assert cli.main(["environments", "check"]) == 1
    assert "No environments are defined" in capsys.readouterr().err


def test_this_repos_environments_load() -> None:
    # Only a v* tag may deploy to pypi (issue #3).
    by_name = {environment.name: environment.settings for environment in load_environments(ROOT)}
    assert by_name["pypi"]["allowed-tags"] == ["v*"]
    assert by_name["pypi"]["reviewers"] == ["skissane"]
    assert by_name["pypi"]["prevent-self-review"] is False
    assert by_name["pypi"]["can-admins-bypass"] is False
    assert by_name["testpypi"]["deployment-branches"] == "all"


def test_deploy_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # A project that declares no deploy keys fails before anything talks to GitHub.
    monkeypatch.chdir(tmp_path)
    assert cli.main(["deploy-keys", "check"]) == 1
    assert "No deploy keys are declared" in capsys.readouterr().err


def test_this_repos_deploy_keys_load() -> None:
    # The release job's tag-pushing key, whose private half only the release environment holds.
    assert load_deploy_keys(ROOT) == [DeployKey("release", True, Secret("RELEASE_DEPLOY_KEY", "release"))]
    assert "release" in {environment.name for environment in load_environments(ROOT)}


def test_rulesets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # A project with no rulesets fails before anything talks to GitHub.
    monkeypatch.chdir(tmp_path)
    assert cli.main(["rulesets", "check"]) == 1
    assert "No rulesets are defined" in capsys.readouterr().err


def test_this_repos_rulesets_load() -> None:
    main = load_rulesets(ROOT)["main"]
    assert {"deletion", "non-fast-forward", "pull-request", "required-status-checks"} <= set(main["rules"])


def test_this_repos_settings_load() -> None:
    assert {setting.key for setting in load_settings(ROOT)} >= {"issues", "squash-merge.allow"}


def test_this_repos_actions_settings_load() -> None:
    keys = {setting.key for setting in actions_settings.load_settings(ROOT)}
    assert {"allowed-actions", "default-token-permissions"} <= keys


def test_this_repos_labels_load() -> None:
    labels = load_labels(ROOT)
    assert {"dependencies", "type:maintenance"} <= {label.name for label in labels}


def test_check_attestations(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "x-1.0-py3-none-any.whl").write_bytes(b"wheel")
    (tmp_path / "x-1.0-py3-none-any.whl.publish.attestation").write_text("{}")
    assert cli.main(["check-attestations", str(tmp_path)]) == 0
    assert "all 1 distributions" in capsys.readouterr().out


def test_claude_route(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("@claude review"))
    assert cli.main(["claude-route"]) == 0
    assert capsys.readouterr().out == "review\n"


def test_claude_self_test_prompt(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["claude-self-test-prompt", "--workflow", "claude.yml", "--pr", "3", "--base-ref", "main"]) == 0
    assert "Pull request #3\n" in capsys.readouterr().out


def test_claude_self_test_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file = tmp_path / "execution.json"
    file.write_text('[{"type": "result", "result": "All passed."}]', encoding="utf-8")
    assert (
        cli.main(["claude-self-test-report", "--workflow=claude.yml", f"--execution-file={file}", "--run-url=u"]) == 0
    )
    assert capsys.readouterr().out == "### Self-test of claude.yml\n\nAll passed.\n"


def test_comment_command(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("/autofix\n\n---\nfooter"))
    assert cli.main(["comment-command", "/autofix"]) == 0
    assert capsys.readouterr().out == "true\n"


def test_recreate_pr(capsys: pytest.CaptureFixture[str]) -> None:
    # An invalid URL fails before anything runs gh.
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["recreate-pr", "https://github.com/o/r/issues/1"])
    assert exit_info.value.code == 1
    assert "Invalid GitHub PR URL" in capsys.readouterr().err


def test_plan_issue(capsys: pytest.CaptureFixture[str]) -> None:
    # An invalid URL fails before anything talks to GitHub.
    assert cli.main(["plan-issue", "https://github.com/o/r/pull/1"]) == 1
    assert "Expected URL of the form" in capsys.readouterr().err


def test_implement_issue(capsys: pytest.CaptureFixture[str]) -> None:
    # An invalid URL fails before anything talks to GitHub.
    assert cli.main(["implement-issue", "--isolate", "https://github.com/o/r/pull/1"]) == 1
    assert "Expected URL of the form" in capsys.readouterr().err


def test_review_pr(capsys: pytest.CaptureFixture[str]) -> None:
    # An invalid URL fails before anything talks to GitHub.
    assert cli.main(["review-pr", "--isolate", "https://github.com/o/r/issues/1"]) == 1
    assert "Expected URL of the form" in capsys.readouterr().err


def test_git_config_setup_outside_a_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert cli.main(["git-config-setup"]) == 0


class _Response(io.BytesIO):
    """A urlopen response: its body, and the status the commands read."""

    status = 200


def test_wait_for_base_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def urlopen(request: urllib.request.Request, **kwargs: Any) -> _Response:
        assert request.full_url.startswith("https://api.github.com/repos/o/r/commits/abc/status?")
        statuses = [{"context": "coverage/project", "description": "98.50% (197/200 lines)"}]
        return _Response(json.dumps({"statuses": statuses}).encode())

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(github.no_redirect_opener, "open", urlopen)
    assert cli.main(["wait-for-base-coverage", "o/r", "abc"]) == 0
    assert "base commit abc has its coverage/project status (98.50% (197/200 lines))" in capsys.readouterr().out


def test_push_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    # A missing bundle fails before anything is pushed.
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("GITHUB_TOKEN", "unused")
    args = ["push-bundle", str(tmp_path / "missing.bundle"), "--branch", "x", "--start", "HEAD", "--repository", "o/r"]
    assert cli.main(args) == 1
    assert "git bundle verify" in capsys.readouterr().err


def test_actions_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[tuple[list[str], Path]] = []

    def run(command: list[str], *, cwd: Path, **kwargs: Any) -> None:
        ran.append((command, cwd))

    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["actions-lock", "--directory", str(tmp_path)]) == 0
    assert ran == [(["gh", "actions-lock"], tmp_path), (["gh", "actions-lock", "--verify"], tmp_path)]
