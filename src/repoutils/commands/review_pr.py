"""Clone a GitHub pull request's repository, review the pull request with
Antigravity, Codex or Claude Code, and post the code review as a marked comment.

Requires ``gh`` (for cloning) on ``PATH``. With ``--isolate`` (not yet for Claude Code), it runs the
selected CLI in a microsandbox microVM through ``uvx`` and ``microsandbox``,
with the cloned repository mounted read-only; with ``--on-host``, it runs an
authenticated agent CLI from ``PATH`` on this machine. One of the two is required.
Reads the pull request and posts comments with ``$GITHUB_TOKEN``, defaulting to
``gh auth token``, all on the host, so with ``--isolate`` the agent never gets a
GitHub token. With ``--on-host``, the agent runs with this process's environment and the
host's credentials, ``$GITHUB_TOKEN`` included.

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
import os
import re
import shlex
import sys
import tempfile
from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from repoutils import agent_comments, agent_output, agent_trust, checkout, config, github, issue_agent
from repoutils.commands import agy_sandbox
from repoutils.docstrings import summary

_FULL_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
PROG = "repoutils review-pr"
DEFAULT_MARKER_NAME = "pr-review"
REVIEW_COMMIT_KIND = "review-commit"
REVIEW_CONTEXT_KIND = "review-context"
_CONTEXT_RE = re.compile(
    rf"^<!-- {re.escape(config.DEFAULT_COMMENT_PREFIX)}-{REVIEW_CONTEXT_KIND}: "
    r"base=(?P<base>\S+) read=(?P<read>\S+) untrusted=(?P<untrusted>yes|no) -->$"
)
PR_REVIEW_START = "BEGIN-PR-REVIEW"
PR_REVIEW_END = "END-PR-REVIEW"
DEFAULT_TRUSTED_BOTS = (
    *agent_trust.DEFAULT_TRUSTED_BOTS,
    "coderabbitai[bot]",
    "github-advanced-security[bot]",
    "cubic-dev-ai[bot]",
)

_PR_STATE = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) { lastEditedAt }
  }
}
"""

_CLOSING_ISSUES = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      closingIssuesReferences(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          number
          lastEditedAt
          repository { nameWithOwner }
        }
      }
    }
  }
}
"""


class LinkedIssue(NamedTuple):
    """A closing issue linked to a pull request, with its repository, comments,
    and when its description was last edited (None if never)."""

    repo: str
    issue: dict[str, Any]
    comments: list[dict[str, Any]]
    last_edited_at: str | None = None


def review_marker(marker_name: str = DEFAULT_MARKER_NAME) -> str:
    """Return the hidden HTML comment marker for a review comment."""
    return agent_comments.marker(marker_name)


class ReviewContext(NamedTuple):
    """What a review read, beyond its commit, which ``--skip-if-current`` compares: the base branch,
    the time it read the pull request (before any of its comments), and whether it included untrusted authors."""

    base_ref: str
    read_at: str
    include_untrusted: bool

    def line(self) -> str:
        untrusted = "yes" if self.include_untrusted else "no"
        return (
            f"<!-- {config.DEFAULT_COMMENT_PREFIX}-{REVIEW_CONTEXT_KIND}: "
            f"base={self.base_ref} read={self.read_at} untrusted={untrusted} -->"
        )


def read_time() -> str:
    """The time now, to the second below, as GitHub gives times."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_review_comment(
    marker: str,
    commit: str,
    review_md: str,
    *,
    context: ReviewContext,
    model: issue_agent.AgentModel | None = None,
    harness: str = issue_agent.DEFAULT_HARNESS,
) -> str:
    """Format a review comment body with its marker, recorded commit SHA and ``context``,
    and a footer naming ``model``."""
    footer = agent_comments.footer("review-pr", model, harness)
    body = f"{context.line()}\n{review_md}"
    return agent_comments.format_comment(marker, REVIEW_COMMIT_KIND, commit, body, footer_text=footer)


