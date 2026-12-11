"""Clone a GitHub issue's repository, generate an implementation plan with the
Antigravity CLI (``agy``), and post it as a marked issue comment.

Requires ``gh`` (for cloning) on ``PATH``, and an authenticated ``agy`` on
``PATH`` too unless given ``--isolate``, which runs the image's ``agy`` in a
microVM through ``uvx`` and ``microsandbox``. Reads and posts comments with
``$GITHUB_TOKEN``, defaulting to ``gh auth token``. The comment starts with the
hidden marker ``<!-- repoutils-<name> -->`` so later runs can update or hide it
without picking up another repository's ``comment-prefix`` setting.

Unless given ``--include-untrusted`` (consider pairing with ``--isolate``), it
refuses an issue opened by anyone other than the repository's owner, members and
collaborators, and leaves out comments from anyone other than those people and
GitHub bots."""

import argparse
import os
import re
import shlex
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from repoutils import checkout, config, github, issue_agent
from repoutils.commands import agy_sandbox
from repoutils.docstrings import summary

PROG = "repoutils plan-issue"
DEFAULT_MARKER_NAME = "implementation-plan"
PLAN_COMMIT_RE = re.compile(r"^<!-- repoutils-plan-commit: ([0-9a-f]{40,64}) -->$")

_PLAN_STATE = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef { target { oid } }
    issue(number: $number) { lastEditedAt }
  }
}
"""


def plan_marker(marker_name: str = DEFAULT_MARKER_NAME) -> str:
    """Return the hidden HTML comment marker for a plan comment."""
    return f"<!-- {config.DEFAULT_COMMENT_PREFIX}-{marker_name} -->"


def format_plan_comment(marker: str, commit: str, plan_md: str) -> str:
    """Format a plan comment body with its marker and recorded commit SHA."""
    return f"{marker}\n<!-- repoutils-plan-commit: {commit} -->\n{plan_md}\n"


def extract_plan_commit(body: str, marker: str) -> str | None:
    """Return the recorded commit SHA from a marked plan comment, or None."""
    lines = body.splitlines()
    if len(lines) < 2 or lines[0] != marker:
        return None
    match = PLAN_COMMIT_RE.match(lines[1])
    return match.group(1) if match else None


def _head_commit(repo_dir: Path) -> str:
    """Return the checked-out HEAD commit SHA in ``repo_dir``."""
    return issue_agent.run_cmd(["git", "rev-parse", "HEAD"], cwd=repo_dir, env=checkout.git_env()).stdout.strip()


def fetch_plan_state(repo: str, number: int, token: str) -> tuple[str | None, str | None]:
    """Return ``(default_branch_sha, issue_last_edited_at)`` from GitHub's GraphQL API."""
    owner, name = repo.split("/", 1)
    data = github.graphql(_PLAN_STATE, {"owner": owner, "name": name, "number": number}, token)
    repository = data.get("repository") or {}
    default_ref = repository.get("defaultBranchRef") or {}
    target = default_ref.get("target") or {}
    sha = target.get("oid")
    issue = repository.get("issue") or {}
    last_edited_at = issue.get("lastEditedAt")
    return (
        sha if isinstance(sha, str) and sha else None,
        last_edited_at if isinstance(last_edited_at, str) and last_edited_at else None,
    )


def _parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _comment_time(comment: dict[str, Any]) -> datetime | None:
    return _parse_timestamp(comment.get("updated_at") or comment.get("created_at"))


def latest_plan_comment(comments: Sequence[dict[str, Any]], marker: str) -> dict[str, Any] | None:
    """Return the newest trusted comment starting with ``marker``, or None."""
    best: tuple[datetime, int, dict[str, Any]] | None = None
    epoch = datetime.min.replace(tzinfo=UTC)
    for idx, comment in enumerate(comments):
        if not issue_agent.is_trusted_comment(comment):
            continue
        if not str(comment.get("body") or "").startswith(marker):
            continue
        key = (_comment_time(comment) or epoch, idx)
        if best is None or key > (best[0], best[1]):
            best = (key[0], key[1], comment)
    return best[2] if best is not None else None


