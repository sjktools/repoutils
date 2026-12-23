import http.client
import http.server
import subprocess
import threading
import urllib.error
from email.message import Message
from typing import Any, override
from unittest import TestCase, mock

import pytest

from repoutils import github
from repoutils.github import request as github_request

# What request() opens URLs with; wait_for_base_coverage's tests use it too.
NO_REDIRECT_OPEN = "repoutils.github.no_redirect_opener.open"


class GitHubCommentsRequestTests(TestCase):
    def _response(self, payload: bytes) -> mock.MagicMock:
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = payload
        return response

    def _redirect(self, url: str, location: str, code: int = 307) -> urllib.error.HTTPError:
        headers = Message()
        headers["Location"] = location
        return urllib.error.HTTPError(url, code, "Redirect", headers, None)

    def test_sends_json_with_token(self) -> None:
        with mock.patch(NO_REDIRECT_OPEN, return_value=self._response(b'{"a": 1}')) as urlopen:
            result = github_request("POST", "https://api.github.com/x", "tok", json_body={"b": 2})
        self.assertEqual(result, {"a": 1})
        request = urlopen.call_args.args[0]
        self.assertEqual(urlopen.call_args.kwargs, {"timeout": 60})
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.data, b'{"b": 2}')
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(request.get_header("Authorization"), "Bearer tok")

    def test_empty_response_is_none(self) -> None:
        with mock.patch(NO_REDIRECT_OPEN, return_value=self._response(b"")):
            self.assertIsNone(github_request("DELETE", "https://api.github.com/x", "tok"))

    def test_follows_redirects_dropping_token_off_host(self) -> None:
        for code in (301, 302, 307, 308):
            with self.subTest(code=code):
                self._check_follows_redirects(code)

    def _check_follows_redirects(self, code: int) -> None:
        responses = [
            self._redirect("https://uploads.github.com/a", "/b", code),
            self._redirect("https://uploads.github.com/b", "https://elsewhere.example/c", code),
            self._response(b'{"url": "u"}'),
        ]
        with mock.patch(NO_REDIRECT_OPEN, side_effect=responses) as urlopen:
            result = github_request("POST", "https://uploads.github.com/a", "tok", data=b"png")
        self.assertEqual(result, {"url": "u"})
        sent = [c.args[0] for c in urlopen.call_args_list]
        self.assertEqual(
            [r.full_url for r in sent],
            [
                "https://uploads.github.com/a",
                "https://uploads.github.com/b",
                "https://elsewhere.example/c",
            ],
        )
        self.assertEqual([r.get_method() for r in sent], ["POST"] * 3)
        self.assertEqual([r.data for r in sent], [b"png"] * 3)
        self.assertEqual(
            [r.get_header("Authorization") for r in sent],
            ["Bearer tok", "Bearer tok", None],
        )

    def test_redirect_to_http_drops_token(self) -> None:
        responses = [
            self._redirect("https://api.github.com/a", "http://api.github.com/b", 301),
            self._response(b"{}"),
        ]
        with mock.patch(NO_REDIRECT_OPEN, side_effect=responses) as urlopen:
            github_request("GET", "https://api.github.com/a", "tok")
        self.assertEqual(
            [c.args[0].get_header("Authorization") for c in urlopen.call_args_list],
            ["Bearer tok", None],
        )

    def test_too_many_redirects(self) -> None:
        redirect = self._redirect("https://api.github.com/x", "/x")
        with (
            mock.patch(NO_REDIRECT_OPEN, side_effect=[redirect] * 5),
            self.assertRaisesRegex(RuntimeError, "too many redirects"),
        ):
            github_request("GET", "https://api.github.com/x", "tok")

    def test_get_redirect_off_host_drops_token(self) -> None:
        # A real server, as urllib's own redirect handling (which would keep
        # the token) is what's being replaced; 127.0.0.1 and localhost are
        # different hosts to request().
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                seen.append((self.path, self.headers.get("Authorization")))
                if self.path == "/a":
                    self.send_response(302)
                    assert isinstance(self.server, http.server.HTTPServer)
                    self.send_header("Location", f"http://localhost:{self.server.server_port}/b")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    body = b'{"ok": true}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            @override
            def log_message(self, format: str, *args: Any) -> None:
                pass

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                result = github_request("GET", f"http://127.0.0.1:{server.server_port}/a", "tok")
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(result, {"ok": True})
        self.assertEqual(seen, [("/a", "Bearer tok"), ("/b", None)])

    def test_other_errors_raised(self) -> None:
        error = urllib.error.HTTPError("https://api.github.com/x", 404, "Not Found", Message(), None)
        with (
            error,
            mock.patch(NO_REDIRECT_OPEN, side_effect=error),
            self.assertRaises(urllib.error.HTTPError),
        ):
            github_request("GET", "https://api.github.com/x", "tok")


