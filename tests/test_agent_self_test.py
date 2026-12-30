"""Tests for repoutils.commands.agent_self_test."""

import io
import json
import urllib.request
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from repoutils import agy_agent, cli, github, issue_agent
from repoutils.commands import agent_self_test, agy_sandbox
from repoutils.commands.agent_self_test import Target

SHA = "a" * 40
SHA2 = "b" * 40
ISSUE = Target("issue", "https://github.com/o/r/issues/3", "o/r", 3)
PULL = Target("pull request", "https://github.com/o/r/pull/5", "o/r", 5)
REPO = Target("repository", "https://github.com/o/r", "o/r")
PAGE = Target("page", "https://example.com/x")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://github.com/o/r/issues/3", ISSUE),
        (" https://github.com/o/r/issues/3/ ", ISSUE),
        ("https://github.com/o/r/pull/5/files", PULL),
        ("o/r", REPO),
        ("https://github.com/o/r", REPO),
        ("https://www.github.com/o/r.git", REPO),
        ("https://github.com/o/r/", REPO),
        ("https://example.com/x", PAGE),
        ("https://github.com/o/r/blob/main/README.md", Target("page", "https://github.com/o/r/blob/main/README.md")),
        ("https://github.com/o/r?tab=readme", Target("page", "https://github.com/o/r?tab=readme")),
    ],
)
def test_parse_target(text: str, expected: Target) -> None:
    assert agent_self_test.parse_target(text) == expected


@pytest.mark.parametrize("text", ["o", "o/..", "ftp://example.com/x", "file:///etc/passwd", "o/r/s", "https://"])
def test_parse_target_rejects(text: str) -> None:
    with pytest.raises(ValueError, match="Not an issue, pull request, repository or http"):
        agent_self_test.parse_target(text)


def test_labels() -> None:
    assert [target.label() for target in (ISSUE, PULL, REPO, PAGE)] == [
        "issue o/r#3",
        "pull request o/r#5",
        "repository o/r",
        "page https://example.com/x",
    ]


def _api(responses: dict[str, Any], calls: list[str] | None = None) -> Callable[..., Any]:
    def request(method: str, url: str, token: str, **_: Any) -> Any:
        assert (method, token) == ("GET", "tok")
        if calls is not None:
            calls.append(url)
        value = responses[url.removeprefix(github.API_URL)]
        return value.pop(0) if isinstance(value, list) and value and isinstance(value[0], list | dict) else value

    return request


ISSUES = f"/repos/o/r/issues?state=all&sort=created&direction=desc&per_page={github.PER_PAGE}&page="
PULLS = f"/repos/o/r/pulls?state=all&sort=created&direction=desc&per_page={github.PER_PAGE}&page="
OWNER = {"author_association": "OWNER"}


def test_default_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    # A full first page of pull requests and an untrusted issue, so the issue is on the second page.
    first = [{"pull_request": {}, **OWNER}] * (github.PER_PAGE - 1) + [{"number": 8, "author_association": "NONE"}]
    pulls = [
        {"number": 6, "html_url": "x", "author_association": "CONTRIBUTOR"},
        {"number": 5, "html_url": PULL.url, **OWNER},
    ]
    responses = {
        f"{ISSUES}1": [first],
        f"{ISSUES}2": [[{"number": 3, "html_url": ISSUE.url, "author_association": "MEMBER"}]],
        f"{PULLS}1": [pulls],
    }
    monkeypatch.setattr(github, "request", _api(responses))
    assert agent_self_test.default_targets("o/r", "tok") == [ISSUE, PULL]


def test_default_targets_needs_something_to_read(monkeypatch: pytest.MonkeyPatch) -> None:
    responses = {f"{ISSUES}1": [[{"pull_request": {}, **OWNER}]], f"{PULLS}1": [[{"number": 1}]]}
    monkeypatch.setattr(github, "request", _api(responses))
    with pytest.raises(RuntimeError, match="no issues or pull requests from its owner, members or collaborators"):
        agent_self_test.default_targets("o/r", "tok")


class _Response(io.BytesIO):
    def __init__(self, content: bytes, charset: str | None) -> None:
        super().__init__(content)
        self.headers = Message()
        if charset:
            self.headers["Content-Type"] = f"text/html; charset={charset}"


def _page(monkeypatch: pytest.MonkeyPatch, content: bytes, charset: str | None = None) -> list[Any]:
    requests: list[Any] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> _Response:
        requests.append(request)
        return _Response(content, charset)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return requests