def extract_review_context(body: str) -> ReviewContext | None:
    """Return the context that a marked review comment records on its third line, or None."""
    lines = body.splitlines()
    match = _CONTEXT_RE.match(lines[2]) if len(lines) > 2 else None
    if match is None:
        return None
    return ReviewContext(match["base"], match["read"], match["untrusted"] == "yes")


def extract_review_commit(body: str, marker: str) -> str | None:
    """Return the recorded commit SHA from a marked review comment, or None."""
    return agent_comments.recorded_commit(body, marker, REVIEW_COMMIT_KIND)


def extract_pr_review(text: str) -> str:
    """Return the section between the last ``PR_REVIEW_START`` line and the first
    ``PR_REVIEW_END`` line after it, or ``text`` unchanged, with a warning, if no start marker appears."""
    return agent_output.extract_delimited_section(
        text, PR_REVIEW_START, PR_REVIEW_END, target_label="pull request review"
    )


def fetch_open_pr(
    repo: str, number: int, token: str
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch a pull request, its conversation comments, submitted reviews, and inline review comments,
    ensuring the pull request is open."""
    pr: dict[str, Any] = github.request("GET", f"{github.API_URL}/repos/{repo}/pulls/{number}", token)
    state = str(pr.get("state", "")).upper()
    if state != "OPEN":
        raise RuntimeError(f"Pull request {repo}#{number} is not open (current state: {state or 'UNKNOWN'}).")
    comments = github.issue_comments(repo, number, token)
    # A pending review is the token's own unsubmitted draft, which nobody else can see yet.
    reviews = [r for r in github.pull_request_reviews(repo, number, token) if r.get("state") != "PENDING"]
    review_comments = github.pull_request_review_comments(repo, number, token)
    return pr, comments, reviews, review_comments


def fetch_pr_last_edited_at(repo: str, number: int, token: str) -> str | None:
    """Return the pull request description's ``lastEditedAt`` timestamp from GitHub's GraphQL API."""
    owner, name = repo.split("/", 1)
    data = github.graphql(_PR_STATE, {"owner": owner, "name": name, "number": number}, token)
    repository = data.get("repository") or {}
    pr = repository.get("pullRequest") or {}
    last_edited_at = pr.get("lastEditedAt")
    return last_edited_at if isinstance(last_edited_at, str) and last_edited_at else None


def fetch_closing_issues(repo: str, number: int, token: str, *, other_repos: bool = True) -> list[LinkedIssue]:
    """Fetch issues linked to be closed by the pull request, along with their comments.
    Without ``other_repos``, it skips an issue in another repository, with a warning, before reading it,
    as the token may not reach that repository, and ``filter_linked_issues`` would leave it out."""
    owner, name = repo.split("/", 1)
    refs: dict[tuple[str, int], str | None] = {}
    cursor: str | None = None
    while True:
        variables: dict[str, Any] = {"owner": owner, "name": name, "number": number, "cursor": cursor}
        data = github.graphql(_CLOSING_ISSUES, variables, token)
        pr = (data.get("repository") or {}).get("pullRequest") or {}
        closing = pr.get("closingIssuesReferences") or {}
        for node in closing.get("nodes") or ():
            if not isinstance(node, dict):
                continue
            issue_num = node.get("number")
            issue_repo = (node.get("repository") or {}).get("nameWithOwner")
            if not isinstance(issue_num, int) or isinstance(issue_num, bool) or not isinstance(issue_repo, str):
                continue
            if not other_repos and issue_repo.lower() != repo.lower():
                print(
                    f"Warning: skipping linked issue {issue_repo}#{issue_num} because it is in another repository.",
                    file=sys.stderr,
                )
                continue
            edited = node.get("lastEditedAt")
            refs.setdefault((issue_repo, issue_num), edited if isinstance(edited, str) and edited else None)
        page_info = closing.get("pageInfo") or {}
        if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
            break
        cursor = page_info["endCursor"]
    linked: list[LinkedIssue] = []
    for (issue_repo, issue_num), edited in refs.items():
        issue: dict[str, Any] = github.request("GET", f"{github.API_URL}/repos/{issue_repo}/issues/{issue_num}", token)
        issue_comments = github.issue_comments(issue_repo, issue_num, token)
        linked.append(LinkedIssue(issue_repo, issue, issue_comments, edited))
    return linked


def _issue_ref(issue_repo: str, issue_number: object, *, pr_repo: str) -> str:
    same_repo = not pr_repo or issue_repo.lower() == pr_repo.lower()
    return f"#{issue_number}" if same_repo else f"{issue_repo}#{issue_number}"


def filter_linked_issues(
    linked_issues: Sequence[LinkedIssue],
    *,
    pr_repo: str,
    include_untrusted: bool,
    trusted_bots: Collection[str] = DEFAULT_TRUSTED_BOTS,
) -> list[LinkedIssue]:
    """Keep linked issues in ``pr_repo`` from trusted authors (and their comments from trusted authors
    and ``trusted_bots``), or all of them when ``include_untrusted`` is true, printing a warning for
    each skipped item. An issue in another repository is skipped, as its author association says
    nothing about ``pr_repo``."""
    if include_untrusted:
        return list(linked_issues)
    kept: list[LinkedIssue] = []
    for linked in linked_issues:
        ref = _issue_ref(linked.repo, linked.issue.get("number"), pr_repo=pr_repo)
        if linked.repo.lower() != pr_repo.lower():
            print(f"Warning: skipping linked issue {ref} because it is in another repository.", file=sys.stderr)
            continue
        if not agent_trust.is_trusted(linked.issue):
            print(
                f"Warning: skipping linked issue {ref} by @{agent_trust.login(linked.issue)} "
                "because the author is untrusted.",
                file=sys.stderr,
            )
            continue
        trusted_comments = agent_trust.filter_trusted_comments(
            linked.comments,
            include_untrusted=False,
            trusted_bots=trusted_bots,
            label=f"linked issue {ref} comment",
        )
        kept.append(linked._replace(comments=trusted_comments))
    return kept


def _has_body(item: dict[str, Any]) -> bool:
    return bool(str(item.get("body") or "").strip())


def check_review_current(
    comments: Sequence[dict[str, Any]],
    relevant_comments: Sequence[dict[str, Any]],
    relevant_reviews: Sequence[dict[str, Any]],
    relevant_review_comments: Sequence[dict[str, Any]],
    *,
    marker: str,
    head_sha: str | None,
    pr_last_edited_at: str | None,
    base_ref: str,
    include_untrusted: bool,
    linked_issues: Sequence[LinkedIssue] = (),
    trusted_bots: Collection[str] = DEFAULT_TRUSTED_BOTS,
) -> tuple[dict[str, Any] | None, str]:
    """Return ``(review_comment, reason)`` if a current trusted review exists, else ``(None, reason)``.

    It is current if it reviewed ``head_sha`` against ``base_ref``, with the same ``include_untrusted``,
    and nothing that goes into the prompt has changed since it read the pull request:
    the description, the relevant comments and reviews with a body, and the linked issues and their comments."""
    review = agent_comments.latest(comments, marker, trusted_bots=trusted_bots)
    if review is None:
        return None, "no existing review"
    review_commit = extract_review_commit(str(review.get("body") or ""), marker)
    if review_commit is None:
        return None, "existing review has no recorded commit"
    if not head_sha:
        return None, "pull request has no head commit"
    if review_commit != head_sha:
        return None, f"pull request head moved from {review_commit[:12]} to {head_sha[:12]}"
    context = extract_review_context(str(review.get("body") or ""))
    if context is None:
        return None, "existing review has no recorded context"
    if context.base_ref != base_ref:
        return None, f"base branch changed from {context.base_ref} to {base_ref}"
    if context.include_untrusted != include_untrusted:
        made = "with" if context.include_untrusted else "without"
        return None, f"existing review was made {made} --include-untrusted"
    # The time it read the pull request, as a comment posted while agy ran isn't in its prompt.
    # The read time is to the second, so anything in that second counts as newer.
    review_time = agent_comments.parse_timestamp(context.read_at)
    if review_time is None:
        return None, "existing review has no valid read time"
    edits = [(pr_last_edited_at, "pull request description was edited after the review")]
    edits += [
        (linked.last_edited_at, "linked issue description was edited after the review") for linked in linked_issues
    ]
    for edited_at, reason in edits:
        if edited_at is not None:
            edited_time = agent_comments.parse_timestamp(edited_at)
            if edited_time is None or edited_time >= review_time:
                return None, reason
    linked_comments = [comment for linked in linked_issues for comment in linked.comments]
    for items, reason in (
        (relevant_comments, "newer comment posted after the review"),
        (relevant_reviews, "newer review submitted after the review"),
        (relevant_review_comments, "newer review comment posted after the review"),
        (linked_comments, "newer comment on a linked issue posted after the review"),
    ):
        for item in items:
            # Only what goes into the prompt counts: not a review comment (format_pr_context drops only
            # marked conversation comments), nor a review without a body.
            if (items is relevant_comments and agent_comments.is_marked(item, marker)) or (
                items is relevant_reviews and not _has_body(item)
            ):
                continue
            item_time = agent_comments.item_time(item)
            if item_time is None or item_time >= review_time:
                return None, reason
    return review, f"existing review is current for {review_commit[:12]}"


def format_pr_context(
    pr: dict[str, Any],
    comments: Sequence[dict[str, Any]],
    reviews: Sequence[dict[str, Any]],
    review_comments: Sequence[dict[str, Any]],
    *,
    head_sha: str,
    merge_base: str,
    marker: str | None = None,
    linked_issues: Sequence[LinkedIssue] = (),
    pr_repo: str = "",
) -> str:
    """Format the pull request metadata, description, linked issues, comments and reviews into Markdown."""
    base, head = pr.get("base") or {}, pr.get("head") or {}
    lines = [
        f"# Pull Request #{pr['number']}: {pr['title']}",
        f"URL: {pr.get('html_url', '')}",
        f"Author: @{agent_trust.login(pr)}",
        f"Draft: {'yes' if pr.get('draft') else 'no'}",
        f"Base: {base.get('ref') or 'unknown'} ({base.get('sha') or ''})",
        f"Head: {head.get('label') or head.get('ref') or 'unknown'} ({head_sha})",
        f"Merge base: {merge_base}",
        "",
        "## Description",
        (pr.get("body") or "").strip() or "_No description provided._",
    ]
    if linked_issues:
        lines.extend(["", "## Linked Issues"])
        for linked in linked_issues:
            ref = _issue_ref(linked.repo, linked.issue.get("number"), pr_repo=pr_repo)
            lines.extend(
                [
                    "",
                    f"### Issue {ref}: {linked.issue.get('title') or ''}",
                    f"URL: {linked.issue.get('html_url', '')}",
                    f"Author: @{agent_trust.login(linked.issue)}",
                    f"State: {linked.issue.get('state') or 'unknown'}",
                    "",
                    "#### Description",
                    (linked.issue.get("body") or "").strip() or "_No description provided._",
                ]
            )
            if linked.comments:
                lines.extend(["", "#### Comments"])
                for idx, c in enumerate(linked.comments, start=1):
                    lines.extend(
                        [
                            f"##### Comment {idx} by @{agent_trust.login(c)} ({c.get('created_at') or ''})",
                            (c.get("body") or "").strip(),
                            "",
                        ]
                    )
    kept_comments = [c for c in comments if marker is None or not agent_comments.is_marked(c, marker)]
    if kept_comments:
        lines.extend(["", "## Comments"])
        for idx, c in enumerate(kept_comments, start=1):
            lines.extend(
                [
                    f"### Comment {idx} by @{agent_trust.login(c)} ({c.get('created_at') or ''})",
                    (c.get("body") or "").strip(),
                    "",
                ]
            )
    non_empty_reviews = [r for r in reviews if _has_body(r)]
    if non_empty_reviews:
        lines.extend(["", "## Reviews"])
        for idx, r in enumerate(non_empty_reviews, start=1):
            state, submitted = r.get("state") or "COMMENTED", r.get("submitted_at") or ""
            header = f"### Review {idx} by @{agent_trust.login(r)} ({state}, {submitted})"
            lines.extend([header, (r.get("body") or "").strip(), ""])
    non_empty_inline = [c for c in review_comments if _has_body(c)]
    if non_empty_inline:
        lines.extend(["", "## Inline Review Comments"])
        for idx, c in enumerate(non_empty_inline, start=1):
            c_line = c.get("line") or c.get("original_line")
            c_created = c.get("created_at") or ""
            loc = f"line {c_line}, {c_created}" if c_line is not None else str(c_created)
            header = f"### Inline Comment {idx} by @{agent_trust.login(c)} on `{c.get('path') or 'unknown'}` ({loc})"
            lines.extend([header, (c.get("body") or "").strip(), ""])
    return "\n".join(lines)


def build_prompt(
    pr_context: str,
    *,
    base_ref: str,
    merge_base: str,
    dev_env_installed: bool = False,
    harness: str = issue_agent.DEFAULT_HARNESS,
    isolate: bool = False,
) -> str:
    """Build the headless agent code review prompt, with ``harness``'s sandbox note, if it has one."""
    env_note = (
        " The project's locked environment is installed and on `PATH`; if you run checks or tests, "
        "run them as `AGENTS.md` says (for a repoutils project, `just check` and `just test`) rather "
        "than with `uv run --no-project --with`. The repository is mounted read-only, so keep caches out "
        "of it, for example with `PYTEST_ADDOPTS='-p no:cacheprovider'`, and don't take a failure to "
        "write a file in it as a problem with the pull request."
        if dev_env_installed
        else ""
    )
    if note := issue_agent.sandbox_note(harness, read_only=True, isolate=isolate):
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
        "correctness, edge cases, security, adherence to repository conventions, test coverage, and clarity.\n"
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


def _run(args: argparse.Namespace) -> int:
    issue_agent.validate_harness(args)
    repo, number = issue_agent.parse_pr_url(args.pr_url)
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
    agy_sandbox.validate_microsandbox_version(args.microsandbox_version, isolate=args.isolate)
    msb_cmd = agy_sandbox.microsandbox_command(args.microsandbox_version)
    token = os.environ.get("GITHUB_TOKEN") or github.gh_output("auth", "token")
    marker = review_marker(args.marker_name)

    print(f"Checking pull request {repo}#{number}...", file=sys.stderr)
    read_at = read_time()
    pr, comments, reviews, review_comments = fetch_open_pr(repo, number, token)
    # Before cloning, and again once checked out, as the head may move in between.
    _check_head(repo, number, str(pr["head"]["sha"]), args.expect_head)
    trusted_bots = agent_trust.repo_trusted_bots(repo, token, default=DEFAULT_TRUSTED_BOTS)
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
    linked_issues = filter_linked_issues(
        fetch_closing_issues(repo, number, token, other_repos=args.include_untrusted),
        pr_repo=repo,
        include_untrusted=args.include_untrusted,
        trusted_bots=trusted_bots,
    )

    if args.skip_if_current:
        pr_head_sha = str((pr.get("head") or {}).get("sha") or "") or None
        last_edited_at = fetch_pr_last_edited_at(repo, number, token)
        current, reason = check_review_current(
            comments,
            prompt_comments,
            prompt_reviews,
            prompt_review_comments,
            marker=marker,
            head_sha=pr_head_sha,
            pr_last_edited_at=last_edited_at,
            base_ref=str(pr["base"]["ref"]),
            include_untrusted=args.include_untrusted,
            linked_issues=linked_issues,
            trusted_bots=trusted_bots,
        )
        if current is not None:
            commit = extract_review_commit(str(current.get("body") or ""), marker) or ""
            print(f"Skipping: {repo}#{number} already has a current review for {commit[:12]}.")
            return 0
        print(f"Reviewing {repo}#{number}: {reason}.", file=sys.stderr)

    resolved_author: str | None = args.author
    if args.post_mode in {"replace", "update-only"} and not args.dry_run:
        resolved_author = github.comment_author(args.author, token)
        if args.post_mode == "update-only":
            has_earlier = any(
                agent_comments.is_marked(comment, marker)
                and (comment.get("user") or {}).get("login") == resolved_author
                for comment in comments
            )
            if not has_earlier:
                print(f"Not posting: {repo}#{number} has no earlier comment to update.")
                return 0

    if args.isolate:
        issue_agent.prepare_isolated(args.harness, msb_cmd=msb_cmd)

    with tempfile.TemporaryDirectory(prefix="pr-review-") as tmp:
        repo_dir = Path(tmp) / "repo"
        head_sha, merge_base = _checkout_pr(repo, number, pr, repo_dir, args.expect_head)
        base_ref = str(pr["base"]["ref"])
        pr_context = format_pr_context(
            pr,
            prompt_comments,
            prompt_reviews,
            prompt_review_comments,
            head_sha=head_sha,
            merge_base=merge_base,
            marker=marker,
            linked_issues=linked_issues,
            pr_repo=repo,
        )
        setup = agy_sandbox.setup_steps(args, repo_dir)
        # An untrusted pull request's own [tool.repoutils.agy] memory doesn't count.
        trusted_config = args.isolate and not args.include_untrusted
        memory = (
            agy_sandbox.memory(args.memory, repo_dir) if trusted_config else (args.memory or agy_sandbox.DEFAULT_MEMORY)
        )
        prompt = build_prompt(
            pr_context,
            base_ref=base_ref,
            merge_base=merge_base,
            dev_env_installed=args.isolate and agy_sandbox.has_synced_env(setup),
            isolate=args.isolate,
            harness=args.harness,
        )

        issue_agent.log_run(args)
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
        )
        work_dirs = (Path(agy_sandbox.GUEST_REPO_DIR),) if args.isolate else (repo_dir, repo_dir.resolve())
        review_md = agent_output.rewrite_file_links(extract_pr_review(agent_run.response), work_dirs).strip()
    if not review_md:
        # Posting it would hide the earlier reviews, and --skip-if-current would then skip this head.
        raise RuntimeError(f"{issue_agent.agent_name(args.harness)}'s review of {repo}#{number} is empty.")

    if args.dry_run:
        print(review_md)
        return 0

    print(f"Posting review to {repo}#{number} with marker '{marker}'...", file=sys.stderr)
    context = ReviewContext(base_ref, read_at, args.include_untrusted)
    comment_body = format_review_comment(
        marker, head_sha, review_md, context=context, harness=args.harness, model=agent_run.model
    )
    hidden = github.post_marked_comment(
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
    issue_agent.add_harness_argument(parser)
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
        choices=issue_agent.EFFORT_CHOICES,
        help="Reasoning effort (agy defaults to medium, Codex and Claude Code use their own defaults, Codex lacks max)",
    )
    parser.add_argument(
        "--marker-name",
        default=DEFAULT_MARKER_NAME,
        help="Marker name for the comment (default: %(default)s -> <!-- repoutils-pr-review -->)",
    )
    parser.add_argument(
        "--post-mode",
        choices=github.COMMENT_MODES,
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
    return issue_agent.parse_agent_args(parser, argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    return github.guarded(f"{github.annotation('error')}{PROG}: ", lambda: _run(args))


run = main
