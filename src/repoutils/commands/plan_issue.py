"""Clone a GitHub issue's repository, generate an implementation plan with
Antigravity, Codex or Claude Code, and post it as a marked issue comment.

Both modes require ``gh`` on ``PATH`` for cloning. On the host, sign in to
``agy`` (the default), ``codex`` or ``claude`` and put the selected CLI on ``PATH``.
With ``--isolate``, ``uvx`` runs ``microsandbox`` with the selected CLI in its image.
Reads and posts comments with
``$GITHUB_TOKEN``, defaulting to ``gh auth token``. With ``--isolate``, the agent
gets that token as a placeholder that microsandbox swaps for it only in requests
to ``api.github.com``, unless given ``--no-github-token`` or ``--include-untrusted``.
The comment starts with the
hidden marker ``<!-- repoutils-<name> -->`` so later runs can update or hide it
without picking up another repository's ``comment-prefix`` setting. It ends with
a footer naming the agent and any known model.

Unless given ``--include-untrusted`` (consider pairing with ``--isolate``), it
refuses an issue opened by anyone other than the repository's owner, members and
collaborators, and leaves out comments from anyone other than those people and
the bots that ``[tool.repoutils.agy] trusted-bots`` names on the default branch
(by default ``github-actions[bot]``)."""

import argparse
import shlex
import sys
import tempfile
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any

from repoutils import agent_comments, agent_harness, agent_trust, checkout, github, github_comments, issue_agent
from repoutils.commands import agy_sandbox
from repoutils.docstrings import summary

PROG = "repoutils plan-issue"
DEFAULT_MARKER_NAME = "implementation-plan"
PLAN_COMMIT_KIND = "plan-commit"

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
    return agent_comments.marker(marker_name)


def format_plan_comment(
    marker: str,
    commit: str,
    plan_md: str,
    *,
    model: agent_harness.AgentModel | None = None,
    harness: str = agent_harness.DEFAULT_HARNESS,
    command: str = "plan-issue",
) -> str:
    """Format a plan comment body with its marker, recorded commit SHA, and a
    footer naming ``model`` and the ``command`` that ran the agent."""
    footer = agent_comments.footer(command, model, harness)
    return agent_comments.format_comment(marker, PLAN_COMMIT_KIND, commit, plan_md, footer_text=footer)


def extract_plan_commit(body: str, marker: str) -> str | None:
    """Return the recorded commit SHA from a marked plan comment, or None."""
    return agent_comments.recorded_commit(body, marker, PLAN_COMMIT_KIND)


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


def latest_plan_comment(
    comments: Sequence[dict[str, Any]], marker: str, *, trusted_bots: Collection[str] = agent_trust.DEFAULT_TRUSTED_BOTS
) -> dict[str, Any] | None:
    """Return the newest comment starting with ``marker`` from a trusted author or one of ``trusted_bots``, or None."""
    return agent_comments.latest(comments, marker, trusted_bots=trusted_bots)


