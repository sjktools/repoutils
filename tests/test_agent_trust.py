"""Tests for repoutils.agent_trust."""

import base64
import io
import re
import urllib.error
from email.message import Message
from typing import Any

import pytest

from repoutils import agent_trust, config, github

BOT = {"user": {"login": "coderabbitai[bot]", "type": "Bot"}, "author_association": "NONE"}
ACTIONS_BOT = {"user": {"login": "github-actions[bot]", "type": "Bot"}, "author_association": "NONE"}
# A user can't have [] in a login, but the type is checked too.
FAKE_BOT = {"user": {"login": "github-actions[bot]", "type": "User"}, "author_association": "NONE"}
HUMAN_UNTRUSTED = {"user": {"login": "mallory", "type": "User"}, "author_association": "NONE"}
NO_USER: dict[str, Any] = {"user": None, "author_association": "NONE"}
MEMBER = {"user": {"login": "alice", "type": "User"}, "author_association": "MEMBER"}


def test_is_bot_and_is_trusted_comment() -> None:
    assert agent_trust.is_bot(BOT) is True
    assert agent_trust.is_bot(HUMAN_UNTRUSTED) is False
    assert agent_trust.is_bot(NO_USER) is False
    assert agent_trust.is_trusted(BOT) is False
    assert agent_trust.login(NO_USER) == "unknown"
    # Only the bots the project names are trusted: by default github-actions[bot].
    assert agent_trust.is_trusted_comment(ACTIONS_BOT) is True
    assert agent_trust.is_trusted_comment(BOT) is False
    assert agent_trust.is_trusted_comment(BOT, ["coderabbitai[bot]"]) is True
    assert agent_trust.is_trusted_comment(FAKE_BOT) is False
    assert agent_trust.is_trusted_comment(MEMBER, ()) is True
    assert agent_trust.is_trusted_comment(HUMAN_UNTRUSTED) is False


def test_filter_trusted_comments(capsys: pytest.CaptureFixture[str]) -> None:
    items = [MEMBER, ACTIONS_BOT, BOT, HUMAN_UNTRUSTED, NO_USER]
    assert agent_trust.filter_trusted_comments(items, include_untrusted=False) == [MEMBER, ACTIONS_BOT]
    err = capsys.readouterr().err
    assert "Warning: skipping comment by @coderabbitai[bot] because the author is untrusted." in err
    assert "Warning: skipping comment by @mallory because the author is untrusted." in err
    assert "Warning: skipping comment by @unknown because the author is untrusted." in err

    kept = agent_trust.filter_trusted_comments(
        items, include_untrusted=False, trusted_bots=["coderabbitai[bot]"], label="review"
    )
    assert kept == [MEMBER, BOT]
    assert "skipping review by @github-actions[bot]" in capsys.readouterr().err

    # With include_untrusted=True, everything is kept and no warnings are printed.
    assert agent_trust.filter_trusted_comments(items, include_untrusted=True) == items
    assert capsys.readouterr().err == ""


def test_prompt_comments_refuses_an_untrusted_author() -> None:
    # A bot-opened issue or pull request is still refused without --include-untrusted.
    with pytest.raises(RuntimeError, match="opened by @dependabot\\[bot\\]"):
        agent_trust.prompt_comments(
            "o/r",
            1,
            {"user": {"login": "dependabot[bot]", "type": "Bot"}, "author_association": "NONE"},
            [],
            include_untrusted=False,
            verb="review",
            trusted_bots=["dependabot[bot]"],
        )
    assert agent_trust.prompt_comments(
        "o/r", 1, MEMBER, [BOT, MEMBER], include_untrusted=False, verb="plan", trusted_bots=["coderabbitai[bot]"]
    ) == [BOT, MEMBER]


def _contents(text: str) -> dict[str, Any]:
    # GitHub wraps the base64 at 60 characters.
    encoded = base64.b64encode(text.encode()).decode()
    return {"encoding": "base64", "content": "\n".join(encoded[i : i + 60] for i in range(0, len(encoded), 60))}


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://api.github.com/x", code, "error", Message(), io.BytesIO(b"{}"))


