"""Clone a GitHub pull request's repository, review the pull request with
Antigravity, Codex or Claude Code, and post the code review as a marked comment.

Requires ``gh`` (for cloning) on ``PATH``. With ``--isolate``, it runs the
selected CLI in a microsandbox microVM through ``uvx`` and ``microsandbox``,
with the cloned repository mounted read-only; with ``--on-host``, it runs an
authenticated agent CLI from ``PATH`` on this machine. One of the two is required.
Reads the pull request and posts comments with ``$GITHUB_TOKEN``, defaulting to
``gh auth token``, on the host. With ``--isolate``, the agent gets that token only
as a placeholder that microsandbox swaps for it in requests to ``api.github.com``,
so it can read other issues and repositories, unless given ``--no-github-token`` or
``--include-untrusted``. With ``--on-host``, the agent runs with this process's
environment and the host's credentials, ``$GITHUB_TOKEN`` included.

The comment starts with the hidden marker ``<!-- repoutils-<name> -->`` so later
runs can hide or update it without picking up another repository's
``comment-prefix`` setting. The review prompt includes the pull request
description, comments, reviews, inline review comments, and any linked closing
issues and their comments. The comment ends with a footer naming the agent and any known model.

Unless given ``--include-untrusted`` (which needs ``--isolate``; consider pairing
it with ``--no-setup``), it refuses a pull request opened by anyone other than the
repository's owner, members and collaborators, skips linked issues opened by anyone
else or in another repository, and leaves out comments and reviews from anyone
other than those people and the bots that ``[tool.repoutils.agy] trusted-bots``
names on the default branch (by default ``github-actions[bot]``,
``coderabbitai[bot]``, ``github-advanced-security[bot]`` and ``cubic-dev-ai[bot]``)."""

import argparse
import re
import shlex
import sys
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from repoutils import (
    agent_comments,
    agent_harness,
    agent_output,
    agent_trust,
    checkout,
    github,
    github_comments,
    issue_agent,
    pr_conversation,
    pr_review_comment,
)
from repoutils.commands import agy_sandbox
from repoutils.docstrings import summary

_FULL_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
PROG = "repoutils review-pr"
PR_REVIEW_START = "BEGIN-PR-REVIEW"
PR_REVIEW_END = "END-PR-REVIEW"


def read_time() -> str:
    """The time now, to the second below, as GitHub gives times."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def extract_pr_review(text: str) -> str:
    """Return the section between the last ``PR_REVIEW_START`` line and the first
    ``PR_REVIEW_END`` line after it, or ``text`` unchanged, with a warning, if no start marker appears."""
    return agent_output.extract_delimited_section(
        text, PR_REVIEW_START, PR_REVIEW_END, target_label="pull request review"
    )


def build_prompt(
    pr_context: str,
    *,
    base_ref: str,
    merge_base: str,
    dev_env_installed: bool = False,
    harness: str = agent_harness.DEFAULT_HARNESS,
    isolate: bool = False,
    github_token: bool = False,
) -> str:
    """Build the headless agent code review prompt, with ``harness``'s sandbox note, if it has one,
    and the note on reading references, which says whether an isolated agent has ``github_token``."""
    github_note = agent_harness.github_note(isolate=isolate, github_token=github_token, report_in="the review")
    env_note = (
        " The project's locked environment is installed and on `PATH`; if you run checks or tests, "
        "run them as `AGENTS.md` says (for a repoutils project, `just check` and `just test`) rather "
        "than with `uv run --no-project --with`. The repository is mounted read-only, so keep caches out "
        "of it, for example with `PYTEST_ADDOPTS='-p no:cacheprovider'`, and don't take a failure to "
        "write a file in it as a problem with the pull request."
        if dev_env_installed
        else ""
    )
    if note := agent_harness.sandbox_note(harness, read_only=True, isolate=isolate):
        env_note += f"{note} Don't take such a failure as a problem with the pull request."
    return (
        "You are tasked with reviewing the GitHub pull request below in the repository in the "
        "current working directory.\n"
        "\n"
        "Instructions:\n"
        "1. Follow the repository's root `AGENTS.md` (loaded automatically) and check for "
        "any relevant `AGENTS.md` files in subdirectories you inspect.\n"
        f"2. Inspect the pull request changes with `git diff {merge_base}..HEAD` and "
        f"`git log {merge_base}..HEAD` (base branch `{base_ref}`), and read surrounding files as needed for context.\n"
        f"3. Do NOT modify any files or run destructive commands; this is a read-only code review pass.{env_note}\n"
        "4. Review the changes against the pull request description and any linked issues for "
        "correctness, edge cases, security, adherence to repository conventions, test coverage, and clarity."
        f"{github_note}\n"
        "5. End with your Markdown code review, written to be posted directly as a GitHub pull request comment, "
        f"preceded by a line containing only `{PR_REVIEW_START}` and followed by a line containing "
        f"only `{PR_REVIEW_END}` (not wrapped in a code fence). Everything outside those marker lines "
        "is discarded, so put only the review between them. "
        "Refer to files by their repository-relative path in inline code formatting "
        "(for example, `src/example.py`), rather than as links or `file://` URLs.\n"
        "\n"
        f"{pr_context}\n"
    )


def _check_head(repo: str, number: int, head_sha: str, expect_head: str | None) -> None:
    """Raise RuntimeError if ``expect_head`` is given and isn't ``head_sha``."""
    if expect_head is not None and head_sha != expect_head:
        raise RuntimeError(f"{repo}#{number}'s head is {head_sha}, not the --expect-head {expect_head}.")


