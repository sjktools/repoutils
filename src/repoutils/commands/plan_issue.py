"""Clone a GitHub issue's repository, generate an implementation plan with the
Antigravity CLI (``agy``), and post it as a marked issue comment.

Requires ``gh`` (for cloning) on ``PATH``, and an authenticated ``agy`` on
``PATH`` too unless given ``--isolate``, which runs the image's ``agy`` in a
microVM through ``uvx`` and ``microsandbox``. Reads and posts comments with
``$GITHUB_TOKEN``, defaulting to ``gh auth token``. The comment starts with the
hidden marker ``<!-- repoutils-<name> -->`` so later runs can update or hide it
without picking up another repository's ``comment-prefix`` setting.

Only text from the repository's owner, members and collaborators goes into the
prompt: it refuses an issue anyone else opened, and leaves out their comments,
unless given ``--include-untrusted`` (consider pairing with ``--isolate``)."""

import argparse
import os
import shlex
import sys
import tempfile
from pathlib import Path

from repoutils import config, github, issue_agent
from repoutils.commands import agy_sandbox
from repoutils.docstrings import summary

PROG = "repoutils plan-issue"


def build_prompt(issue_context: str, *, dev_env_installed: bool = False) -> str:
    """Build the headless Antigravity prompt."""
    env_note = (
        " The project's locked environment is installed and on `PATH`; if you run read-only "
        "checks or tests, run them as `AGENTS.md` says (for a repoutils project, `just check` "
        "and `just test`) rather than with `uv run --no-project --with`."
        if dev_env_installed
        else ""
    )
    return (
        "You are tasked with studying the GitHub issue below and the repository in the "
        "current working directory, then producing a concrete implementation plan.\n"
        "\n"
        "Instructions:\n"
        "1. Follow the repository's root `AGENTS.md` (loaded automatically) and check for "
        "any relevant `AGENTS.md` files in subdirectories you inspect.\n"
        "2. Study the issue description, all comments, and the relevant parts of the codebase.\n"
        f"3. Do NOT modify any files or run destructive commands; this is a planning-only pass.{env_note}\n"
        "4. Output ONLY the Markdown implementation plan (no preamble or conversational "
        "filler), structured clearly so it can be posted directly as a GitHub issue comment. "
        "Include:\n"
        "   - Summary of the goal / root cause\n"
        "   - Relevant files and components to change\n"
        "   - Step-by-step implementation plan\n"
        "   - Edge cases, risks, and testing strategy\n"
        "\n"
        f"{issue_context}\n"
    )