def _ok(payload: bytes = b'{"ok": true}') -> mock.MagicMock:
    response = mock.MagicMock()
    response.__enter__.return_value.read.return_value = payload
    return response


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://api.github.com/x", code, "Error", Message(), None)


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(github, "sleep", slept.append)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    return slept


@pytest.mark.parametrize(
    "error",
    [
        http.client.RemoteDisconnected("Remote end closed connection without response"),
        ConnectionResetError(104, "Connection reset by peer"),
        TimeoutError("The read operation timed out"),
        urllib.error.URLError("temporary failure in name resolution"),
        _http_error(502),
        _http_error(503),
        _http_error(504),
        http.client.IncompleteRead(b"{", 10),
    ],
    ids=["disconnected", "reset", "timeout", "urlerror", "502", "503", "504", "incomplete"],
)
def test_a_get_is_retried_after_a_network_error_or_bad_gateway(
    error: OSError | http.client.HTTPException, sleeps: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    with mock.patch(NO_REDIRECT_OPEN, side_effect=[error, error, _ok()]) as urlopen:
        assert github_request("GET", "https://api.github.com/x", "tok") == {"ok": True}
    assert urlopen.call_count == 3
    assert sleeps == list(github.RETRY_DELAYS[:2])
    err = capsys.readouterr().err
    assert err.count("GET https://api.github.com/x failed (") == 2
    assert "so it retries in 2 seconds" in err


def test_a_get_gives_up_after_the_last_retry(sleeps: list[float]) -> None:
    error = http.client.RemoteDisconnected("Remote end closed connection without response")
    with (
        mock.patch(NO_REDIRECT_OPEN, side_effect=error) as urlopen,
        pytest.raises(http.client.RemoteDisconnected),
    ):
        github_request("GET", "https://api.github.com/x", "tok")
    assert urlopen.call_count == len(github.RETRY_DELAYS) + 1
    assert sleeps == list(github.RETRY_DELAYS)


def test_a_get_is_not_retried_after_another_http_error(sleeps: list[float]) -> None:
    with (
        _http_error(404) as error,
        mock.patch(NO_REDIRECT_OPEN, side_effect=error) as urlopen,
        pytest.raises(urllib.error.HTTPError),
    ):
        github_request("GET", "https://api.github.com/x", "tok")
    assert urlopen.call_count == 1
    assert sleeps == []


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_a_write_is_not_retried_as_it_may_have_happened(method: str, sleeps: list[float]) -> None:
    error = http.client.RemoteDisconnected("Remote end closed connection without response")
    with (
        mock.patch(NO_REDIRECT_OPEN, side_effect=[error, _ok()]) as urlopen,
        pytest.raises(http.client.RemoteDisconnected),
    ):
        github_request(method, "https://api.github.com/x", "tok", json_body={})
    assert urlopen.call_count == 1
    assert sleeps == []


def test_a_write_is_retried_when_asked(sleeps: list[float]) -> None:
    with mock.patch(NO_REDIRECT_OPEN, side_effect=[_http_error(503), _ok()]) as urlopen:
        assert github_request("POST", "https://api.github.com/x", "tok", json_body={}, retry=True) == {"ok": True}
    assert urlopen.call_count == 2
    assert sleeps == [github.RETRY_DELAYS[0]]


@pytest.mark.parametrize(
    ("query", "retried"),
    [
        ("\nquery($id: ID!) { node(id: $id) { id } }", True),
        ("{ viewer { login } }", True),
        ("\nmutation($id: ID!) { minimizeComment(input: {subjectId: $id}) { clientMutationId } }", False),
        (
            "# Hides a comment.\nmutation($id: ID!) { minimizeComment(input: {subjectId: $id}) { clientMutationId } }",
            False,
        ),
    ],
)
def test_graphql_retries_a_query_but_not_a_mutation(query: str, retried: bool, sleeps: list[float]) -> None:
    error = http.client.RemoteDisconnected("Remote end closed connection without response")
    with mock.patch(NO_REDIRECT_OPEN, side_effect=[error, _ok(b'{"data": {"a": 1}}')]):
        if retried:
            assert github.graphql(query, {}, "tok") == {"a": 1}
        else:
            with pytest.raises(http.client.RemoteDisconnected):
                github.graphql(query, {}, "tok")
    assert sleeps == ([github.RETRY_DELAYS[0]] if retried else [])


def test_a_reaction_that_cannot_connect_only_warns(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def request(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        raise urllib.error.URLError("no route to host")

    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(github, "request", request)
    github.react("o/r", 99, "tok")
    assert capsys.readouterr().err == "Couldn't react to comment 99: <urlopen error no route to host>\n"


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        ({"status": "completed", "conclusion": "success"}, True),
        ({"status": "completed", "conclusion": None}, True),
        # GitHub can leave a finished run's status as in_progress after setting its conclusion.
        ({"status": "in_progress", "conclusion": "failure"}, True),
        ({"status": "in_progress", "conclusion": None}, False),
        ({"status": "in_progress", "conclusion": ""}, False),
        ({"status": "queued"}, False),
    ],
)
def test_finished(run: dict[str, str | None], expected: bool) -> None:
    assert github.finished(run) is expected


@pytest.mark.parametrize(
    ("func_name", "endpoint"),
    [
        ("pull_request_reviews", "https://api.github.com/repos/o/r/pulls/12/reviews"),
        ("pull_request_review_comments", "https://api.github.com/repos/o/r/pulls/12/comments"),
    ],
)
def test_pull_request_review_helpers_paginate(monkeypatch: pytest.MonkeyPatch, func_name: str, endpoint: str) -> None:
    page1 = [{"id": i} for i in range(100)]
    page2 = [{"id": 100}]
    seen: list[str] = []

    def fake_request(method: str, url: str, token: str, **kwargs: Any) -> Any:
        assert method == "GET"
        assert token == "tok"
        seen.append(url)
        if url == f"{endpoint}?per_page=100&page=1":
            return page1
        if url == f"{endpoint}?per_page=100&page=2":
            return page2
        raise AssertionError(url)

    monkeypatch.setattr(github, "request", fake_request)
    func = getattr(github, func_name)
    result = func("o/r", 12, "tok")
    assert result == page1 + page2
    assert seen == [f"{endpoint}?per_page=100&page=1", f"{endpoint}?per_page=100&page=2"]


def test_a_body_cut_short_is_raised_as_a_network_error(sleeps: list[float]) -> None:
    # So callers that recover from a network error recover from it too.
    error = http.client.IncompleteRead(b"{", 10)
    with (
        mock.patch(NO_REDIRECT_OPEN, side_effect=error),
        pytest.raises(
            ConnectionError, match=r"GET https://api.github.com/x: IncompleteRead\(1 bytes read, 10 more expected\)"
        ),
    ):
        github_request("GET", "https://api.github.com/x", "tok")
    assert sleeps == list(github.RETRY_DELAYS)


def test_token_prefers_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_TOKEN", "from-env")
    monkeypatch.setattr(github, "gh_output", lambda *args: pytest.fail("gh should not be asked"))
    assert github.token("SOME_TOKEN") == "from-env"


def test_token_asks_gh_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("OTHER_TOKEN", raising=False)
    asked: list[tuple[str, ...]] = []

    def gh_output(*args: str) -> str:
        asked.append(args)
        return "gh-token"

    monkeypatch.setattr(github, "gh_output", gh_output)
    assert github.token() == "gh-token"
    assert github.token("OTHER_TOKEN") == "gh-token"
    assert asked == [("auth", "token")]


def test_repo_asks_gh_only_without_a_name(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    def gh_output(*args: str, **kwargs: Any) -> str:
        asked.append((args, kwargs))
        return "gh/repo"

    monkeypatch.setattr(github, "gh_output", gh_output)
    assert github.repo("o/r") == "o/r"
    assert asked == []
    assert github.repo(None, env={"A": "b"}) == "gh/repo"
    assert asked == [
        (("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"), {"cwd": None, "env": {"A": "b"}})
    ]


def _pages(monkeypatch: pytest.MonkeyPatch, pages: dict[str, Any]) -> list[str]:
    """Serve pages by URL as github.request, raising a 404 for any other, and return the URLs asked for."""
    seen: list[str] = []

    def request(method: str, url: str, token: str, **kwargs: Any) -> Any:
        assert (method, token) == ("GET", "tok")
        seen.append(url)
        if url not in pages:
            raise _http_error(404)
        return pages[url]

    monkeypatch.setattr(github, "request", request)
    return seen


def test_paginate_reads_until_a_short_page(monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"{github.API_URL}/x"
    seen = _pages(monkeypatch, {f"{url}?per_page=2&page=1": [1, 2], f"{url}?per_page=2&page=2": [3]})
    assert list(github.paginate(url, "tok", per_page=2)) == [1, 2, 3]
    assert len(seen) == 2


def test_paginate_reads_a_page_only_when_its_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"{github.API_URL}/x"
    seen = _pages(monkeypatch, {f"{url}?per_page=2&page=1": [1, 2], f"{url}?per_page=2&page=2": [3]})
    items = github.paginate(url, "tok", per_page=2)
    assert next(items) == 1
    assert len(seen) == 1


def test_paginate_adds_to_a_query_and_reads_under_key(monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"{github.API_URL}/x?state=open"
    pages = {f"{url}&per_page=100&page=1": {"items": list(range(100))}, f"{url}&per_page=100&page=2": {"items": []}}
    _pages(monkeypatch, pages)
    assert list(github.paginate(url, "tok", "items")) == list(range(100))


def test_paginate_fails_on_a_404_unless_missing_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"{github.API_URL}/x"
    _pages(monkeypatch, {f"{url}?per_page=1&page=1": [1]})
    assert list(github.paginate(url, "tok", per_page=1, missing_ok=True)) == [1]
    with pytest.raises(urllib.error.HTTPError) as raised:
        list(github.paginate(url, "tok", per_page=1))
    raised.value.close()


def test_get_or_none_and_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    found = f"{github.API_URL}/found"
    empty = f"{github.API_URL}/empty"
    _pages(monkeypatch, {found: {"a": 1}, empty: None})
    assert github.get_or_none(found, "tok") == {"a": 1}
    assert github.get_or_none(f"{github.API_URL}/missing", "tok") is None
    # Such as GitHub's 204 for a setting that's on.
    assert github.exists(empty, "tok")
    assert not github.exists(f"{github.API_URL}/missing", "tok")


def test_get_or_none_raises_other_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def request(method: str, url: str, token: str, **kwargs: Any) -> Any:
        raise _http_error(403)

    monkeypatch.setattr(github, "request", request)
    with pytest.raises(urllib.error.HTTPError) as raised:
        github.get_or_none(f"{github.API_URL}/x", "tok")
    raised.value.close()
    with pytest.raises(urllib.error.HTTPError) as raised:
        github.exists(f"{github.API_URL}/x", "tok")
    raised.value.close()


@pytest.mark.parametrize(
    ("stderr", "shown"),
    [("not logged in", "gh auth token failed:\nnot logged in\n"), (b"bytes", "failed:\nbytes\n"), ("", "failed\n")],
)
def test_guarded_shows_a_failed_command(stderr: str | bytes, shown: str, capsys: pytest.CaptureFixture[str]) -> None:
    def action() -> int:
        raise subprocess.CalledProcessError(1, ["gh", "auth", "token"], stderr=stderr)

    assert github.guarded("prefix: ", action) == 1
    err = capsys.readouterr().err
    assert err.startswith("prefix: gh auth token failed")
    assert err.endswith(shown)


def test_guarded_adds_a_hint_for_an_http_status(capsys: pytest.CaptureFixture[str]) -> None:
    def action() -> int:
        raise _http_error(409)

    assert github.guarded("", action, hints={409: "a policy forbids it"}) == 1
    assert capsys.readouterr().err.endswith("\n(a policy forbids it)\n")
    assert github.guarded("", action, hints={404: "not found"}) == 1
    assert "(not found)" not in capsys.readouterr().err


def test_guarded_returns_the_actions_code() -> None:
    assert github.guarded("", lambda: None) == 0
    assert github.guarded("", lambda: 3) == 3


def _rate_limit_error(code: int, **headers: str) -> urllib.error.HTTPError:
    message = Message()
    for name, value in headers.items():
        message[name.replace("_", "-")] = value
    return urllib.error.HTTPError("https://api.github.com/x", code, "Error", message, None)


@pytest.mark.parametrize(
    ("error", "wait"),
    [
        (_rate_limit_error(429), github.RETRY_DELAYS[0]),
        (_rate_limit_error(429, Retry_After="7"), 7.0),
        (_rate_limit_error(403, Retry_After="30"), 30.0),
        (_rate_limit_error(403, Retry_After="0"), 0.0),
        (_rate_limit_error(403, x_ratelimit_remaining="0", x_ratelimit_reset="1000"), 11.0),
        (_rate_limit_error(403, x_ratelimit_remaining="0"), github.RETRY_DELAYS[0]),
        (_rate_limit_error(403, Retry_After="soon", x_ratelimit_remaining="0", x_ratelimit_reset="995"), 6.0),
        (_rate_limit_error(403, Retry_After="nan"), github.RETRY_DELAYS[0]),
        (_rate_limit_error(403, Retry_After="-5", x_ratelimit_reset="995"), 6.0),
        (_rate_limit_error(429, x_ratelimit_reset="900"), 0.0),
    ],
    ids=[
        "429",
        "429-retry-after",
        "403-retry-after",
        "403-retry-after-zero",
        "403-reset",
        "403-remaining-zero-only",
        "bad-retry-after-uses-reset",
        "nan-retry-after",
        "negative-retry-after-uses-reset",
        "reset-passed",
    ],
)
def test_a_get_is_retried_after_the_wait_a_rate_limit_asks_for(
    error: urllib.error.HTTPError, wait: float, sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github, "time", lambda: 990.0)
    with mock.patch(NO_REDIRECT_OPEN, side_effect=[error, _ok()]) as urlopen:
        assert github_request("GET", "https://api.github.com/x", "tok") == {"ok": True}
    assert urlopen.call_count == 2
    assert sleeps == [wait]


@pytest.mark.parametrize(
    "error",
    [
        _rate_limit_error(429, Retry_After="61"),
        _rate_limit_error(403, Retry_After="inf", x_ratelimit_reset="1500"),
        _rate_limit_error(403, x_ratelimit_remaining="0", x_ratelimit_reset="2000"),
    ],
    ids=["retry-after", "inf-falls-back-to-reset", "reset"],
)
def test_a_rate_limit_that_asks_for_too_long_a_wait_fails_at_once(
    error: urllib.error.HTTPError, sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github, "time", lambda: 990.0)
    with (
        error,
        mock.patch(NO_REDIRECT_OPEN, side_effect=error) as urlopen,
        pytest.raises(urllib.error.HTTPError) as raised,
    ):
        github_request("GET", "https://api.github.com/x", "tok")
    assert raised.value is error
    assert urlopen.call_count == 1
    assert sleeps == []


@pytest.mark.parametrize(
    "error",
    [_rate_limit_error(403), _rate_limit_error(403, x_ratelimit_remaining="4999", x_ratelimit_reset="1000")],
    ids=["plain", "remaining"],
)
def test_a_403_without_a_rate_limit_fails_at_once(error: urllib.error.HTTPError, sleeps: list[float]) -> None:
    with (
        error,
        mock.patch(NO_REDIRECT_OPEN, side_effect=error) as urlopen,
        pytest.raises(urllib.error.HTTPError),
    ):
        github_request("GET", "https://api.github.com/x", "tok")
    assert urlopen.call_count == 1
    assert sleeps == []


def test_a_rate_limited_get_gives_up_after_the_last_retry(sleeps: list[float]) -> None:
    error = _rate_limit_error(429, Retry_After="1")
    with (
        error,
        mock.patch(NO_REDIRECT_OPEN, side_effect=error) as urlopen,
        pytest.raises(urllib.error.HTTPError),
    ):
        github_request("GET", "https://api.github.com/x", "tok")
    assert urlopen.call_count == len(github.RETRY_DELAYS) + 1
    assert sleeps == [1.0] * len(github.RETRY_DELAYS)


def test_a_rate_limited_write_is_not_retried(sleeps: list[float]) -> None:
    error = _rate_limit_error(429, Retry_After="1")
    with (
        error,
        mock.patch(NO_REDIRECT_OPEN, side_effect=error) as urlopen,
        pytest.raises(urllib.error.HTTPError),
    ):
        github_request("POST", "https://api.github.com/x", "tok", json_body={})
    assert urlopen.call_count == 1
    assert sleeps == []
