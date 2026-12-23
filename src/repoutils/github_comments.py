"""Helpers for the commands that post a marked comment on a GitHub issue or
pull request and edit or hide it on later runs, kept apart from ``github``
for length. Standard library only."""

from collections.abc import Iterator
from typing import Any, Literal, get_args

from repoutils import github


def marked_comments(repo: str, pr: int, author: str | None, marker: str, token: str) -> list[dict[str, Any]]:
    """The comments author (or, if None, anyone) has posted on pr (an issue or PR) whose body starts with marker,
    oldest first."""
    # A deleted account's comment has a null user.
    return [
        c
        for c in github.issue_comments(repo, pr, token)
        if c["body"].startswith(marker) and (author is None or (c["user"] or {}).get("login") == author)
    ]


def upsert_comment(repo: str, pr: int, author: str, marker: str, body: str, token: str, *, create: bool = True) -> bool:
    """Edit author's newest comment on pr starting with marker to have body,
    or post one if there's none and create is true. body should start with
    marker, so the next run finds it. Returns whether it edited or posted one."""
    previous = marked_comments(repo, pr, author, marker, token)
    comments_url = f"{github.API_URL}/repos/{repo}/issues/comments"
    if previous:
        # Edit in place, so the comment keeps its place in the conversation.
        # The newest, as a run with --hide-previous may have posted it.
        github.request("PATCH", f"{comments_url}/{previous[-1]['id']}", token, json_body={"body": body})
        # Keep only one, should a failed or raced run have left another.
        for comment in previous[:-1]:
            github.request("DELETE", f"{comments_url}/{comment['id']}", token)
    elif create:
        github.request("POST", f"{github.API_URL}/repos/{repo}/issues/{pr}/comments", token, json_body={"body": body})
    else:
        return False
    return True


# A Literal, so the type checkers catch a misspelt mode.
CommentMode = Literal["replace", "update-only", "hide-previous", "keep-previous"]


COMMENT_MODES: tuple[str, ...] = get_args(CommentMode)


def comment_author(author: str | None, token: str) -> str:
    """author, or else the login token comments as, to find earlier comments
    by. Only a user token can look itself up."""
    if author:
        return author
    login: str = github.request("GET", f"{github.API_URL}/user", token)["login"]
    return login


def post_marked_comment(
    repo: str, number: int, marker: str, body: str, token: str, *, mode: CommentMode, author: str | None = None
) -> int | None:
    """Post body, which should start with marker, to number (an issue or PR)
    as mode says:

    - ``replace`` edits author's earlier comment, or posts one if there's none.
    - ``update-only`` edits it, but posts nothing if there's none.
    - ``hide-previous`` posts a new comment and hides the earlier ones.
    - ``keep-previous`` posts a new comment and leaves the earlier ones.

    author defaults to the token's user, and only replace and update-only use
    it. Returns None if update-only found nothing to edit, else how many
    earlier comments it hid."""
    comments_url = f"{github.API_URL}/repos/{repo}/issues/{number}/comments"
    if mode == "keep-previous":
        github.request("POST", comments_url, token, json_body={"body": body})
        return 0
    if mode == "hide-previous":
        # Post first, so a failure leaves the old report showing rather than none.
        posted = github.request("POST", comments_url, token, json_body={"body": body})
        return hide_comments(repo, number, marker, token, keep=posted["node_id"])
    if not upsert_comment(repo, number, comment_author(author, token), marker, body, token, create=mode == "replace"):
        return None
    return 0


# issueOrPullRequest, so that it reads an issue's comments as well as a PR's.
_MY_COMMENTS = """
query($owner: String!, $name: String!, $pr: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    issueOrPullRequest(number: $pr) {
      ... on Issue { comments(first: 100, after: $cursor) { ...page } }
      ... on PullRequest { comments(first: 100, after: $cursor) { ...page } }
    }
  }
}
fragment page on IssueCommentConnection {
  nodes { id isMinimized viewerDidAuthor body }
  pageInfo { hasNextPage endCursor }
}"""


_MINIMIZE = """
mutation($id: ID!) {
  minimizeComment(input: {subjectId: $id, classifier: OUTDATED}) { clientMutationId }
}"""


def own_comments(repo: str, pr: int, marker: str, token: str) -> Iterator[dict[str, Any]]:
    """The comments on pr (an issue or PR) that token's user posted whose body starts with
    marker, oldest first, as GraphQL nodes with id and isMinimized. Matching
    the author means nobody else's comment is picked up by copying the
    marker."""
    owner, name = repo.split("/", 1)
    cursor = None
    while True:
        variables = {"owner": owner, "name": name, "pr": pr, "cursor": cursor}
        comments = github.graphql(_MY_COMMENTS, variables, token)["repository"]["issueOrPullRequest"]["comments"]
        for c in comments["nodes"]:
            if c["viewerDidAuthor"] and c["body"].startswith(marker):
                yield c
        if not comments["pageInfo"]["hasNextPage"]:
            return
        cursor = comments["pageInfo"]["endCursor"]


def hide_comments(repo: str, pr: int, marker: str, token: str, *, keep: str | None = None) -> int:
    """Hide as outdated each of own_comments that isn't hidden yet, up to the
    one whose node ID is keep, if given. Comments after keep are left alone,
    as another run may have posted them since, with a newer report. Returns
    how many it hid."""
    hidden = 0
    for c in own_comments(repo, pr, marker, token):
        if c["id"] == keep:
            break
        if not c["isMinimized"]:
            github.graphql(_MINIMIZE, {"id": c["id"]}, token)
            hidden += 1
    return hidden