def _run(args: argparse.Namespace) -> int:
    repo, number = issue_agent.parse_issue_url(args.issue_url)
    if args.isolate and args.agy_cmd is not None:
        raise ValueError("--isolate cannot be combined with --agy-cmd.")
    agy_cmd = shlex.split(args.agy_cmd if args.agy_cmd is not None else "agy")
    if not agy_cmd:
        raise ValueError("--agy-cmd must not be empty.")
    agy_sandbox.validate_setup_args(args)
    agy_sandbox.validate_memory_args(args)
    agy_sandbox.validate_microsandbox_version(args.microsandbox_version, isolate=args.isolate)
    msb_cmd = agy_sandbox.microsandbox_command(args.microsandbox_version)
    token = os.environ.get("GITHUB_TOKEN") or github.gh_output("auth", "token")
    marker = f"<!-- {config.DEFAULT_COMMENT_PREFIX}-{args.marker_name} -->"

    print(f"Checking issue {repo}#{number}...", file=sys.stderr)
    issue, comments = issue_agent.fetch_open_issue(repo, number, token)
    # The update-only check below reads every comment, as the token's own
    # earlier plan may be a bot's, which isn't a collaborator.
    prompt_comments = issue_agent.prompt_comments(
        repo, number, issue, comments, include_untrusted=args.include_untrusted, verb="plan"
    )

    resolved_author: str | None = args.author
    if args.post_mode in {"replace", "update-only"} and not args.dry_run:
        resolved_author = github.comment_author(args.author, token)
        if args.post_mode == "update-only":
            has_earlier = any(
                (comment.get("body") or "").startswith(marker)
                and (comment.get("user") or {}).get("login") == resolved_author
                for comment in comments
            )
            if not has_earlier:
                print(f"Not posting: {repo}#{number} has no earlier comment to update.")
                return 0

    issue_context = issue_agent.format_issue_context(issue, prompt_comments, marker=marker)

    if args.isolate:
        issue_agent.ensure_sandbox_volume(msb_cmd=msb_cmd)

    with tempfile.TemporaryDirectory(prefix="issue-plan-") as tmp:
        repo_dir = Path(tmp) / "repo"

        print(f"Cloning {repo} into {repo_dir}...", file=sys.stderr)
        issue_agent.run_cmd(["gh", "repo", "clone", f"github.com/{repo}", str(repo_dir), "--", "--depth", "1"])

        setup = agy_sandbox.setup_steps(args, repo_dir)
        memory = agy_sandbox.memory(args.memory, repo_dir) if args.isolate else agy_sandbox.DEFAULT_MEMORY
        model_label = args.model or "default"
        isolated_note = ", isolated in microsandbox" if args.isolate else ""
        print(f"Running Antigravity ({model_label}, effort={args.effort}{isolated_note})...", file=sys.stderr)
        prompt = build_prompt(issue_context, dev_env_installed=args.isolate and agy_sandbox.has_synced_env(setup))
        plan_md = issue_agent.run_antigravity(
            repo_dir,
            prompt,
            model=args.model,
            effort=args.effort,
            agy_cmd=agy_cmd,
            sandbox=args.sandbox,
            dangerously_skip_permissions=args.dangerously_skip_permissions,
            isolate=args.isolate,
            name_prefix="plan-issue",
            read_only=True,
            setup=setup,
            memory=memory,
            msb_cmd=msb_cmd,
        )

    if args.dry_run:
        print(plan_md)
        return 0

    print(f"Posting comment to {repo}#{number} with marker '{marker}'...", file=sys.stderr)
    hidden = github.post_marked_comment(
        repo, number, marker, f"{marker}\n{plan_md}\n", token, mode=args.post_mode, author=resolved_author
    )
    if hidden is None:
        print(f"Not posting: {repo}#{number} has no earlier comment to update.")
    elif args.post_mode == "hide-previous":
        print(f"Posted plan to {repo}#{number}, and hid {hidden} earlier comment(s).")
    else:
        print(f"Posted plan to {repo}#{number}.")
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=summary(__doc__),
        epilog="Reads and posts comments with $GITHUB_TOKEN, defaulting to `gh auth token`.",
    )
    parser.add_argument("issue_url", help="URL to the GitHub issue")
    parser.add_argument(
        "--model",
        default=None,
        help="Antigravity model to use (default: agy's configured default)",
    )
    parser.add_argument(
        "--effort",
        choices=issue_agent.EFFORT_CHOICES,
        default="medium",
        help="Antigravity effort level (default: %(default)s)",
    )
    parser.add_argument(
        "--marker-name",
        default="implementation-plan",
        help="Marker name for the comment (default: %(default)s -> <!-- repoutils-implementation-plan -->)",
    )
    parser.add_argument(
        "--post-mode",
        choices=github.COMMENT_MODES,
        default="replace",
        help="How to handle an existing marked comment (default: %(default)s)",
    )
    parser.add_argument(
        "--author",
        help="Login the token comments as, e.g. github-actions[bot], to find the comment to edit "
        "(default: looked up, which only works for a user token; used only by replace and update-only)",
    )
    parser.add_argument(
        "--agy-cmd",
        default=None,
        help="Command prefix used to invoke Antigravity (default: agy; not allowed with --isolate)",
    )
    parser.add_argument(
        "--isolate",
        action="store_true",
        help="Run agy inside a microsandbox microVM using the agy-auth volume "
        "with the cloned repository mounted read-only (recommended with --include-untrusted)",
    )
    agy_sandbox.add_setup_arguments(parser)
    agy_sandbox.add_memory_argument(parser)
    agy_sandbox.add_microsandbox_version_argument(parser)
    parser.add_argument(
        "--sandbox",
        action="store_true",
        help="Pass --sandbox to agy to enable terminal sandboxing (default: off)",
    )
    parser.add_argument(
        "--dangerously-skip-permissions",
        action="store_true",
        help="Pass --dangerously-skip-permissions to agy",
    )
    parser.add_argument(
        "--include-untrusted",
        action="store_true",
        help="Plan an issue opened by someone who isn't an owner, member or collaborator, "
        "and include such people's comments (consider pairing with --isolate)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the generated plan to stdout instead of posting to GitHub",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    return github.guarded(f"{github.annotation('error')}{PROG}: ", lambda: _run(args))


run = main
