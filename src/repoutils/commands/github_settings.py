"""Run every GitHub settings command in one go.

``check`` and ``ensure`` run each GitHub settings command whose table
``pyproject.toml`` has, and say which they skip.
``dump`` runs every command, as dump doesn't read ``pyproject.toml``.

``secrets`` and ``variables`` have no ``ensure`` mode, as ``pyproject.toml``
holds no values, so ``ensure`` skips them.
``ensure`` stops at the first command that fails, so that, for example, a
deploy key's secret isn't set in an environment whose protection didn't apply.
Stdlib-only, like every repoutils command."""

import argparse
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from repoutils import config, github, secret_lists, settings_modes
from repoutils.commands import (
    actions_settings,
    deploy_keys,
    environments,
    labels,
    repo_settings,
    rulesets,
    secrets,
    security_settings,
    variables,
)
from repoutils.docstrings import summary


def _has_table(name: str) -> Callable[[dict[str, Any]], bool]:
    return lambda table: name in table


def _has_secrets(table: dict[str, Any]) -> bool:
    # [tool.repoutils.secrets] with only `other` is for `secrets check-workflows`, which `secrets check` refuses.
    # Loading it raises ConfigError if it's malformed, so a bad table fails rather than being skipped.
    if "secrets" not in table:
        return False
    return bool(secret_lists.load_secrets()) or secret_lists.load_environment_secrets() is not None


def _has_variables(table: dict[str, Any]) -> bool:
    # As for secrets: `other` alone is for check-workflows, and a malformed table raises ConfigError.
    return "variables" in table and variables.checks_anything(variables.load())


@dataclass(frozen=True)
class Command:
    name: str
    run: Callable[[list[str]], int]
    # Whether [tool.repoutils] configures the command, so that `check` and `ensure` have something to do.
    configured: Callable[[dict[str, Any]], bool]
    has_ensure: bool = True
    has_fail_on_unexpected: bool = False


# In the order ensure must run: environments before the deploy keys whose secrets they hold.
COMMANDS = [
    Command("labels", labels.main, _has_table("labels"), has_fail_on_unexpected=True),
    Command("repo-settings", repo_settings.main, _has_table("repo-settings")),
    Command("rulesets", rulesets.main, _has_table("rulesets"), has_fail_on_unexpected=True),
    Command("environments", environments.main, _has_table("environments"), has_fail_on_unexpected=True),
    Command("actions-settings", actions_settings.main, _has_table("actions-settings")),
    Command("secrets", secrets.main, _has_secrets, has_ensure=False, has_fail_on_unexpected=True),
    Command("variables", variables.main, _has_variables, has_ensure=False, has_fail_on_unexpected=True),
    Command("deploy-keys", deploy_keys.main, _has_table("deploy-keys"), has_fail_on_unexpected=True),
    Command("security-settings", security_settings.main, _has_table("security-settings")),
]


def _command_args(command: Command, mode: str, repo: str, *, exit_zero: bool, fail_on_unexpected: bool) -> list[str]:
    args = [mode, "--repo", repo]
    if mode == "check" and exit_zero:
        args.append("--exit-zero")
    if mode == "check" and fail_on_unexpected and command.has_fail_on_unexpected:
        args.append("--fail-on-unexpected")
    return args


def _selected(mode: str, table: dict[str, Any]) -> list[Command]:
    selected = []
    for command in COMMANDS:
        if mode == "ensure" and not command.has_ensure:
            print(f"Skipped {command.name}: it has no ensure.", file=sys.stderr)
        elif mode != "dump" and not command.configured(table):
            print(f"Skipped {command.name}: pyproject.toml doesn't configure it.", file=sys.stderr)
        else:
            selected.append(command)
    return selected


def _run(commands: list[Command], mode: str, repo: str, *, exit_zero: bool, fail_on_unexpected: bool) -> int:
    failed = []
    for i, command in enumerate(commands):
        if mode == "dump":
            if i:
                print()
        else:
            print(f"== repoutils {command.name} {mode}")
        args = _command_args(command, mode, repo, exit_zero=exit_zero, fail_on_unexpected=fail_on_unexpected)
        if command.run(args):
            failed.append(command.name)
            if mode == "ensure":
                skipped = [c.name for c in commands[i + 1 :]]
                if skipped:
                    print(
                        f"Stopped after {command.name} failed, without running {', '.join(skipped)}.", file=sys.stderr
                    )
                break
    if failed:
        print(f"Failed: {', '.join(failed)}.", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="repoutils github-settings",
        description=summary(__doc__),
    )
    settings_modes.add_modes(
        parser,
        check="run the check of every GitHub settings command pyproject.toml configures",
        ensure="run the ensure of every GitHub settings command pyproject.toml configures, except secrets and "
        "variables",
        ensure_description="Run the ensure of every GitHub settings command pyproject.toml configures, "
        "except secrets and variables, "
        "stopping at the first that fails.",
        dump="run the dump of every GitHub settings command",
        dump_description="Run the dump of every GitHub settings command.",
        exit_zero_when="settings need ensure",
        fail_on_unexpected="pass --fail-on-unexpected to the commands that have it",
    )
    args = parser.parse_args(argv)

    def go() -> int:
        table = {} if args.mode == "dump" else config.load()
        commands = _selected(args.mode, table)
        if not commands:
            print("pyproject.toml configures none of the GitHub settings commands.", file=sys.stderr)
            return 1
        # Asked for here, so that a failure to get either stops before any command runs. The token is
        # asked of gh once, and each command reuses it.
        github.token()
        return _run(
            commands,
            args.mode,
            github.repo(args.repo),
            exit_zero=getattr(args, "exit_zero", False),
            fail_on_unexpected=getattr(args, "fail_on_unexpected", False),
        )

    return github.guarded("", go)


run = main
