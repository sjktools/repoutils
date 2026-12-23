"""Reading a pull request's conversation for ``review-pr``, kept apart from the command for length.

It reads the pull request, its comments, reviews and inline review comments,
and the issues it closes, keeps only those from trusted authors, and formats
them as Markdown for the review prompt."""

import sys
from collections.abc import Collection, Sequence
from typing import Any, NamedTuple

from repoutils import agent_comments, agent_trust, github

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


def has_body(item: dict[str, Any]) -> bool:
    return bool(str(item.get("body") or "").strip())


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
    non_empty_reviews = [r for r in reviews if has_body(r)]
    if non_empty_reviews:
        lines.extend(["", "## Reviews"])
        for idx, r in enumerate(non_empty_reviews, start=1):
            state, submitted = r.get("state") or "COMMENTED", r.get("submitted_at") or ""
            header = f"### Review {idx} by @{agent_trust.login(r)} ({state}, {submitted})"
            lines.extend([header, (r.get("body") or "").strip(), ""])
    non_empty_inline = [c for c in review_comments if has_body(c)]
    if non_empty_inline:
        lines.extend(["", "## Inline Review Comments"])
        for idx, c in enumerate(non_empty_inline, start=1):
            c_line = c.get("line") or c.get("original_line")
            c_created = c.get("created_at") or ""
            loc = f"line {c_line}, {c_created}" if c_line is not None else str(c_created)
            header = f"### Inline Comment {idx} by @{agent_trust.login(c)} on `{c.get('path') or 'unknown'}` ({loc})"
            lines.extend([header, (c.get("body") or "").strip(), ""])
    return "\n".join(lines)
