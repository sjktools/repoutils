"""The ``repoutils`` command: ``repoutils <command> [args...]``.

Each command is a module in ``repoutils.commands`` with a ``run(argv) -> int``
function, which parses its own arguments. Modules are imported only when their
command runs, so ``repoutils --help`` stays fast.
"""

import importlib
import io
import sys
from collections.abc import Callable
from dataclasses import dataclass

from repoutils import terminal


@dataclass(frozen=True)
class Command:
    name: str
    module: str
    summary: str


GROUPS: dict[str, list[Command]] = {
    "New projects": [
        Command("create", "create", "Make a new project that uses repoutils, and commit it, ready for its first push"),
    ],
    "Repo hygiene": [
        Command(
            "check-whitespace",
            "check_whitespace",
            "Check Git-tracked text files for trailing whitespace and bad line endings",
        ),
        Command(
            "check-sentence-per-line", "check_sentence_per_line", "Check Markdown files keep one sentence per line"
        ),
        Command(
            "check-doubled-spaces",
            "check_doubled_spaces",
            "Check Markdown prose for doubled spaces between words, or collapse them",
        ),
        Command(
            "check-prose",
            "check_prose",
            "Check Markdown prose for long, clause-heavy sentences, or too many short ones",
        ),
        Command("check-links", "check_links", "Check relative links in Markdown files point at files and headings"),
        Command(
            "check-blame-ignore-revs", "check_blame_ignore_revs", "Check .git-blame-ignore-revs lists real commits"
        ),
        Command("check-screenshots-dir", "check_screenshots_dir", "Check only .gitignore is tracked in screenshots/"),
        Command("git-config-setup", "git_config_setup", "Set the repo's local Git config (blame.ignoreRevsFile)"),
        Command("long-files", "long_files", "List files over the line limit, or post that to a PR"),
        Command("check-justfile", "check_justfile", "Check the justfile has the standard recipes and dependencies"),
        Command("check-workflows", "check_workflows", "Check the project has the standard GitHub Actions workflows"),
        Command(
            "check-build-hooks",
            "check_build_hooks",
            "Check pyproject.toml enables and configures repoutils' build hooks",
        ),
        Command(
            "check-repoutils-group",
            "check_repoutils_group",
            "Check pyproject.toml has a repoutils dependency group, included in dev",
        ),
        Command("check-labels", "check_labels", "Check pyproject.toml defines the labels a repoutils project needs"),
        Command("check-agents-md", "check_agents_md", "Check AGENTS.md is no larger than Codex reads (32 KiB)"),
        Command("ruff-check", "ruff_check", "Run ruff check without its cache, failing on any warning it gives"),
        Command("check-duplicate-code", "check_duplicate_code", "Check the code for copy-pasted blocks with pylint"),
    ],
    "GitHub Actions workflows": [
        Command("actions-lock", "actions_lock", "Regenerate actions.lock, relocking if verification fails"),
        Command("check-pins", "check_pins", "Check workflows pin the project's uv, just and locked packages' actions"),
        Command("just-version", "just_version", "Check for, or bump the project to, a newer minor release of just"),
        Command("check-checkout-credentials", "check_checkout_credentials", "Check checkouts set persist-credentials"),
        Command("autofix", "autofix", "Run the PR Fixes workflow on a PR, and wait for its fixes to be pushed"),
        Command("testpypi", "testpypi", "Start a TestPyPI dev release of a PR's branch with the Publish workflow"),
        Command("claude-route", "claude_route", "Decide which Claude workflow a comment (on stdin) is for"),
        Command(
            "claude-self-test-prompt", "claude_self_test_prompt", "Print the prompt of a Claude workflow's self-test"
        ),
        Command("claude-self-test-report", "claude_self_test_report", "Print a Claude workflow's self-test report"),
        Command("comment-command", "comment_command", "Decide whether a comment (on stdin) is a given command"),
        Command("push-bundle", "push_bundle", "Check a Git bundle's commits, and push them to a branch with a lease"),
        Command("bump-version", "bump_version", "Bump the project's version, or open a PR that bumps it"),
        Command("release-tag", "release_tag", "Tag the project's version over SSH, and create its GitHub release"),
    ],
    "uv and Dependabot": [
        Command(
            "requirements-min-versions", "requirements_min_versions", "Check or fix dependency minimums vs uv.lock"
        ),
        Command("dependabot-relock", "dependabot_relock", "Re-lock a Dependabot branch's uv.lock with this uv"),
        Command("check-lock-platforms", "check_lock_platforms", "Check uv.lock only has wheels for allowed platforms"),
        Command("dependabot-uv", "dependabot_uv", "Print, check or bump to Dependabot's uv version"),
        Command("check-dependabot", "check_dependabot", "Check .github/dependabot.yml has the standard updates"),
        Command("dependabot-merge", "dependabot_merge", "Sync and squash-merge clean Dependabot PRs, one at a time"),
        Command(
            "downstream",
            "downstream",
            "List downstream repositories, bump one to a release of this package, or open their upgrade issues",
        ),
    ],
    "Pinned GitHub releases": [
        Command("github-releases", "github_releases", "Check for, or bump to, a newer release whose assets are pinned"),
    ],
    "PR reporting": [
        Command(
            "post-comment", "post_comment", "Post a Markdown file to a PR or issue, editing or hiding the last one"
        ),
        Command("find-comment", "find_comment", "Tell whether a PR or issue has a comment with a marker, as JSON"),
        Command("added-strings", "added_strings", "List configured strings a PR adds, or post that to a PR"),
        Command("post-patch-coverage", "post_patch_coverage", "Post a diff-cover patch coverage report to a PR"),
        Command("post-coverage-status", "post_coverage_status", "Post a project's coverage as a commit status"),
        Command("wait-for-base-coverage", "wait_for_base_coverage", "Wait for a PR base's coverage/project status"),
        Command("post-screenshots", "post_screenshots", "Post screenshots to a PR as a comment"),
        Command("recreate-pr", "recreate_pr", "Recreate a PR as a draft and close the original"),
        Command("review-pr", "review_pr", "Review a PR with agy or Codex and post the review as a comment"),
    ],
    "Issues": [
        Command("issues", "issues", "Report open issues that break the label rules or have a blank body"),
        Command("plan-issue", "plan_issue", "Plan an issue with agy or Codex and post the plan as a comment"),
        Command(
            "implement-issue",
            "implement_issue",
            "Implement an issue with agy or Codex and open a draft PR that closes it",
        ),
        Command("agent-self-test", "agent_self_test", "Check what an agent can read of GitHub and the web"),
    ],
    "GitHub repository": [
        Command("github-settings", "github_settings", "Run check, dump or ensure across all GitHub settings commands"),
        Command("labels", "labels", "Check or create the issue and PR labels pyproject.toml defines"),
        Command("repo-settings", "repo_settings", "Check or change the repository settings pyproject.toml gives"),
        Command("environments", "environments", "Check or create the deployment environments pyproject.toml defines"),
        Command("secrets", "secrets", "Check the repository has the secrets pyproject.toml names, or say what each is"),
        Command("variables", "variables", "Check the repository has the variables pyproject.toml names, with values"),
        Command(
            "deploy-keys", "deploy_keys", "Check or create the deploy keys pyproject.toml declares, and their secrets"
        ),
        Command("rulesets", "rulesets", "Check, create or update the rulesets pyproject.toml defines"),
        Command("actions-settings", "actions_settings", "Check or change the Actions settings pyproject.toml gives"),
        Command("security-settings", "security_settings", "Check or change the security settings pyproject.toml gives"),
    ],
    "Releases": [
        Command("check-attestations", "check_attestations", "Check every distribution has a PEP 740 attestation"),
        Command("check-install", "check_install", "Check a wheel or a released version installs and gives its commit"),
        Command("version", "version", "Print repoutils' version, the commit it was built from, and where it runs"),
    ],
    "AI tools": [
        Command("agy-sandbox", "agy_sandbox", "Initialize the agy-auth microsandbox volume and launch Antigravity"),
        Command("agy-usage", "agy_usage", "Print Antigravity usage, optionally as pretty-printed JSON or in a sandbox"),
        Command("codex-usage", "codex_usage", "Print Codex usage, optionally as pretty-printed JSON"),
    ],
}

