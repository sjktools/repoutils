import contextlib
import io
import json
import subprocess
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any, NoReturn

import pytest

from repoutils import github
from repoutils.commands.find_comment import main


def _comment(comment_id: int, body: str, login: str | None = "me") -> dict[str, Any]:
    return {
        "id": comment_id,
        "html_url": f"https://github.com/o/r/issues/7#issuecomment-{comment_id}",
        "user": None if login is None else {"login": login},
        "body": body,
        "created_at": "2026-11-29T00:00:00Z",
        "updated_at": "2026-11-29T01:00:00Z",
    }


def _run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, argv: list[str], pages: list[list[dict[str, Any]]]
) -> tuple[int, str, str, list[str]]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    urls: list[str] = []

    def request(method: str, url: str, token: str, **kwargs: object) -> Any:
        assert (method, token) == ("GET", "tok")
        urls.append(url)
        return pages[len(urls) - 1]

    monkeypatch.setattr(github, "request", request)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue(), urls


def test_finds_marked_comments_across_pages(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    filler = [_comment(i, "chatter") for i in range(99)]
    pages = [
        [_comment(500, "<!-- repoutils-greeting -->\nhi", login=None), *filler],
        [
            _comment(600, "<!-- repoutils-greeting-other -->\nnot it"),
            _comment(601, "says <!-- repoutils-greeting --> later"),
            _comment(602, "<!-- repoutils-greeting -->\nagain"),
        ],
    ]
    code, out, _, urls = _run(monkeypatch, tmp_path, ["7", "--name", "greeting", "--repo", "o/r"], pages)
    assert code == 0
    assert urls == [
        "https://api.github.com/repos/o/r/issues/7/comments?per_page=100&page=1",
        "https://api.github.com/repos/o/r/issues/7/comments?per_page=100&page=2",
    ]
    result = json.loads(out)
    assert result["found"] is True
    assert result["marker"] == "<!-- repoutils-greeting -->"
    assert [(c["id"], c["author"]) for c in result["comments"]] == [(500, None), (602, "me")]
    assert result["comments"][1] == {
        "id": 602,
        "url": "https://github.com/o/r/issues/7#issuecomment-602",
        "author": "me",
        "created_at": "2026-11-29T00:00:00Z",
        "updated_at": "2026-11-29T01:00:00Z",
    }


def test_not_found_still_exits_zero(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    code, out, _, _ = _run(monkeypatch, tmp_path, ["7", "--name", "greeting", "--repo", "o/r"], [[]])
    assert code == 0
    assert json.loads(out) == {"found": False, "marker": "<!-- repoutils-greeting -->", "comments": []}


def test_author_and_configured_prefix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.repoutils]\ncomment-prefix = "proj"\n')
    pages = [[_comment(1, "<!-- proj-x -->", login="them"), _comment(2, "<!-- proj-x -->", login="bot")]]
    code, out, _, _ = _run(monkeypatch, tmp_path, ["7", "--name", "x", "--repo", "o/r", "--author", "bot"], pages)
    assert code == 0
    result = json.loads(out)
    assert result["marker"] == "<!-- proj-x -->"
    assert [c["id"] for c in result["comments"]] == [2]


def test_repo_defaults_to_github_repository(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "env/repo")
    _, _, _, urls = _run(monkeypatch, tmp_path, ["7", "--name", "x"], [[]])
    assert urls[0].startswith("https://api.github.com/repos/env/repo/issues/7/comments")


def test_api_error_exits_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    def request(method: str, url: str, token: str, **kwargs: object) -> NoReturn:
        raise urllib.error.HTTPError(url, 404, "Not Found", Message(), io.BytesIO(b"no such issue"))

    monkeypatch.setattr(github, "request", request)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(["7", "--name", "x", "--repo", "o/r"])
    assert code == 1
    assert out.getvalue() == ""
    assert "repoutils find-comment: HTTP 404" in err.getvalue()
    assert "no such issue" in err.getvalue()


def test_gh_failure_exits_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    def run(cmd: list[str], **kwargs: object) -> NoReturn:
        raise subprocess.CalledProcessError(4, cmd, stderr="not logged in")

    monkeypatch.setattr(subprocess, "run", run)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code = main(["7", "--name", "x", "--repo", "o/r"])
    assert code == 1
    assert "gh auth token failed:\nnot logged in" in err.getvalue()


def test_name_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["7"])
    assert exit_info.value.code == 2
    assert "--name" in capsys.readouterr().err