@pytest.mark.parametrize(
    ("pyproject", "expected"),
    [
        ('[tool.repoutils.agy]\ntrusted-bots = ["a[bot]", "b[bot]"]\n', ("a[bot]", "b[bot]")),
        ("[tool.repoutils.agy]\ntrusted-bots = []\n", ()),
        ('[tool.repoutils.agy]\nmemory = "8G"\n', agent_trust.DEFAULT_TRUSTED_BOTS),
        ('[project]\nname = "x"\n', agent_trust.DEFAULT_TRUSTED_BOTS),
    ],
)
def test_repo_trusted_bots_reads_the_default_branch(
    pyproject: str, expected: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    urls: list[str] = []

    def fake_request(method: str, url: str, token: str) -> dict[str, Any]:
        urls.append(url)
        return _contents(pyproject)

    monkeypatch.setattr(github, "request", fake_request)
    assert agent_trust.repo_trusted_bots("o/r", "tok") == expected
    # No ref, so GitHub serves the default branch, never a pull request's head.
    assert urls == [f"{github.API_URL}/repos/o/r/contents/pyproject.toml"]


def test_repo_trusted_bots_custom_default(monkeypatch: pytest.MonkeyPatch) -> None:
    custom = ("github-actions[bot]", "coderabbitai[bot]")

    def missing(method: str, url: str, token: str) -> dict[str, Any]:
        raise _http_error(404)

    monkeypatch.setattr(github, "request", missing)
    assert agent_trust.repo_trusted_bots("o/r", "tok", default=custom) == custom

    for pyproject, expected in [
        ('[tool.repoutils.agy]\nmemory = "8G"\n', custom),
        ('[project]\nname = "x"\n', custom),
        ('[tool.repoutils.agy]\ntrusted-bots = ["only[bot]"]\n', ("only[bot]",)),
        ("[tool.repoutils.agy]\ntrusted-bots = []\n", ()),
    ]:
        monkeypatch.setattr(github, "request", lambda method, url, token, text=pyproject: _contents(text))
        assert agent_trust.repo_trusted_bots("o/r", "tok", default=custom) == expected


def test_repo_trusted_bots_without_pyproject(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(method: str, url: str, token: str) -> dict[str, Any]:
        raise _http_error(404)

    monkeypatch.setattr(github, "request", missing)
    assert agent_trust.repo_trusted_bots("o/r", "tok") == agent_trust.DEFAULT_TRUSTED_BOTS


def test_repo_trusted_bots_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(method: str, url: str, token: str) -> dict[str, Any]:
        raise _http_error(403)

    monkeypatch.setattr(github, "request", forbidden)
    with pytest.raises(urllib.error.HTTPError) as raised:
        agent_trust.repo_trusted_bots("o/r", "tok")
    raised.value.close()

    for text, message in [
        ("not = [toml", "o/r's pyproject.toml: "),
        ('[tool.repoutils]\nagy = "x"\n', r"\[tool.repoutils.agy\] must be a table"),
        ("[tool.repoutils.agy]\ntrusted-bots = [1]\n", "trusted-bots must be a list of strings"),
        ('tool = "x"\n', r"\[tool\] must be a table"),
        ("[tool]\nrepoutils = 1\n", r"\[tool.repoutils\] must be a table"),
    ]:
        monkeypatch.setattr(github, "request", lambda method, url, token, text=text: _contents(text))
        with pytest.raises(config.ConfigError, match=message):
            agent_trust.repo_trusted_bots("o/r", "tok")
    # A directory's listing, or a file too big for GitHub to give inline.
    for listing in ([{"name": "pyproject.toml"}], {"content": None}, {"encoding": "none", "content": ""}):
        monkeypatch.setattr(github, "request", lambda method, url, token, listing=listing: listing)
        with pytest.raises(config.ConfigError, match="GitHub didn't give its content"):
            agent_trust.repo_trusted_bots("o/r", "tok")
    monkeypatch.setattr(github, "request", lambda method, url, token: {"encoding": "base64", "content": "!!"})
    with pytest.raises(config.ConfigError, match=re.escape("o/r's pyproject.toml")):
        agent_trust.repo_trusted_bots("o/r", "tok")