def _latest_plan_only(comments: Sequence[dict[str, Any]], marker: str) -> list[dict[str, Any]]:
    """Return ``comments`` without the plans that the newest trusted plan supersedes,
    such as another author's, which posting a plan doesn't replace."""
    latest = latest_plan_comment(comments, marker)
    return [
        comment for comment in comments if comment is latest or not str(comment.get("body") or "").startswith(marker)
    ]


def check_plan_current(
    comments: Sequence[dict[str, Any]],
    relevant_comments: Sequence[dict[str, Any]],
    *,
    marker: str,
    default_branch_sha: str | None,
    issue_last_edited_at: str | None,
) -> tuple[dict[str, Any] | None, str]:
    """Return ``(plan_comment, reason)`` if a current trusted plan exists, else ``(None, reason)``."""
    plan = latest_plan_comment(comments, marker)
    if plan is None:
        return None, "no existing plan"
    plan_commit = extract_plan_commit(str(plan.get("body") or ""), marker)
    if plan_commit is None:
        return None, "existing plan has no recorded commit"
    if default_branch_sha is None:
        return None, "default branch has no commit"
    if plan_commit != default_branch_sha:
        return None, f"default branch moved from {plan_commit[:12]} to {default_branch_sha[:12]}"
    plan_time = _comment_time(plan)
    if plan_time is None:
        return None, "existing plan has no valid timestamp"
    if issue_last_edited_at is not None:
        edited_time = _parse_timestamp(issue_last_edited_at)
        if edited_time is None or edited_time > plan_time:
            return None, "issue description was edited after the plan"
    for comment in relevant_comments:
        if str(comment.get("body") or "").startswith(marker):
            continue
        comment_time = _comment_time(comment)
        if comment_time is None or comment_time > plan_time:
            return None, "newer comment posted after the plan"
    return plan, f"reusing current plan for {plan_commit[:12]}"


def generate_plan(
    repo: str,
    issue_context: str,
    *,
    args: argparse.Namespace,
    agy_cmd: list[str],
    msb_cmd: Sequence[str],
    dangerously_skip_permissions: bool,
) -> tuple[str, str]:
    """Clone ``repo`` into a temporary directory, run Antigravity to generate a
    plan, and return ``(plan_md, head_commit)``."""
    with tempfile.TemporaryDirectory(prefix="issue-plan-") as tmp:
        repo_dir = Path(tmp) / "repo"

        print(f"Cloning {repo} into {repo_dir}...", file=sys.stderr)
        issue_agent.run_cmd(
            ["gh", "repo", "clone", f"github.com/{repo}", str(repo_dir), "--", "--depth", "1"],
            env=checkout.git_env(),
        )
        commit = _head_commit(repo_dir)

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
            dangerously_skip_permissions=dangerously_skip_permissions,
            isolate=args.isolate,
            name_prefix="plan-issue",
            read_only=True,
            setup=setup,
            memory=memory,
            msb_cmd=msb_cmd,
        )
    return plan_md, commit


