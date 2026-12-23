"""GitHub API helpers that the commands calling GitHub's API share: a request
function that never follows a redirect with the token to another host, and
helpers for the commands that post a PR comment and edit or hide it on later
runs. Standard library only."""

import functools
import http.client
import json
import math
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from email.message import Message
from pathlib import Path
from time import sleep, time
from typing import IO, Any, Literal, get_args, override

API_URL = "https://api.github.com"
# Items per page of a list (GitHub's most for most lists).
PER_PAGE = 100

# The waits, in seconds, before each retry of a request that's safe to repeat
# when the network fails or GitHub answers 502, 503 or 504.
RETRY_DELAYS = (2.0, 5.0, 15.0)
_RETRY_STATUSES = frozenset({502, 503, 504})
# The longest wait, in seconds, that a retry after GitHub limits the rate
# makes. If GitHub asks for longer, such as until a primary rate limit resets
# within the hour, the request fails rather than hang.
RATE_LIMIT_MAX_WAIT = 60.0


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Raise every redirect as an HTTPError, for request() to follow itself.
    urllib's own handler follows GET redirects keeping every header, the
    token included, even to another host."""

    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: Message,
        newurl: str,
    ) -> None:
        return None


no_redirect_opener = urllib.request.build_opener(_NoRedirectHandler)


def _origin(url: str) -> tuple[str, str]:
    parts = urllib.parse.urlsplit(url)
    return parts.scheme, parts.netloc


def request(
    method: str,
    url: str,
    token: str,
    *,
    json_body: object = None,
    data: bytes | None = None,
    content_type: str | None = None,
    retry: bool | None = None,
    timeout: float = 60,
) -> Any:
    """Send an API request and return its decoded JSON response (None if empty).
    A 301/302/307/308 redirect is followed with the same method and body,
    keeping the token only while the scheme, host and port are unchanged (so
    not on a downgrade to http). retry and timeout are as request_bytes()
    takes them."""
    if json_body is not None:
        data = json.dumps(json_body).encode()
        content_type = "application/json"
    payload = request_bytes(method, url, token, data=data, content_type=content_type, retry=retry, timeout=timeout)
    return json.loads(payload) if payload else None


def request_bytes(
    method: str,
    url: str,
    token: str,
    *,
    data: bytes | None = None,
    content_type: str | None = None,
    retry: bool | None = None,
    timeout: float = 60,
) -> bytes:
    """Send an API request and return its raw response body, such as an
    artifact's zip, following redirects as request() does. An empty token
    sends no Authorization header. timeout is the seconds to wait for each
    response.

    If retry is true, a network error or a 502, 503 or 504 is retried after
    each of RETRY_DELAYS. So is a rate limit (see _rate_limit_wait()), after
    the wait GitHub asks for, unless that's over RATE_LIMIT_MAX_WAIT. retry
    defaults to true for GET and HEAD only, as a write whose connection drops
    may still have happened."""
    if retry is None:
        retry = method in ("GET", "HEAD")
    delays = list(RETRY_DELAYS) if retry else []
    while True:
        try:
            return _send(method, url, token, data=data, content_type=content_type, timeout=timeout)
        except OSError as e:
            if not delays:
                raise
            if isinstance(e, urllib.error.HTTPError) and _rate_limited(e):
                delay = _rate_limit_wait(e, delays[0])
                if delay > RATE_LIMIT_MAX_WAIT:
                    raise
                delays.pop(0)
            elif _transient(e):
                delay = delays.pop(0)
            else:
                raise
            close_error(e)
            print(
                f"{annotation('warning')}{method} {url} failed ({_describe(e)}), so it retries in {delay:g} seconds",
                file=sys.stderr,
            )
            sleep(delay)


def _transient(e: OSError) -> bool:
    """Whether a request that failed with e may succeed if sent again: a
    network error, or GitHub's 502, 503 or 504."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code in _RETRY_STATUSES
    return True


def _rate_limited(e: urllib.error.HTTPError) -> bool:
    """Whether e is GitHub limiting the rate: a 429, or a 403 that carries
    Retry-After or x-ratelimit-remaining: 0. A plain 403 is a missing
    permission, which no retry fixes."""
    if e.code == 429:
        return True
    return e.code == 403 and (
        e.headers.get("Retry-After") is not None or (e.headers.get("x-ratelimit-remaining") or "").strip() == "0"
    )


def _rate_limit_wait(e: urllib.error.HTTPError, default: float) -> float:
    """The seconds to wait before a rate-limited request is sent again:
    Retry-After if it's a number of seconds, else until x-ratelimit-reset
    (a Unix time), else default."""
    retry_after = _header_number(e, "Retry-After")
    if retry_after is not None:
        return retry_after
    reset = _header_number(e, "x-ratelimit-reset")
    if reset is not None:
        # GitHub's reset time is whole seconds, so wait one more to be sure
        # it has passed.
        return max(reset - time() + 1.0, 0.0)
    return default