def _checkout_pr(
    repo: str, number: int, pr: dict[str, Any], repo_dir: Path, expect_head: str | None = None
) -> tuple[str, str]:
    """Clone ``repo`` into ``repo_dir`` (with every branch, the base included), check out the PR head
    detached, and return ``(head_sha, merge_base)``. Raise RuntimeError if
    ``expect_head`` is given and the head checked out isn't it."""
    env = checkout.git_env()
    print(f"Cloning {repo} into {repo_dir}...", file=sys.stderr)
    # --origin, as the fetch below needs that name whatever clone.defaultRemoteName says.
    issue_agent.run_cmd(
        ["gh", "repo", "clone", f"github.com/{repo}", str(repo_dir), "--", "--origin", "origin"], env=env
    )
    issue_agent.check_git_config(repo_dir)
    issue_agent.run_cmd(["git", "fetch", "origin", f"refs/pull/{number}/head"], cwd=repo_dir, env=env)
    issue_agent.run_cmd(["git", "checkout", "--detach", "FETCH_HEAD"], cwd=repo_dir, env=env)

    head_sha = issue_agent.run_cmd(["git", "rev-parse", "HEAD"], cwd=repo_dir, env=env).stdout.strip()
    _check_head(repo, number, head_sha, expect_head)
    expected = pr["head"]["sha"]
    if head_sha != expected:
        print(
            f"Warning: {repo}#{number}'s head moved from {expected[:12]} to {head_sha[:12]} since it was read; "
            f"reviewing {head_sha[:12]}.",
            file=sys.stderr,
        )
    base = pr["base"]
    try:
        merge_base = issue_agent.run_cmd(
            ["git", "merge-base", f"origin/{base['ref']}", "HEAD"], cwd=repo_dir, env=env
        ).stdout.strip()
    except RuntimeError:
        print(
            f"Warning: found no merge base of origin/{base['ref']} and {head_sha[:12]}, "
            f"so diffing against the base commit {base['sha'][:12]}.",
            file=sys.stderr,
        )
        merge_base = base["sha"]
    return head_sha, merge_base