def ensure_plan(
    repo: str,
    number: int,
    issue: dict[str, Any],
    comments: list[dict[str, Any]],
    prompt_comments: list[dict[str, Any]],
    *,
    args: argparse.Namespace,
    agy_cmd: list[str],
    msb_cmd: Sequence[str],
    token: str,
) -> tuple[dict[str, Any], str]:
    """Ensure the issue has a current plan (planning and posting if needed)
    and return ``(issue, issue_context)`` for implementation."""
    marker = plan_marker()
    if args.replan:
        need_plan, reason = True, "--replan requested"
    elif args.reuse_plan:
        existing = latest_plan_comment(comments, marker)
        need_plan = existing is None
        reason = "reusing existing plan (--reuse-plan)" if existing is not None else "no existing plan"
    else:
        default_sha, last_edited_at = fetch_plan_state(repo, number, token)
        current, reason = check_plan_current(
            comments,
            prompt_comments,
            marker=marker,
            default_branch_sha=default_sha,
            issue_last_edited_at=last_edited_at,
        )
        need_plan = current is None

    if not need_plan:
        print(f"Skipping planning for {repo}#{number}: {reason}.", file=sys.stderr)
        return issue, issue_agent.format_issue_context(issue, _latest_plan_only(prompt_comments, marker))

    print(f"Planning {repo}#{number}: {reason}.", file=sys.stderr)
    resolved_author = None if args.dry_run else github.comment_author(args.author, token)
    plan_context = issue_agent.format_issue_context(issue, prompt_comments, marker=marker)
    plan_md, plan_commit = generate_plan(
        repo,
        plan_context,
        args=args,
        agy_cmd=agy_cmd,
        msb_cmd=msb_cmd,
        # As for implementation, --isolate always passes it, which the read-only microVM makes safe.
        dangerously_skip_permissions=args.isolate or args.dangerously_skip_permissions,
    )
    plan_body = format_plan_comment(marker, plan_commit, plan_md)
    if args.dry_run:
        print(f"Dry run: passing unposted plan for {repo}#{number} directly to implementation.", file=sys.stderr)
        kept = [c for c in prompt_comments if not (c.get("body") or "").startswith(marker)]
        kept.append({"body": plan_body, "user": {"login": "plan-issue"}, "created_at": "unposted"})
        return issue, issue_agent.format_issue_context(issue, kept)

    print(f"Posting plan to {repo}#{number} with marker '{marker}'...", file=sys.stderr)
    github.post_marked_comment(repo, number, marker, plan_body, token, mode="replace", author=resolved_author)
    issue, comments = issue_agent.fetch_open_issue(repo, number, token)
    prompt_comments = issue_agent.prompt_comments(
        repo, number, issue, comments, include_untrusted=args.include_untrusted, verb="implement"
    )
    return issue, issue_agent.format_issue_context(issue, _latest_plan_only(prompt_comments, marker))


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
    marker = plan_marker(args.marker_name)

    print(f"Checking issue {repo}#{number}...", file=sys.stderr)
    issue, comments = issue_agent.fetch_open_issue(repo, number, token)
    # The update-only check below reads every comment, as the token's own
    # earlier plan may be a bot's, which isn't a collaborator.
    prompt_comments = issue_agent.prompt_comments(
        repo, number, issue, comments, include_untrusted=args.include_untrusted, verb="plan"
    )

    if args.skip_if_current:
        default_sha, last_edited_at = fetch_plan_state(repo, number, token)
        current, _reason = check_plan_current(
            comments,
            prompt_comments,
            marker=marker,
            default_branch_sha=default_sha,
            issue_last_edited_at=last_edited_at,
        )
        if current is not None:
            commit = extract_plan_commit(str(current.get("body") or ""), marker) or ""
            print(f"Skipping: {repo}#{number} already has a current plan for {commit[:12]}.")
            return 0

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

    plan_md, commit = generate_plan(
        repo,
        issue_context,
        args=args,
        agy_cmd=agy_cmd,
        msb_cmd=msb_cmd,
        dangerously_skip_permissions=args.dangerously_skip_permissions,
    )

    if args.dry_run:
        print(plan_md)
        return 0

    print(f"Posting comment to {repo}#{number} with marker '{marker}'...", file=sys.stderr)
    hidden = github.post_marked_comment(
        repo,
        number,
        marker,
        format_plan_comment(marker, commit, plan_md),
        token,
        mode=args.post_mode,
        author=resolved_author,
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
        default=DEFAULT_MARKER_NAME,
        help="Marker name for the comment (default: %(default)s -> <!-- repoutils-implementation-plan -->)",
    )
    parser.add_argument(
        "--post-mode",
        choices=github.COMMENT_MODES,
        default="replace",
        help="How to handle an existing marked comment (default: %(default)s)",
    )
    parser.add_argument(
        "--skip-if-current",
        action="store_true",
        help="Skip planning if a trusted comment already holds a current plan for the default branch's head",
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
        help="Pass agy's own --sandbox for host terminal sandboxing (default: off; use --isolate for a microVM)",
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
        "and include comments from untrusted authors (bots are always included; consider pairing with --isolate)",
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