def _header_number(e: urllib.error.HTTPError, name: str) -> float | None:
    value = e.headers.get(name)
    if value is None:
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _describe(e: OSError) -> str:
    return f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else str(e) or type(e).__name__


def _send(method: str, url: str, token: str, *, data: bytes | None, content_type: str | None, timeout: float) -> bytes:
    origin = _origin(url)
    for _ in range(5):
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/vnd.github+json")
        if content_type:
            req.add_header("Content-Type", content_type)
        if token and _origin(url) == origin:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with no_redirect_opener.open(req, timeout=timeout) as response:
                payload: bytes = response.read()
            return payload
        except http.client.HTTPException as e:
            if isinstance(e, OSError):
                raise
            # Such as IncompleteRead, a body cut short: raised as the OSError
            # it is, so that it's retried, and caught wherever a network
            # error is.
            raise ConnectionError(f"{method} {url}: {e!r}") from e
        except urllib.error.HTTPError as e:
            location = e.headers.get("Location")
            if e.code not in (301, 302, 307, 308) or not location:
                raise
            e.close()
            url = urllib.parse.urljoin(url, location)
    raise RuntimeError(f"too many redirects for {method} {url}")


def gh_output(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    """gh's output, run in cwd (default: the current directory), which picks the repository gh defaults to."""
    return subprocess.run(["gh", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout.strip()


def token(variable: str = "GITHUB_TOKEN") -> str:
    """The token in the environment variable variable, else gh's (`gh auth
    token`), which is asked for once per process, so commands run one after
    another don't each ask."""
    return os.environ.get(variable) or _gh_token()


@functools.cache
def _gh_token() -> str:
    return gh_output("auth", "token")


def repo(name: str | None, *, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    """name (owner/name), else the repository gh defaults to in cwd (default: the current directory)."""
    return name or gh_output("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner", cwd=cwd, env=env)


def _get_unless_404(url: str, token: str, **options: Any) -> tuple[bool, Any]:
    """Whether GET url found something, and the response if it did. options
    are request()'s keyword arguments."""
    try:
        return True, request("GET", url, token, **options)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        e.close()
        return False, None


def get_or_none(url: str, token: str) -> Any:
    """The response to GET url, or None if GitHub answers 404."""
    return _get_unless_404(url, token)[1]


def exists(url: str, token: str) -> bool:
    """Whether GET url succeeds, or False if GitHub answers 404, such as for a
    setting that some endpoints report as off with a 404, and as on with a 204."""
    return _get_unless_404(url, token)[0]


def paginate(
    url: str,
    token: str,
    key: str | None = None,
    *,
    per_page: int = PER_PAGE,
    missing_ok: bool = False,
    timeout: float | None = None,
) -> Iterator[Any]:
    """Each item of a paginated list at url (under key in each page's
    response, if given), fetching each page only when it's reached. url may
    already have a query. If missing_ok, a 404 ends the list, as if it had
    no more items. timeout is as request_bytes() takes it, and defaults to
    its default."""
    options: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
    sep = "&" if "?" in url else "?"
    page = 1
    while True:
        page_url = f"{url}{sep}per_page={per_page}&page={page}"
        if missing_ok:
            found, response = _get_unless_404(page_url, token, **options)
            if not found:
                return
        else:
            response = request("GET", page_url, token, **options)
        batch = response[key] if key else response
        yield from batch
        if len(batch) < per_page:
            return
        page += 1


def pr_head(repo: str, pr: int, token: str) -> str:
    """The PR's current head commit."""
    sha: str = request("GET", f"{API_URL}/repos/{repo}/pulls/{pr}", token)["head"]["sha"]
    return sha


def finished(run: dict[str, Any]) -> bool:
    """Whether a check run, job or workflow run has finished: its status is
    completed, or it has a conclusion. GitHub can leave a finished one's
    status as in_progress for hours after setting its conclusion."""
    return run.get("status") == "completed" or bool(run.get("conclusion"))


def annotation(kind: str) -> str:
    """The prefix that makes GitHub Actions show a line as an annotation, such
    as ``::warning::``, or nothing outside Actions."""
    return f"::{kind}::" if os.environ.get("GITHUB_ACTIONS") == "true" else ""


def close_error(e: Exception) -> None:
    """Close an HTTPError's response, which an error that's handled and
    dropped would otherwise leave open."""
    if isinstance(e, urllib.error.HTTPError):
        e.close()


def react(repo: str, comment_id: int, token: str) -> None:
    """React to the comment with a rocket, to say the run it asked for has
    started. By then the run has started, so a failure only warns: a failed
    run would suggest commenting again."""
    try:
        request(
            "POST",
            f"{API_URL}/repos/{repo}/issues/comments/{comment_id}/reactions",
            token,
            json_body={"content": "rocket"},
        )
    # RuntimeError is request()'s error for too many redirects.
    except (OSError, RuntimeError) as e:
        close_error(e)
        print(f"{annotation('warning')}Couldn't react to comment {comment_id}: {e}", file=sys.stderr)


def http_detail(e: urllib.error.HTTPError) -> str:
    """The body of e's response, closing it, or a note that it can't be read,
    as a cut-off response raises on reading it."""
    with e:
        try:
            return e.read().decode(errors="replace")
        except (OSError, http.client.HTTPException) as read_error:
            return f"(couldn't read the response: {read_error!r})"


def guarded(error: str, action: Callable[[], int | None], *, hints: Mapping[int, str] | None = None) -> int:
    """Run action, returning its exit code (0 for None). If it raises an
    error from gh, the API or the network, or a ValueError or RuntimeError,
    print the error after the prefix error and return 1 instead. hints maps
    an HTTP status to a note printed after such an error."""
    try:
        return action() or 0
    except subprocess.CalledProcessError as e:
        stderr = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else e.stderr
        # A command run without capturing its output (uv lock) has already shown its stderr.
        print(f"{error}{' '.join(e.cmd)} failed" + (f":\n{stderr}" if stderr else ""), file=sys.stderr)
    except urllib.error.HTTPError as e:
        hint = f"\n({hints[e.code]})" if hints and e.code in hints else ""
        print(f"{error}HTTP {e.code} from {e.filename}:\n{http_detail(e)}{hint}", file=sys.stderr)
    except (OSError, ValueError, RuntimeError) as e:
        print(f"{error}{e}", file=sys.stderr)
    return 1


def issue_comments(repo: str, number: int, token: str) -> list[dict[str, Any]]:
    """Every comment on number (an issue or PR), oldest first."""
    return list(paginate(f"{API_URL}/repos/{repo}/issues/{number}/comments", token))


def pull_request_reviews(repo: str, number: int, token: str) -> list[dict[str, Any]]:
    """Every review submitted on pull request number, oldest first."""
    return list(paginate(f"{API_URL}/repos/{repo}/pulls/{number}/reviews", token))


def pull_request_review_comments(repo: str, number: int, token: str) -> list[dict[str, Any]]:
    """Every inline review comment on pull request number, oldest first."""
    return list(paginate(f"{API_URL}/repos/{repo}/pulls/{number}/comments", token))


def marked_comments(repo: str, pr: int, author: str | None, marker: str, token: str) -> list[dict[str, Any]]:
    """The comments author (or, if None, anyone) has posted on pr (an issue or PR) whose body starts with marker,
    oldest first."""
    # A deleted account's comment has a null user.
    return [
        c
        for c in issue_comments(repo, pr, token)
        if c["body"].startswith(marker) and (author is None or (c["user"] or {}).get("login") == author)
    ]


def upsert_comment(repo: str, pr: int, author: str, marker: str, body: str, token: str, *, create: bool = True) -> bool:
    """Edit author's newest comment on pr starting with marker to have body,
    or post one if there's none and create is true. body should start with
    marker, so the next run finds it. Returns whether it edited or posted one."""
    previous = marked_comments(repo, pr, author, marker, token)
    comments_url = f"{API_URL}/repos/{repo}/issues/comments"
    if previous:
        # Edit in place, so the comment keeps its place in the conversation.
        # The newest, as a run with --hide-previous may have posted it.
        request("PATCH", f"{comments_url}/{previous[-1]['id']}", token, json_body={"body": body})
        # Keep only one, should a failed or raced run have left another.
        for comment in previous[:-1]:
            request("DELETE", f"{comments_url}/{comment['id']}", token)
    elif create:
        request("POST", f"{API_URL}/repos/{repo}/issues/{pr}/comments", token, json_body={"body": body})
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
    login: str = request("GET", f"{API_URL}/user", token)["login"]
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
    comments_url = f"{API_URL}/repos/{repo}/issues/{number}/comments"
    if mode == "keep-previous":
        request("POST", comments_url, token, json_body={"body": body})
        return 0
    if mode == "hide-previous":
        # Post first, so a failure leaves the old report showing rather than none.
        posted = request("POST", comments_url, token, json_body={"body": body})
        return hide_comments(repo, number, marker, token, keep=posted["node_id"])
    if not upsert_comment(repo, number, comment_author(author, token), marker, body, token, create=mode == "replace"):
        return None
    return 0


def graphql(query: str, variables: dict[str, Any], token: str) -> dict[str, Any]:
    """Run a GraphQL query or mutation and return its data, raising
    RuntimeError if GitHub reports errors (which it does with HTTP 200).
    A query is retried as a GET is, and a mutation isn't. Any query that
    names a mutation, even in a comment, counts as one, to be safe."""
    retry = "mutation" not in query
    result = request(
        "POST", f"{API_URL}/graphql", token, json_body={"query": query, "variables": variables}, retry=retry
    )
    if result.get("errors"):
        raise RuntimeError(f"GraphQL errors: {json.dumps(result['errors'])}")
    data: dict[str, Any] = result["data"]
    return data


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
        comments = graphql(_MY_COMMENTS, variables, token)["repository"]["issueOrPullRequest"]["comments"]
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
            graphql(_MINIMIZE, {"id": c["id"]}, token)
            hidden += 1
    return hidden