def validate_untrusted(args: argparse.Namespace) -> None:
    """Reject --include-untrusted without --isolate, or without --no-setup or --setup."""
    if args.include_untrusted and not args.isolate:
        # The agent may run pull request code with host credentials.
        raise ValueError("--include-untrusted needs --isolate, as the agent may run the pull request's code.")
    if args.include_untrusted and args.setup is None and not args.no_setup:
        # Its default setup comes from the pull request's own [tool.repoutils.agy] setup, or builds its code.
        raise ValueError(
            "--include-untrusted needs --no-setup or --setup, as the default setup comes from the pull request."
        )


class _Conversation(NamedTuple):
    """A pull request as a review reads it: its conversation comments, and
    what goes into the prompt from trusted authors."""

    pr: dict[str, Any]
    comments: list[dict[str, Any]]
    prompt_comments: list[dict[str, Any]]
    prompt_reviews: list[dict[str, Any]]
    prompt_review_comments: list[dict[str, Any]]
    linked_issues: list[pr_conversation.LinkedIssue]
    trusted_bots: tuple[str, ...]


class _Review(NamedTuple):
    """An agent's review of a pull request's head against its base."""

    head_sha: str
    base_ref: str
    markdown: str
    model: agent_harness.AgentModel | None


def _validate(args: argparse.Namespace) -> list[str]:
    """Raise ValueError if the options don't go together, and return the agy command."""
    validate_untrusted(args)
    if args.isolate and args.agy_cmd is not None:
        raise ValueError("--isolate cannot be combined with --agy-cmd.")
    agy_cmd = shlex.split(args.agy_cmd if args.agy_cmd is not None else "agy")
    if not agy_cmd:
        raise ValueError("--agy-cmd must not be empty.")
    if args.expect_head is not None and not _FULL_SHA.fullmatch(args.expect_head):
        raise ValueError("--expect-head must be a full commit SHA in lowercase hex.")
    agy_sandbox.validate_setup_args(args)
    agy_sandbox.validate_memory_args(args)
    agent_harness.validate_github_token_args(args)
    agy_sandbox.validate_microsandbox_version(args.microsandbox_version, isolate=args.isolate)
    return agy_cmd


def _read(repo: str, number: int, token: str, args: argparse.Namespace) -> _Conversation:
    """Read pull request number in repo, and keep what goes into the prompt."""
    pr, comments, reviews, review_comments = pr_conversation.fetch_open_pr(repo, number, token)
    # Before cloning, and again once checked out, as the head may move in between.
    _check_head(repo, number, str(pr["head"]["sha"]), args.expect_head)
    trusted_bots = agent_trust.repo_trusted_bots(repo, token, default=pr_conversation.DEFAULT_TRUSTED_BOTS)
    prompt_comments = agent_trust.prompt_comments(
        repo,
        number,
        pr,
        comments,
        include_untrusted=args.include_untrusted,
        verb="review",
        trusted_bots=trusted_bots,
    )
    prompt_reviews = agent_trust.filter_trusted_comments(
        reviews, include_untrusted=args.include_untrusted, trusted_bots=trusted_bots, label="review"
    )
    prompt_review_comments = agent_trust.filter_trusted_comments(
        review_comments, include_untrusted=args.include_untrusted, trusted_bots=trusted_bots, label="review comment"
    )
    linked_issues = pr_conversation.filter_linked_issues(
        pr_conversation.fetch_closing_issues(repo, number, token, other_repos=args.include_untrusted),
        pr_repo=repo,
        include_untrusted=args.include_untrusted,
        trusted_bots=trusted_bots,
    )
    return _Conversation(
        pr, comments, prompt_comments, prompt_reviews, prompt_review_comments, linked_issues, trusted_bots
    )