def test_read_facts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        github,
        "request",
        _api(
            {
                "/repos/o/r/issues/3": {"title": "Fix it", "user": {"login": "simon"}},
                "/repos/o/r/pulls/5": {"head": {"sha": SHA}},
                "/repos/o/r": {"default_branch": "release#1"},
                "/repos/o/r/branches/release%231": {"commit": {"sha": SHA2}},
            }
        ),
    )
    requests = _page(monkeypatch, b"<html><head><TITLE lang=en>\n  Caf\xc3\xa9 &amp; co\n</title></head>")
    assert agent_self_test.read_facts(ISSUE, "tok") == {"title": "Fix it", "author": "simon"}
    assert agent_self_test.read_facts(PULL, "tok") == {"head_sha": SHA}
    assert agent_self_test.read_facts(REPO, "tok") == {"head_sha": SHA2}
    assert agent_self_test.read_facts(PAGE, "tok") == {"title": "\n  Café & co\n"}
    assert requests[0].full_url == PAGE.url


def test_read_facts_refuses_a_pull_request_as_an_issue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "request", _api({"/repos/o/r/issues/3": {"pull_request": {}, "title": "t"}}))
    with pytest.raises(RuntimeError, match="is a pull request, not an issue"):
        agent_self_test.read_facts(ISSUE, "tok")


def test_page_title(monkeypatch: pytest.MonkeyPatch) -> None:
    _page(monkeypatch, "<title>Ünï</title>".encode("latin-1"), "latin-1")
    assert agent_self_test.read_facts(PAGE, "tok") == {"title": "Ünï"}
    _page(monkeypatch, b"<title>ok</title>", "no-such-charset")
    assert agent_self_test.read_facts(PAGE, "tok") == {"title": "ok"}
    _page(monkeypatch, b"<!-- <title>Old</title> --><title>Real</title>")
    assert agent_self_test.read_facts(PAGE, "tok") == {"title": "Real"}
    _page(monkeypatch, b'<meta content="<!--"><title>A &amp;lt; b</title><title>Second</title>')
    assert agent_self_test.read_facts(PAGE, "tok") == {"title": "A &lt; b"}
    _page(monkeypatch, b"<html>no title</html><!-- <title>unclosed</title>")
    with pytest.raises(RuntimeError, match="has no <title>"):
        agent_self_test.read_facts(PAGE, "tok")


def test_build_prompt() -> None:
    prompt = agent_self_test.build_prompt([ISSUE, PAGE], isolate=True, github_token=False)
    assert '1. The issue o/r#3 (https://github.com/o/r/issues/3): its "title", and its "author"' in prompt
    assert '2. The page https://example.com/x (https://example.com/x): its "title"' in prompt
    assert "There is no GitHub token here" in prompt
    assert "say so in that target's line rather than guess" in prompt
    assert '{"target": 2, "unreadable": ' in prompt


def test_parse_answers() -> None:
    text = "\n".join(
        [
            "Done.",
            '{"target": 1, "title": "old"}',
            '`{"target": 1, "title": "new"}`',
            '{"target": true, "title": "bool"}',
            '{"target": "2"}',
            "{not json",
            "[1]",
            '  {"target": 3, "unreadable": "404"}',
        ]
    )
    assert agent_self_test.parse_answers(text) == {
        1: {"target": 1, "title": "new"},
        3: {"target": 3, "unreadable": "404"},
    }


@pytest.mark.parametrize(
    ("expected", "answer", "result"),
    [
        ({"title": "A  b & c"}, {"title": " A b & c\n"}, ("pass", "")),
        # An issue title is plain text, so an entity in it isn't decoded.
        ({"title": "A &amp; B"}, {"title": "A & B"}, ("fail", 'title is "A & B", not "A &amp; B"')),
        ({"title": "t"}, {"title": "t", "unreadable": None}, ("pass", "")),
        ({"title": "t"}, {"title": "u", "unreadable": " "}, ("fail", 'title is "u", not "t"')),
        ({"author": "Simon"}, {"author": "@simon"}, ("pass", "")),
        ({"head_sha": SHA}, {"head_sha": SHA.upper()}, ("pass", "")),
        ({"title": "t"}, None, ("fail", "no answer")),
        ({"title": "t"}, {"unreadable": "no token\x1b[2J"}, ("couldn't read", "no token [2J")),
    ],
)
def test_check(expected: dict[str, str], answer: dict[str, object] | None, result: tuple[str, str]) -> None:
    # A wrong answer reads the facts again, and gets the same ones.
    assert agent_self_test.check(expected, answer, lambda: expected) == result


def test_check_reads_a_moved_head_again() -> None:
    assert agent_self_test.check({"head_sha": SHA}, {"head_sha": SHA2}, lambda: {"head_sha": SHA2}).outcome == "pass"
    assert agent_self_test.check({"head_sha": SHA}, {"head_sha": SHA2}, lambda: {"head_sha": SHA}) == (
        "fail",
        f'head_sha is "{SHA2}", not "{SHA}"',
    )
    assert agent_self_test.check(
        {"title": "t", "author": "a"}, {"title": 1}, lambda: {"title": "t", "author": "a"}
    ) == ("fail", "no title; no author")


