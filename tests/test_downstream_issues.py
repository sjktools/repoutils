import http.client
import io
import urllib.error
import urllib.parse
from email.message import Message
from typing import Any, override

import pytest

from repoutils import downstream_issues, github
from repoutils.commands import downstream

UPSTREAM = "o/up"
LABEL = "upgrade:up"


def http_error(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "error", Message(), io.BytesIO(b'{"message": "error"}'))


class FakeGitHub:
    """Stands in for GitHub's variables, labels and issues APIs."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        variable: str | None = "d/one d/two",
        labels: dict[str, set[str]] | None = None,
        issues: dict[str, list[dict[str, Any]]] | None = None,
        failing: frozenset[str] = frozenset(),
        unlabelled: frozenset[str] = frozenset(),
        unlabellable: frozenset[str] = frozenset(),
        refusing: frozenset[str] = frozenset(),
        release: str | None = None,
        unreadable_upstream: bool = False,
    ) -> None:
        self.variable = variable
        # The tag of the upstream's latest release, if it has one.
        self.release = release
        # Whether GitHub answers 404 for the upstream, as for a private one the token can't read.
        self.unreadable_upstream = unreadable_upstream
        self.labels = labels if labels is not None else {"d/one": {LABEL}, "d/two": {LABEL}}
        self.issues = issues if issues is not None else {}
        # Repositories whose every request fails.
        self.failing = failing
        # Repositories where GitHub drops a new issue's labels.
        self.unlabelled = unlabelled
        # Repositories where GitHub also drops the labels added to an issue.
        self.unlabellable = unlabellable
        # Repositories where GitHub refuses to add labels to an issue.
        self.refusing = refusing
        # The requests that change something, in order.
        self.changes: list[tuple[str, str, Any]] = []
        monkeypatch.setattr(github, "request", self.request)
        monkeypatch.setenv("GITHUB_TOKEN", "tok")
        monkeypatch.setenv("GITHUB_REPOSITORY", UPSTREAM)

    def request(self, method: str, url: str, token: str, *, json_body: object = None) -> Any:
        assert token == "tok"
        path = url.removeprefix(f"{github.API_URL}/repos/").split("?")[0]
        if path == f"{UPSTREAM}/actions/variables/DOWNSTREAM_REPOS":
            if self.variable is None:
                raise http_error(url, 404)
            return {"name": "DOWNSTREAM_REPOS", "value": self.variable}
        if path == f"{UPSTREAM}/releases/latest":
            assert method == "GET"
            if self.release is None:
                raise http_error(url, 404)
            return {"tag_name": self.release}
        if path == UPSTREAM:
            assert method == "GET"
            if self.unreadable_upstream:
                raise http_error(url, 404)
            return {"full_name": UPSTREAM}
        owner, name, rest = path.split("/", 2)
        repo = f"{owner}/{name}"
        if repo in self.failing:
            raise http_error(url, 403)
        if method == "GET" and rest.startswith("labels/"):
            label = urllib.parse.unquote(rest.removeprefix("labels/"))
            if label.lower() not in {existing.lower() for existing in self.labels.get(repo, set())}:
                raise http_error(url, 404)
            return {"name": label}
        if method == "GET" and rest == "issues":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            assert query["state"] == ["open"]
            assert query["labels"] == [LABEL]
            return [issue for issue in self.issues.get(repo, []) if LABEL in issue["labels"]]
        self.changes.append((method, path, json_body))
        if (method, rest) == ("POST", "issues"):
            assert isinstance(json_body, dict)
            labels: list[str] = [] if repo in self.unlabelled else json_body["labels"]  # pyright: ignore[reportUnknownVariableType]
            return {"number": 9, "labels": [{"name": name} for name in labels]}
        if (method, rest) == ("POST", "issues/9/labels"):
            if repo in self.refusing:
                raise http_error(url, 403)
            assert isinstance(json_body, dict)
            added: list[str] = [] if repo in self.unlabellable else json_body["labels"]  # pyright: ignore[reportUnknownVariableType]
            return [{"name": name} for name in added]
        return {}


def test_found_and_created(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(
        monkeypatch,
        labels={"d/one": {"Upgrade:Up"}},
        issues={
            "d/one": [
                {"number": 4, "labels": [LABEL]},
                {"number": 2, "labels": [LABEL]},
                # GitHub lists a pull request as an issue too.
                {"number": 3, "labels": [LABEL], "pull_request": {}},
            ]
        },
    )
    assert downstream.run(["upgrade-issues"]) == 0
    assert fake.changes == [
        (
            "POST",
            "d/two/labels",
            {"name": LABEL, "color": "ededed", "description": "Changes the next upgrade of up needs"},
        ),
        ("POST", "d/two/issues", {"title": "Tracking issue for next upgrade of up", "labels": [LABEL]}),
    ]
    assert capsys.readouterr().out == (
        "https://github.com/d/one/issues/2 (found)\n"
        "https://github.com/d/one/issues/4 (found)\n"
        "Created the label upgrade:up in d/two\n"
        "https://github.com/d/two/issues/9 (created)\n"
    )


def test_repositories_option(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch, variable=None, issues={"d/two": [{"number": 1, "labels": [LABEL]}]})
    assert downstream.run(["upgrade-issues", "--repositories", "d/two", "--upstream", UPSTREAM]) == 0
    assert fake.changes == []
    assert capsys.readouterr().out == "https://github.com/d/two/issues/1 (found)\n"


def test_no_variable(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    FakeGitHub(monkeypatch, variable=None)
    assert downstream.run(["upgrade-issues"]) == 1
    assert "o/up has no DOWNSTREAM_REPOS Actions variable" in capsys.readouterr().err


def test_bad_variable(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch, variable="d/one d/one")
    assert downstream.run(["upgrade-issues"]) == 1
    assert fake.changes == []
    assert "names d/one more than once" in capsys.readouterr().err


def test_variable_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def forbidden(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        raise http_error(url, 403)

    FakeGitHub(monkeypatch)
    monkeypatch.setattr(github, "request", forbidden)
    assert downstream.run(["upgrade-issues"]) == 1
    assert "HTTP 403" in capsys.readouterr().err


def test_failed_repository_goes_on(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch, failing=frozenset({"d/one"}))
    assert downstream.run(["upgrade-issues"]) == 1
    assert fake.changes == [
        ("POST", "d/two/issues", {"title": "Tracking issue for next upgrade of up", "labels": [LABEL]})
    ]
    captured = capsys.readouterr()
    assert captured.out == "https://github.com/d/two/issues/9 (created)\n"
    assert "d/one failed: HTTP 403 from" in captured.err


def test_network_error_goes_on(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch)
    request = fake.request

    def unreachable(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if "/d/one/" in url:
            raise urllib.error.URLError("unreachable")
        if "/d/two/" in url:
            raise ValueError("not JSON")
        return request(method, url, token, json_body=json_body)

    fake.labels["d/three"] = {LABEL}
    fake.variable = "d/one d/two d/three"
    monkeypatch.setattr(github, "request", unreachable)
    assert downstream.run(["upgrade-issues"]) == 1
    captured = capsys.readouterr()
    assert "d/one failed: <urlopen error unreachable>" in captured.err
    assert "d/two failed: not JSON" in captured.err
    assert captured.out == "https://github.com/d/three/issues/9 (created)\n"


def test_label_dropped_then_added(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch, unlabelled=frozenset({"d/one"}))
    assert downstream.run(["upgrade-issues"]) == 0
    assert fake.changes == [
        ("POST", "d/one/issues", {"title": "Tracking issue for next upgrade of up", "labels": [LABEL]}),
        ("POST", "d/one/issues/9/labels", {"labels": [LABEL]}),
        ("POST", "d/two/issues", {"title": "Tracking issue for next upgrade of up", "labels": [LABEL]}),
    ]
    assert capsys.readouterr().out == (
        "https://github.com/d/one/issues/9 (created)\nhttps://github.com/d/two/issues/9 (created)\n"
    )


def test_label_dropped_twice(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    FakeGitHub(monkeypatch, unlabelled=frozenset({"d/one"}), unlabellable=frozenset({"d/one"}))
    assert downstream.run(["upgrade-issues"]) == 1
    captured = capsys.readouterr()
    assert (
        "d/one failed: GitHub created https://github.com/d/one/issues/9 without the label upgrade:up, and didn't add it"
    ) in captured.err
    assert captured.out == "https://github.com/d/two/issues/9 (created)\n"


def test_label_refused(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    FakeGitHub(monkeypatch, unlabelled=frozenset({"d/one"}), refusing=frozenset({"d/one"}))
    assert downstream.run(["upgrade-issues"]) == 1
    captured = capsys.readouterr()
    assert (
        "d/one failed: GitHub created https://github.com/d/one/issues/9 without the label upgrade:up, "
        'and refused to add it (HTTP 403: {"message": "error"}), so `downstream bump`'
    ) in captured.err
    assert captured.out == "https://github.com/d/two/issues/9 (created)\n"


def test_unreadable_error_goes_on(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch)
    request = fake.request

    class CutOff(io.BytesIO):
        @override
        def read(self, size: int | None = -1) -> bytes:
            raise http.client.IncompleteRead(b"{", 9)

    def cut_off(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if "/d/one/" in url:
            raise urllib.error.HTTPError(url, 500, "error", Message(), CutOff())
        return request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", cut_off)
    assert downstream.run(["upgrade-issues"]) == 1
    captured = capsys.readouterr()
    assert "d/one failed: HTTP 500 from" in captured.err
    assert "(couldn't read the response: IncompleteRead(" in captured.err
    assert captured.out == "https://github.com/d/two/issues/9 (created)\n"


def test_list(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(
        monkeypatch,
        labels={"d/one": {LABEL}, "d/two": {LABEL}},
        issues={"d/one": [{"number": 4, "labels": [LABEL]}, {"number": 2, "labels": [LABEL]}]},
        variable="d/one d/two d/three",
    )
    assert downstream.run(["upgrade-issues", "--list"]) == 0
    assert fake.changes == []
    assert capsys.readouterr().out == (
        "https://github.com/d/one/issues/2\n"
        "https://github.com/d/one/issues/4\n"
        "d/two has no open upgrade issue\n"
        "d/three has no open upgrade issue, and lacks the label upgrade:up\n"
    )


def test_list_failed_repository_goes_on(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch, failing=frozenset({"d/one"}), issues={"d/two": [{"number": 1, "labels": [LABEL]}]})
    assert downstream.run(["upgrade-issues", "--list"]) == 1
    assert fake.changes == []
    captured = capsys.readouterr()
    assert captured.out == "https://github.com/d/two/issues/1\n"
    assert "d/one failed: HTTP 403 from" in captured.err


def test_list_label_check_fails(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch, variable="d/one")
    request = fake.request

    def label_forbidden(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if "/labels/" in url:
            raise http_error(url, 403)
        return request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", label_forbidden)
    assert downstream.run(["upgrade-issues", "--list"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "d/one failed: HTTP 403 from" in captured.err


def test_title() -> None:
    assert downstream_issues.title("owner/name") == "Tracking issue for next upgrade of name"
    assert (
        downstream_issues.title("owner/name", "1.2.3")
        == "Tracking issue for next upgrade of name (next version after 1.2.3)"
    )


def test_title_names_latest_release(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch, variable="d/one", release="v0.6.7")
    assert downstream.run(["upgrade-issues"]) == 0
    title = "Tracking issue for next upgrade of up (next version after 0.6.7)"
    assert fake.changes == [("POST", "d/one/issues", {"title": title, "labels": [LABEL]})]
    assert capsys.readouterr().out == "https://github.com/d/one/issues/9 (created)\n"


def test_list_reads_no_release(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch, variable="d/one", issues={"d/one": [{"number": 1, "labels": [LABEL]}]})
    request = fake.request

    def no_release(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        assert "/releases/" not in url
        return request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", no_release)
    assert downstream.run(["upgrade-issues", "--list"]) == 0
    assert capsys.readouterr().out == "https://github.com/d/one/issues/1\n"


def test_unreadable_upstream(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch, variable="d/one", unreadable_upstream=True)
    assert downstream.run(["upgrade-issues"]) == 1
    assert fake.changes == []
    assert "HTTP 404" in capsys.readouterr().err


def test_release_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGitHub(monkeypatch, variable="d/one")
    request = fake.request

    def release_forbidden(method: str, url: str, token: str, *, json_body: object = None) -> Any:
        if "/releases/" in url:
            raise http_error(url, 403)
        return request(method, url, token, json_body=json_body)

    monkeypatch.setattr(github, "request", release_forbidden)
    assert downstream.run(["upgrade-issues"]) == 1
    assert fake.changes == []
    assert "HTTP 403" in capsys.readouterr().err