def _current_review(
    repo: str, number: int, token: str, marker: str, conversation: _Conversation, include_untrusted: bool
) -> bool:
    """Whether pull request number already has a current review, saying which, or why not."""
    pr = conversation.pr
    pr_head_sha = str((pr.get("head") or {}).get("sha") or "") or None
    last_edited_at = pr_conversation.fetch_pr_last_edited_at(repo, number, token)
    current, reason = pr_review_comment.check_review_current(
        conversation.comments,
        conversation.prompt_comments,
        conversation.prompt_reviews,
        conversation.prompt_review_comments,
        marker=marker,
        head_sha=pr_head_sha,
        pr_last_edited_at=last_edited_at,
        base_ref=str(pr["base"]["ref"]),
        include_untrusted=include_untrusted,
        linked_issues=conversation.linked_issues,
        trusted_bots=conversation.trusted_bots,
    )
    if current is not None:
        commit = pr_review_comment.extract_review_commit(str(current.get("body") or ""), marker) or ""
        print(f"Skipping: {repo}#{number} already has a current review for {commit[:12]}.")
        return True
    print(f"Reviewing {repo}#{number}: {reason}.", file=sys.stderr)
    return False


def _review(
    repo: str,
    number: int,
    marker: str,
    conversation: _Conversation,
    args: argparse.Namespace,
    agy_cmd: list[str],
    msb_cmd: Sequence[str],
    token: str,
) -> _Review:
    """Check out the pull request in a temporary directory, and review it with the agent,
    which gets ``token`` for ``api.github.com`` if ``vm_github_token`` allows it."""
    pr = conversation.pr
    with tempfile.TemporaryDirectory(prefix="pr-review-") as tmp:
        repo_dir = Path(tmp) / "repo"
        head_sha, merge_base = _checkout_pr(repo, number, pr, repo_dir, args.expect_head)
        base_ref = str(pr["base"]["ref"])
        pr_context = pr_conversation.format_pr_context(
            pr,
            conversation.prompt_comments,
            conversation.prompt_reviews,
            conversation.prompt_review_comments,
            head_sha=head_sha,
            merge_base=merge_base,
            marker=marker,
            linked_issues=conversation.linked_issues,
            pr_repo=repo,
        )
        setup = agy_sandbox.setup_steps(args, repo_dir)
        # An untrusted pull request's own [tool.repoutils.agy] memory doesn't count.
        trusted_config = args.isolate and not args.include_untrusted
        memory = (
            agy_sandbox.memory(args.memory, repo_dir) if trusted_config else (args.memory or agy_sandbox.DEFAULT_MEMORY)
        )
        github_token = agent_harness.vm_github_token(args, token)
        prompt = build_prompt(
            pr_context,
            base_ref=base_ref,
            merge_base=merge_base,
            dev_env_installed=args.isolate and agy_sandbox.has_synced_env(setup),
            isolate=args.isolate,
            harness=args.harness,
            github_token=github_token is not None,
        )

        agent_harness.log_run(args)
        agent_run = issue_agent.run_agent_result(
            repo_dir,
            prompt,
            model=args.model,
            effort=args.effort,
            agy_cmd=agy_cmd,
            harness=args.harness,
            sandbox=args.sandbox,
            dangerously_skip_permissions=args.isolate or args.dangerously_skip_permissions,
            isolate=args.isolate,
            name_prefix="review-pr",
            read_only=True,
            setup=setup,
            memory=memory,
            msb_cmd=msb_cmd,
            # Nor does its [tool.repoutils.agents-md] max-bytes.
            trusted_config=not args.include_untrusted,
            # A dry run prints no footer.
            ask_model=not args.dry_run,
            github_token=github_token,
        )
        work_dirs = (Path(agy_sandbox.GUEST_REPO_DIR),) if args.isolate else (repo_dir, repo_dir.resolve())
        review_md = agent_output.rewrite_file_links(extract_pr_review(agent_run.response), work_dirs).strip()
    return _Review(head_sha, base_ref, review_md, agent_run.model)