def _latest_plan_only(
    comments: Sequence[dict[str, Any]], marker: str, trusted_bots: Collection[str]
) -> list[dict[str, Any]]:
    """Return ``comments`` without the plans that the newest trusted plan supersedes,
    such as another author's, which posting a plan doesn't replace."""
    latest = latest_plan_comment(comments, marker, trusted_bots=trusted_bots)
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
    trusted_bots: Collection[str] = agent_trust.DEFAULT_TRUSTED_BOTS,
) -> tuple[dict[str, Any] | None, str]:
    """Return ``(plan_comment, reason)`` if a current trusted plan exists, else ``(None, reason)``."""
    plan = latest_plan_comment(comments, marker, trusted_bots=trusted_bots)
    if plan is None:
        return None, "no existing plan"
    plan_commit = extract_plan_commit(str(plan.get("body") or ""), marker)
    if plan_commit is None:
        return None, "existing plan has no recorded commit"
    if default_branch_sha is None:
        return None, "default branch has no commit"
    if plan_commit != default_branch_sha:
        return None, f"default branch moved from {plan_commit[:12]} to {default_branch_sha[:12]}"
    plan_time = agent_comments.item_time(plan)
    if plan_time is None:
        return None, "existing plan has no valid timestamp"
    if issue_last_edited_at is not None:
        edited_time = agent_comments.parse_timestamp(issue_last_edited_at)
        if edited_time is None or edited_time > plan_time:
            return None, "issue description was edited after the plan"
    for comment in relevant_comments:
        if agent_comments.is_marked(comment, marker):
            continue
        comment_time = agent_comments.item_time(comment)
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
    ask_model: bool,
    github_token: str | None = None,
) -> tuple[str, str, agent_harness.AgentModel | None]:
    """Clone ``repo`` into a temporary directory, run the agent to generate a
    plan, and return ``(plan_md, head_commit, model)``, querying the harness for attribution
    only if ``ask_model``. An isolated agent gets ``github_token`` for ``api.github.com``."""
    with tempfile.TemporaryDirectory(prefix="issue-plan-") as tmp:
        repo_dir = Path(tmp) / "repo"

        print(f"Cloning {repo} into {repo_dir}...", file=sys.stderr)
        issue_agent.run_cmd(
            ["gh", "repo", "clone", f"github.com/{repo}", str(repo_dir)],
            env=checkout.git_env(),
        )
        issue_agent.check_git_config(repo_dir)
        commit = _head_commit(repo_dir)

        setup = agy_sandbox.setup_steps(args, repo_dir)
        memory = agy_sandbox.memory(args.memory, repo_dir) if args.isolate else agy_sandbox.DEFAULT_MEMORY
        agent_harness.log_run(args)
        prompt = build_prompt(
            issue_context,
            dev_env_installed=args.isolate and agy_sandbox.has_synced_env(setup),
            isolate=args.isolate,
            harness=args.harness,
            github_token=github_token is not None,
        )
        agent_run = issue_agent.run_agent_result(
            repo_dir,
            prompt,
            model=args.model,
            effort=args.effort,
            agy_cmd=agy_cmd,
            harness=args.harness,
            sandbox=args.sandbox,
            dangerously_skip_permissions=dangerously_skip_permissions,
            isolate=args.isolate,
            name_prefix="plan-issue",
            read_only=True,
            setup=setup,
            memory=memory,
            msb_cmd=msb_cmd,
            ask_model=ask_model,
            github_token=github_token,
        )
    return agent_run.response, commit, agent_run.model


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
    trusted_bots: Collection[str] = agent_trust.DEFAULT_TRUSTED_BOTS,
) -> tuple[dict[str, Any], str]:
    """Ensure the issue has a current plan (planning and posting if needed)
    and return ``(issue, issue_context)`` for implementation."""
    marker = plan_marker()
    if args.replan:
        need_plan, reason = True, "--replan requested"
    elif args.reuse_plan:
        existing = latest_plan_comment(comments, marker, trusted_bots=trusted_bots)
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
            trusted_bots=trusted_bots,
        )
        need_plan = current is None

    if not need_plan:
        print(f"Skipping planning for {repo}#{number}: {reason}.", file=sys.stderr)
        return issue, issue_agent.format_issue_context(issue, _latest_plan_only(prompt_comments, marker, trusted_bots))

    print(f"Planning {repo}#{number}: {reason}.", file=sys.stderr)
    resolved_author = None if args.dry_run else github_comments.comment_author(args.author, token)
    plan_context = issue_agent.format_issue_context(issue, prompt_comments, marker=marker)
    plan_md, plan_commit, model = generate_plan(
        repo,
        plan_context,
        args=args,
        agy_cmd=agy_cmd,
        msb_cmd=msb_cmd,
        # As for implementation, --isolate always passes it, which the read-only microVM makes safe.
        dangerously_skip_permissions=args.isolate or args.dangerously_skip_permissions,
        # An unposted plan on a dry run needs no footer.
        ask_model=not args.dry_run,
        github_token=agent_harness.vm_github_token(args, token),
    )
    if args.dry_run:
        # The unposted plan goes only into the implementation prompt, so it gets no footer.
        plan_body = agent_comments.format_comment(marker, PLAN_COMMIT_KIND, plan_commit, plan_md)
        print(f"Dry run: passing unposted plan for {repo}#{number} directly to implementation.", file=sys.stderr)
        kept = [c for c in prompt_comments if not (c.get("body") or "").startswith(marker)]
        kept.append({"body": plan_body, "user": {"login": "plan-issue"}, "created_at": "unposted"})
        return issue, issue_agent.format_issue_context(issue, kept)

    plan_body = format_plan_comment(
        marker, plan_commit, plan_md, harness=args.harness, model=model, command="implement-issue --plan"
    )
    print(f"Posting plan to {repo}#{number} with marker '{marker}'...", file=sys.stderr)
    github_comments.post_marked_comment(repo, number, marker, plan_body, token, mode="replace", author=resolved_author)
    issue, comments = issue_agent.fetch_open_issue(repo, number, token)
    prompt_comments = agent_trust.prompt_comments(
        repo,
        number,
        issue,
        comments,
        include_untrusted=args.include_untrusted,
        verb="implement",
        trusted_bots=trusted_bots,
    )
    return issue, issue_agent.format_issue_context(issue, _latest_plan_only(prompt_comments, marker, trusted_bots))