COMMANDS = {command.name: command for commands in GROUPS.values() for command in commands}


def usage() -> str:
    width = max(len(name) for name in COMMANDS)
    lines = ["usage: repoutils <command> [args...]", "", "Commands:"]
    for group, commands in GROUPS.items():
        lines += ["", f"  {group}:"]
        lines += [f"    {command.name:<{width}}  {command.summary}" for command in commands]
    lines += ["", "Run `repoutils <command> --help` for a command's options."]
    return "\n".join(lines)


def load(name: str) -> Callable[[list[str]], int]:
    """The ``run`` function of the named command."""
    run: Callable[[list[str]], int] = importlib.import_module(f"repoutils.commands.{COMMANDS[name].module}").run
    return run


def main(argv: list[str] | None = None) -> int:
    # Line-buffer stdout even on a pipe (e.g. Actions logs), so commands need no flush=True.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] in ("-h", "--help", "help"):
        print(usage())
        return 0 if args else 2
    if args[0] == "--version":
        return load("version")(["--short"])
    if args[0] not in COMMANDS:
        print(f"repoutils: unknown command {args[0]!r}\n\n{usage()}", file=sys.stderr)
        return 2
    # Imported here, as the commands are, to keep `repoutils --help` fast.
    from repoutils.config import ConfigError  # noqa: PLC0415

    try:
        # A program the command runs, such as microsandbox, may turn off echo,
        # and Ctrl+C may stop it before it turns echo back on.
        with terminal.kept():
            return load(args[0])(args[1:])
    except ConfigError as error:
        # Only what pyproject.toml gets wrong: any other error is a bug, and keeps its traceback.
        print(error, file=sys.stderr)
        return 1