def _run(args: argparse.Namespace) -> int:
    agent_harness.validate_harness(args)
    repo, number = issue_agent.parse_pr_url(args.pr_url)
    agy_cmd = _validate(args)
    msb_cmd = agy_sandbox.microsandbox_command(args.microsandbox_version)
    token = github.token()
    marker = pr_review_comment.review_marker(args.marker_name)

    print(f"Checking pull request {repo}#{number}...", file=sys.stderr)
    read_at = read_time()
    conversation = _read(repo, number, token, args)
    if args.skip_if_current and _current_review(repo, number, token, marker, conversation, args.include_untrusted):
        return 0

    resolved_author: str | None = args.author
    if args.post_mode in {"replace", "update-only"} and not args.dry_run:
        resolved_author = github_comments.comment_author(args.author, token)
        if args.post_mode == "update-only":
            has_earlier = any(
                agent_comments.is_marked(comment, marker)
                and (comment.get("user") or {}).get("login") == resolved_author
                for comment in conversation.comments
            )
            if not has_earlier:
                print(f"Not posting: {repo}#{number} has no earlier comment to update.")
                return 0

    if args.isolate:
        agent_harness.prepare_isolated(args.harness, msb_cmd=msb_cmd)
    review = _review(repo, number, marker, conversation, args, agy_cmd, msb_cmd, token)
    if not review.markdown:
        # Posting it would hide the earlier reviews, and --skip-if-current would then skip this head.
        raise RuntimeError(f"{agent_harness.agent_name(args.harness)}'s review of {repo}#{number} is empty.")

    if args.dry_run:
        print(review.markdown)
        return 0

    print(f"Posting review to {repo}#{number} with marker '{marker}'...", file=sys.stderr)
    context = pr_review_comment.ReviewContext(review.base_ref, read_at, args.include_untrusted)
    comment_body = pr_review_comment.format_review_comment(
        marker, review.head_sha, review.markdown, context=context, harness=args.harness, model=review.model
    )
    hidden = github_comments.post_marked_comment(
        repo, number, marker, comment_body, token, mode=args.post_mode, author=resolved_author
    )
    if hidden is None:
        print(f"Not posting: {repo}#{number} has no earlier comment to update.")
    elif args.post_mode == "hide-previous":
        print(f"Posted review to {repo}#{number}, and hid {hidden} earlier comment(s).")
    else:
        print(f"Posted review to {repo}#{number}.")
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=summary(__doc__),
        epilog="Reads the pull request and posts comments with $GITHUB_TOKEN, defaulting to `gh auth token`.",
    )
    agent_harness.add_harness_argument(parser)
    parser.add_argument("pr_url", help="URL to the GitHub pull request")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument(
        "--isolate",
        action="store_true",
        help="Run the selected CLI in microsandbox using its own login volume, with the cloned "
        "repository mounted read-only",
    )
    where.add_argument("--on-host", action="store_true", help="Run the selected CLI on this machine")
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
        default=pr_review_comment.DEFAULT_MARKER_NAME,
        help="Marker name for the comment (default: %(default)s -> <!-- repoutils-pr-review -->)",
    )
    parser.add_argument(
        "--post-mode",
        choices=github_comments.COMMENT_MODES,
        default="hide-previous",
        help="How to handle an existing marked comment (default: %(default)s)",
    )
    parser.add_argument(
        "--skip-if-current",
        action="store_true",
        help="Skip reviewing if a trusted comment already holds a current review for the pull request's head commit "
        "and base branch, with the same --include-untrusted, and nothing it read has changed since",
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
        help="Pass --dangerously-skip-permissions to agy with --on-host (automatic for isolated agy)",
    )
    parser.add_argument(
        "--include-untrusted",
        action="store_true",
        help="Review a pull request opened by someone who isn't an owner, member or collaborator, "
        "and include comments and reviews from untrusted authors and bots (needs --isolate, "
        "and --no-setup or --setup, as the default setup comes from the pull request)",
    )
    parser.add_argument(
        "--expect-head",
        metavar="SHA",
        help="Refuse to review unless the pull request's head is this full commit SHA, "
        "such as the commit whose checks the caller waited for",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the generated review to stdout instead of posting to GitHub",
    )
    return agent_harness.parse_agent_args(parser, argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    return github.guarded(f"{github.annotation('error')}{PROG}: ", lambda: _run(args))


run = main