def _fake_world(monkeypatch: pytest.MonkeyPatch, answer: str) -> list[dict[str, Any]]:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setattr(
        github,
        "request",
        _api(
            {
                "/repos/o/r/issues/3": {"title": "Fix it", "user": {"login": "simon"}},
                "/repos/o/r/pulls/5": {"head": {"sha": SHA}},
                f"{ISSUES}1": [[{"number": 3, "html_url": ISSUE.url, **OWNER}]],
                f"{PULLS}1": [[{"number": 5, "html_url": PULL.url, **OWNER}]],
            }
        ),
    )
    monkeypatch.setattr(github, "repo", lambda name: "o/r")
    monkeypatch.setattr(agy_agent, "ensure_sandbox_volume", lambda **_: None)
    calls: list[dict[str, Any]] = []

    def run_agent(repo_dir: Path, prompt: str, **kwargs: Any) -> str:
        calls.append({"repo_dir": repo_dir, "prompt": prompt, **kwargs})
        return answer

    monkeypatch.setattr(issue_agent, "run_agent", run_agent)
    return calls


def test_main_passes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    answer = "\n".join(
        [
            json.dumps({"target": 1, "title": "Fix it", "author": "simon"}),
            json.dumps({"target": 2, "head_sha": SHA}),
        ]
    )
    calls = _fake_world(monkeypatch, answer)
    assert cli.main(["agent-self-test", "--isolate", "--no-setup"]) == 0
    assert capsys.readouterr().out == (
        "pass: issue o/r#3\npass: pull request o/r#5\n2 passed, 0 failed, 0 couldn't be read.\n"
    )
    assert calls[0]["repo_dir"] == tmp_path
    assert calls[0]["read_only"] is True
    assert calls[0]["isolate"] is True
    assert calls[0]["dangerously_skip_permissions"] is True
    assert calls[0]["name_prefix"] == "agent-self-test"
    assert calls[0]["setup"] == []
    assert calls[0]["github_token"] == "tok"
    assert "Its token works only for `api.github.com`" in calls[0]["prompt"]


def test_main_fails_a_wrong_answer(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    answer = json.dumps({"target": 1, "unreadable": "can't reach GitHub"})
    calls = _fake_world(monkeypatch, answer)
    argv = ["agent-self-test", "--on-host", "--harness", "claude", ISSUE.url, PULL.url]
    assert cli.main(argv) == 1
    out = capsys.readouterr().out
    assert out == (
        "couldn't read: issue o/r#3: can't reach GitHub\n"
        "fail: pull request o/r#5: no answer\n"
        "0 passed, 1 failed, 1 couldn't be read.\n"
    )
    assert calls[0]["github_token"] is None
    assert calls[0]["harness"] == "claude"
    assert calls[0]["dangerously_skip_permissions"] is False


def test_main_only_unreadable_exits_zero(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _fake_world(monkeypatch, json.dumps({"target": 1, "unreadable": "private"}))
    assert cli.main(["agent-self-test", "--isolate", "--no-setup", "--no-github-token", ISSUE.url]) == 0
    assert capsys.readouterr().out.endswith("0 passed, 0 failed, 1 couldn't be read.\n")


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--on-host", "--no-github-token"], "--no-github-token needs --isolate"),
        (["--isolate", "--agy-cmd", "agy"], "--isolate cannot be combined with --agy-cmd"),
        (["--on-host", "--agy-cmd", " "], "--agy-cmd must not be empty"),
        (["--on-host", "--memory", "8G"], "--memory needs --isolate"),
        (["--on-host", "not a target"], "Not an issue, pull request, repository or http"),
        (["--on-host", "--harness", "codex", "--sandbox"], "cannot be combined with --sandbox"),
    ],
)
def test_main_rejects(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    calls = _fake_world(monkeypatch, "")
    assert cli.main(["agent-self-test", *argv]) == 1
    assert message in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize(
    ("options", "setup"),
    [
        (["--isolate"], [agy_sandbox.install_gh_step()]),
        (["--isolate", "--setup", "echo a", "--setup", "echo b"], ["echo a", "echo b"]),
        (["--isolate", "--no-setup"], []),
        (["--on-host"], []),
    ],
)
def test_main_runs_only_the_gh_setup_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, options: list[str], setup: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "uv.lock").write_text("", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[tool.repoutils.agy]\nsetup = ["just ci"]\n', encoding="utf-8")
    calls = _fake_world(monkeypatch, json.dumps({"target": 1, "title": "Fix it", "author": "simon"}))
    assert cli.main(["agent-self-test", *options, ISSUE.url]) == 0
    assert calls[0]["setup"] == setup