def build_prompt(
    issue_context: str,
    *,
    dev_env_installed: bool = False,
    harness: str = agent_harness.DEFAULT_HARNESS,
    isolate: bool = False,
    github_token: bool = False,
) -> str:
    """Build the headless agent prompt, with ``harness``'s sandbox note, if it has one,
    and the note on reading references, which says whether an isolated agent has ``github_token``."""
    github_note = agent_harness.github_note(isolate=isolate, github_token=github_token, report_in="the plan")
    env_note = (
        " The project's locked environment is installed and on `PATH`; if you run read-only "
        "checks or tests, run them as `AGENTS.md` says (for a repoutils project, `just check` "
        "and `just test`) rather than with `uv run --no-project --with`."
        if dev_env_installed
        else ""
    )
    env_note += agent_harness.sandbox_note(harness, read_only=True, isolate=isolate)
    return (
        "You are tasked with studying the GitHub issue below and the repository in the "
        "current working directory, then producing a concrete implementation plan.\n"
        "\n"
        "Instructions:\n"
        "1. Follow the repository's root `AGENTS.md` (loaded automatically) and check for "
        "any relevant `AGENTS.md` files in subdirectories you inspect.\n"
        f"2. Study the issue description, all comments, and the relevant parts of the codebase.{github_note}\n"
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
    agent_harness.validate_harness(args)
    repo, number = issue_agent.parse_issue_url(args.issue_url)
    if args.isolate and args.agy_cmd is not None:
        raise ValueError("--isolate cannot be combined with --agy-cmd.")
    agy_cmd = shlex.split(args.agy_cmd if args.agy_cmd is not None else "agy")
    if not agy_cmd:
        raise ValueError("--agy-cmd must not be empty.")
    agy_sandbox.validate_setup_args(args)
    agy_sandbox.validate_memory_args(args)
    agent_harness.validate_github_token_args(args)
    agy_sandbox.validate_microsandbox_version(args.microsandbox_version, isolate=args.isolate)
    msb_cmd = agy_sandbox.microsandbox_command(args.microsandbox_version)
    token = github.token()
    marker = plan_marker(args.marker_name)

    print(f"Checking issue {repo}#{number}...", file=sys.stderr)
    issue, comments = issue_agent.fetch_open_issue(repo, number, token)
    trusted_bots = agent_trust.repo_trusted_bots(repo, token)
    # The update-only check below reads every comment, as the token's own
    # earlier plan may be a bot's, which isn't a collaborator.
    prompt_comments = agent_trust.prompt_comments(
        repo,
        number,
        issue,
        comments,
        include_untrusted=args.include_untrusted,
        verb="plan",
        trusted_bots=trusted_bots,
    )

    if args.skip_if_current:
        default_sha, last_edited_at = fetch_plan_state(repo, number, token)
        current, _reason = check_plan_current(
            comments,
            prompt_comments,
            marker=marker,
            default_branch_sha=default_sha,
            issue_last_edited_at=last_edited_at,
            trusted_bots=trusted_bots,
        )
        if current is not None:
            commit = extract_plan_commit(str(current.get("body") or ""), marker) or ""
            print(f"Skipping: {repo}#{number} already has a current plan for {commit[:12]}.")
            return 0

    resolved_author: str | None = args.author
    if args.post_mode in {"replace", "update-only"} and not args.dry_run:
        resolved_author = github_comments.comment_author(args.author, token)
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
        agent_harness.prepare_isolated(args.harness, msb_cmd=msb_cmd)

    plan_md, commit, model = generate_plan(
        repo,
        issue_context,
        args=args,
        agy_cmd=agy_cmd,
        msb_cmd=msb_cmd,
        dangerously_skip_permissions=args.dangerously_skip_permissions,
        # A dry run prints no footer.
        ask_model=not args.dry_run,
        github_token=agent_harness.vm_github_token(args, token),
    )

    if args.dry_run:
        print(plan_md)
        return 0

    print(f"Posting comment to {repo}#{number} with marker '{marker}'...", file=sys.stderr)
    hidden = github_comments.post_marked_comment(
        repo,
        number,
        marker,
        format_plan_comment(marker, commit, plan_md, harness=args.harness, model=model),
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
    agent_harness.add_harness_argument(parser)
    parser.add_argument("issue_url", help="URL to the GitHub issue")
    parser.add_argument(
        "--model",
        default=None,
        help="Model to request (default: selected CLI default; for Claude Code, "
        "[tool.repoutils.claude] model, else opus)",
    )
    parser.add_argument(
        "--effort",
        choices=agent_harness.EFFORT_CHOICES,
        help="Reasoning effort (agy defaults to medium, Codex and Claude Code use their own defaults, Codex lacks max)",
    )
    parser.add_argument(
        "--marker-name",
        default=DEFAULT_MARKER_NAME,
        help="Marker name for the comment (default: %(default)s -> <!-- repoutils-implementation-plan -->)",
    )
    parser.add_argument(
        "--post-mode",
        choices=github_comments.COMMENT_MODES,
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
        help="Run the selected CLI in microsandbox using its own login volume "
        "with the cloned repository mounted read-only (recommended with --include-untrusted)",
    )
    agy_sandbox.add_setup_arguments(parser)
    agy_sandbox.add_memory_argument(parser)
    agent_harness.add_github_token_argument(parser)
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
        "and include comments from untrusted authors and bots (consider pairing with --isolate)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the generated plan to stdout instead of posting to GitHub",
    )
    return agent_harness.parse_agent_args(parser, argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    return github.guarded(f"{github.annotation('error')}{PROG}: ", lambda: _run(args))


run = main
