"""``review-pr``'s marked review comment, kept apart from the command for length.

The comment records the commit it reviewed and what it read, so that
``--skip-if-current`` can tell whether a later run would review the same thing."""

import re
from collections.abc import Collection, Sequence
from typing import Any, NamedTuple

from repoutils import agent_comments, agent_harness, config, pr_conversation

DEFAULT_MARKER_NAME = "pr-review"
REVIEW_COMMIT_KIND = "review-commit"
REVIEW_CONTEXT_KIND = "review-context"
_CONTEXT_RE = re.compile(
    rf"^<!-- {re.escape(config.DEFAULT_COMMENT_PREFIX)}-{REVIEW_CONTEXT_KIND}: "
    r"base=(?P<base>\S+) read=(?P<read>\S+) untrusted=(?P<untrusted>yes|no) -->$"
)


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


def format_review_comment(
    marker: str,
    commit: str,
    review_md: str,
    *,
    context: ReviewContext,
    model: agent_harness.AgentModel | None = None,
    harness: str = agent_harness.DEFAULT_HARNESS,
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
    linked_issues: Sequence[pr_conversation.LinkedIssue] = (),
    trusted_bots: Collection[str] = pr_conversation.DEFAULT_TRUSTED_BOTS,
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
                items is relevant_reviews and not pr_conversation.has_body(item)
            ):
                continue
            item_time = agent_comments.item_time(item)
            if item_time is None or item_time >= review_time:
                return None, reason
    return review, f"existing review is current for {review_commit[:12]}"
