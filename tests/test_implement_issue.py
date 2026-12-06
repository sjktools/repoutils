"""Tests for repoutils.commands.implement_issue."""

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest

from repoutils import github, issue_agent, pull_request
from repoutils.checkout import git_env
from repoutils.commands import implement_issue

URL = "https://github.com/o/r/issues/7"
OWNER = {"author_association": "OWNER"}
MSB_0_7_14 = ["uvx", "microsandbox==0.7.14"]
ISSUE = {"number": 7, "title": "Add a thing", "state": "open", "body": "Please.", **OWNER}


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, env=git_env(), check=True, capture_output=True, text=True
    ).stdout.strip()


def _pull(url: str, state: str = "OPEN") -> dict[str, str]:
    return {"url": url, "state": state}


def _page(
    events: list[dict[str, Any] | None], *, closing: list[dict[str, Any] | None] | None = None, after: str | None = None
) -> dict[str, Any]:
    return {
        "repository": {
            "issue": {
                "closedByPullRequestsReferences": {"nodes": closing or []},
                "timelineItems": {"pageInfo": {"hasNextPage": after is not None, "endCursor": after}, "nodes": events},
            }
        }
    }


def test_linked_pulls(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = {
        None: _page(
            [
                {"__typename": "CrossReferencedEvent", "source": _pull("u/mention")},
                {"__typename": "CrossReferencedEvent", "source": _pull("u/closes")},
                {"__typename": "CrossReferencedEvent", "source": _pull("u/merged", "MERGED")},
                # An issue that mentions it.
                {"__typename": "CrossReferencedEvent", "source": {}},
                None,
                {"__typename": "ConnectedEvent", "subject": _pull("u/linked")},
                {"__typename": "ConnectedEvent", "subject": _pull("u/unlinked")},
            ],
            closing=[_pull("u/closes"), _pull("u/closed", "CLOSED"), None],
            after="c1",
        ),
        "c1": _page([{"__typename": "DisconnectedEvent", "subject": _pull("u/unlinked")}]),
    }
    seen: list[dict[str, Any]] = []

    def fake_graphql(query: str, variables: dict[str, Any], token: str) -> dict[str, Any]:
        assert token == "tok"
        seen.append(variables)
        return pages[variables["cursor"]]

    monkeypatch.setattr(github, "graphql", fake_graphql)
    assert implement_issue.linked_pulls("o/r", 7, "tok") == (["u/closes", "u/linked"], ["u/mention"])
    assert [v["cursor"] for v in seen] == [None, "c1"]
    assert seen[0] | {"cursor": None} == {"owner": "o", "name": "r", "number": 7, "cursor": None}


@pytest.fixture
def no_links(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pull_request, "open_pr", lambda repo, branch, token: None)
    monkeypatch.setattr(implement_issue, "linked_pulls", lambda repo, number, token: ([], []))


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A bare repository on main, which the faked `gh repo clone` clones."""
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    for name in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{name}_NAME", "a")
        monkeypatch.setenv(f"{name}_EMAIL", "a@b")
    bare = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    _git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", str(bare))
    seed.mkdir()
    _git(seed, "init", "--quiet", "--initial-branch=main")
    (seed / "app.py").write_text("x = 1\n")
    (seed / "justfile").write_text("set minimum-version := '1.58.0'\n")
    (seed / "uv.lock").write_text("")
    (seed / "pyproject.toml").write_text('[dependency-groups]\ndev = ["pytest"]\n')
    _git(seed, "add", "--all")
    _git(seed, "commit", "--quiet", "--message", "start")
    _git(seed, "push", "--quiet", str(bare), "main")
    real_run_cmd = issue_agent.run_cmd

    def fake_run_cmd(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["gh", "repo", "clone"]:
            assert cmd[3] == "github.com/o/r"
            return real_run_cmd(["git", "clone", "--quiet", str(bare), cmd[4]])
        return real_run_cmd(cmd, **kw)

    monkeypatch.setattr(issue_agent, "run_cmd", fake_run_cmd)
    monkeypatch.setattr(issue_agent, "fetch_open_issue", lambda repo, num, tok: (ISSUE, []))
    return bare


def _agent(
    edits: dict[str, str],
    calls: list[dict[str, Any]],
    *,
    plant_git: bool = True,
    response: str | None = None,
) -> Any:
    def fake(repo_dir: Path, prompt: str, **kw: Any) -> str:
        calls.append({"repo_dir": repo_dir, "prompt": prompt, **kw})
        assert not (repo_dir / ".git").exists()
        for name, text in edits.items():
            (repo_dir / name).parent.mkdir(parents=True, exist_ok=True)
            (repo_dir / name).write_text(text)
        if plant_git:
            # A Git directory the agent makes is never used.
            (repo_dir / ".git").mkdir()
            (repo_dir / ".git" / "config").write_text("[core]\n\tfsmonitor = false\n")
        return response.format(repo_dir=repo_dir) if response is not None else "## Summary\n\nAdded a thing."

    return fake


@pytest.mark.usefixtures("no_links")
def test_main_pushes_and_opens_a_draft(
    origin: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(issue_agent, "run_antigravity", _agent({"app.py": "x = 2\n"}, calls))
    created: list[dict[str, Any]] = []

    def fake_create(repo: str, token: str, **kw: Any) -> str:
        created.append({"repo": repo, "token": token, **kw})
        return "https://github.com/o/r/pull/8"

    monkeypatch.setattr(pull_request, "create", fake_create)

    assert implement_issue.main([URL, "--on-host", "--agy-cmd", "my agy"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "Opened https://github.com/o/r/pull/8 for o/r#7.\n"
    assert "Ignoring the Git files agy made: .git" in captured.err
    assert calls[0]["agy_cmd"] == ["my", "agy"]
    assert calls[0]["dangerously_skip_permissions"] is False
    assert calls[0]["isolate"] is False
    assert calls[0]["read_only"] is False
    assert calls[0]["setup"] == []
    assert calls[0]["memory"] == "4G"
    assert "Please." in calls[0]["prompt"]
    assert "locked environment is installed and on `PATH`" not in calls[0]["prompt"]
    assert created == [
        {
            "repo": "o/r",
            "token": "tok",
            "branch": "repoutils/issue-7",
            "base": "main",
            "title": "Add a thing",
            "body": "Closes #7.\n\n## Summary\n\nAdded a thing.\n",
            "draft": True,
        }
    ]
    assert _git(origin, "show", "repoutils/issue-7:app.py") == "x = 2"
    assert _git(origin, "log", "-1", "--format=%B", "repoutils/issue-7").startswith("Add a thing\n\nCloses #7")


@pytest.mark.usefixtures("no_links", "origin")
def test_main_isolated_dry_run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(issue_agent, "run_antigravity", _agent({"new/file.py": "y = 1\n"}, calls))
    volumes: list[bool] = []
    monkeypatch.setattr(
        pull_request, "create", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not open"))
    )

    monkeypatch.setattr(issue_agent, "ensure_sandbox_volume", lambda **kw: volumes.append(kw["msb_cmd"] == MSB_0_7_14))
    argv = [URL, "--isolate", "--branch-prefix", "fix/", "--memory", "8G", "--microsandbox-version", "0.7.14"]
    assert implement_issue.main([*argv, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "+++ b/new/file.py" in out
    assert out.endswith("\nAdd a thing\n\nCloses #7.\n\n## Summary\n\nAdded a thing.\n")
    assert volumes == [True]
    assert calls[0]["isolate"] is True
    assert calls[0]["dangerously_skip_permissions"] is True
    assert calls[0]["name_prefix"] == "implement-issue"
    assert calls[0]["read_only"] is False
    assert calls[0]["setup"] == ["uv tool install rust-just==1.58.0", "uv sync --locked --group dev"]
    assert calls[0]["memory"] == "8G"
    assert calls[0]["msb_cmd"] == MSB_0_7_14
    assert not calls[0]["repo_dir"].parent.exists()
    assert "locked environment is installed and on `PATH`" in calls[0]["prompt"]


@pytest.mark.usefixtures("no_links", "origin")
@pytest.mark.parametrize(
    ("edits", "args", "error"),
    [
        ({}, [], "agy changed nothing, so there's no pull request to open for o/r#7"),
        ({"a": "1\n", "b": "2\n"}, ["--max-files", "1"], "more than --max-files 1"),
    ],
)
def test_main_refuses_the_change(
    edits: dict[str, str],
    args: list[str],
    error: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(issue_agent, "run_antigravity", _agent(edits, calls, plant_git=bool(edits)))
    assert implement_issue.main([URL, "--on-host", *args]) == 1
    err = capsys.readouterr().err
    assert error in err
    assert ("Ignoring the Git files" in err) == bool(edits)
    # A change it refuses is kept, but there's nothing to keep when agy changed nothing.
    work: Path = calls[0]["repo_dir"]
    assert work.exists() == bool(edits)
    assert ("Kept the copy agy worked on" in err) == bool(edits)
    shutil.rmtree(work.parent, ignore_errors=True)


@pytest.mark.usefixtures("no_links", "origin")
def test_main_keeps_the_work_when_agy_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    works: list[Path] = []

    def fail(repo_dir: Path, prompt: str, **kw: Any) -> str:
        works.append(repo_dir)
        (repo_dir / "app.py").write_text("x = 3\n")
        raise RuntimeError("Antigravity exited with code 255.")

    monkeypatch.setattr(issue_agent, "run_antigravity", fail)
    assert implement_issue.main([URL, "--on-host"]) == 1
    err = capsys.readouterr().err
    work = works[0]
    assert (work / "app.py").read_text() == "x = 3\n"
    assert f"Kept the copy agy worked on in {work}, and the clone it came from in {work.parent / 'repo'}." in err
    assert f"`git --git-dir={work.parent / 'repo' / '.git'} --work-tree={work} status`" in err
    assert f"Delete {work.parent} when you're done with it." in err
    status = subprocess.run(
        ["git", f"--git-dir={work.parent / 'repo' / '.git'}", f"--work-tree={work}", "status", "--short"],
        env=git_env(),
        capture_output=True,
        text=True,
        check=True,
    )
    assert status.stdout == " M app.py\n"
    shutil.rmtree(work.parent)


@pytest.mark.usefixtures("no_links", "origin")
def test_main_removes_the_clone_when_cloning_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    made: list[Path] = []
    real = tempfile.TemporaryDirectory

    def recording(**kw: Any) -> tempfile.TemporaryDirectory[str]:
        tmp = real(**kw)
        made.append(Path(tmp.name))
        return tmp

    monkeypatch.setattr(tempfile, "TemporaryDirectory", recording)
    monkeypatch.setattr(pull_request, "prepare", lambda *a: (_ for _ in ()).throw(RuntimeError("no base")))
    assert implement_issue.main([URL, "--on-host"]) == 1
    err = capsys.readouterr().err
    assert "no base" in err
    assert "Kept" not in err
    assert not made[0].exists()


@pytest.mark.usefixtures("no_links", "origin")
def test_main_allows_workflow_changes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(issue_agent, "run_antigravity", _agent({".github/workflows/ci.yml": "on: push\n"}, []))
    assert implement_issue.main([URL, "--on-host", "--dry-run"]) == 0
    assert "+++ b/.github/workflows/ci.yml" in capsys.readouterr().out


@pytest.mark.usefixtures("no_links", "origin")
def test_main_dry_run_prints_the_diff_bytes(
    monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    def fake(repo_dir: Path, prompt: str, **kw: Any) -> str:
        (repo_dir / "latin1.txt").write_bytes(b"caf\xe9\n")
        return "Summary"

    monkeypatch.setattr(issue_agent, "run_antigravity", fake)
    assert implement_issue.main([URL, "--on-host", "--dry-run"]) == 0
    out = capsysbinary.readouterr().out
    assert b"+caf\xe9\n" in out
    assert out.endswith(b"\nAdd a thing\n\nCloses #7.\n\nSummary\n")


def test_main_needs_isolate_or_on_host(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        implement_issue.main([URL])
    assert raised.value.code == 2
    assert "one of the arguments --isolate --on-host is required" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (["--isolate", "--agy-cmd", "agy"], "--isolate cannot be combined with --agy-cmd."),
        (["--on-host", "--agy-cmd", " "], "--agy-cmd must not be empty."),
        (["--on-host", "--max-lines", "0"], "--max-lines must be at least 1."),
        (["--on-host", "--setup", "uv sync"], "--setup and --no-setup need --isolate"),
        (["--on-host", "--memory", "8G"], "--memory needs --isolate"),
        (["--on-host", "--microsandbox-version", "0.7.14"], "--microsandbox-version needs --isolate"),
        (["--isolate", "--microsandbox-version", " "], "--microsandbox-version must not be empty."),
    ],
)
def test_main_rejects_options(args: list[str], error: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert implement_issue.main([URL, *args]) == 1
    assert error in capsys.readouterr().err


def test_main_refuses_untrusted_issue(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    issue = ISSUE | {"author_association": "NONE", "user": {"login": "eve"}}
    monkeypatch.setattr(issue_agent, "fetch_open_issue", lambda repo, num, tok: (issue, []))
    assert implement_issue.main([URL, "--on-host"]) == 1
    assert "pass --include-untrusted to implement it anyway" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("own", "closing", "mentioning", "force", "error"),
    [
        ("https://github.com/o/r/pull/3", [], [], True, "Pull request https://github.com/o/r/pull/3 from b"),
        (None, ["u/1"], [], False, "o/r#7 has open pull requests: u/1 closes it (pass --force"),
        (None, [], ["u/2"], False, "o/r#7 has open pull requests: u/2 mentions it (pass --force"),
        (None, ["u/1"], ["u/2"], True, None),
        (None, [], [], False, None),
    ],
)
def test_check_linked(
    own: str | None,
    closing: list[str],
    mentioning: list[str],
    force: bool,
    error: str | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_open_pr(repo: str, branch: str, token: str) -> str | None:
        assert (repo, branch, token) == ("o/r", "b", "tok")
        return own

    monkeypatch.setattr(pull_request, "open_pr", fake_open_pr)
    monkeypatch.setattr(implement_issue, "linked_pulls", lambda repo, number, token: (closing, mentioning))
    if error is not None:
        with pytest.raises(RuntimeError, match=error.replace("(", r"\(").replace(".", r"\.")):
            implement_issue._check_linked("o/r", 7, "b", "tok", force=force)  # pyright: ignore[reportPrivateUsage]
        return
    implement_issue._check_linked("o/r", 7, "b", "tok", force=force)  # pyright: ignore[reportPrivateUsage]
    err = capsys.readouterr().err
    assert err == ("Implementing o/r#7 even though u/1 closes it; u/2 mentions it.\n" if closing else "")


def test_build_prompt_includes_context() -> None:
    prompt = implement_issue.build_prompt("# Issue #7: Add a thing")
    assert prompt.endswith("# Issue #7: Add a thing\n")
    assert "not a Git checkout" in prompt
    assert "Run the tests and checks if you can." in prompt
    assert "uv run --no-project --with" not in prompt
    assert "repository-relative path in inline code formatting" in prompt
    assert "`file://`" in prompt
    assert "Do not add a `Closes` line" in prompt

    with_env = implement_issue.build_prompt("# Issue #7: Add a thing", dev_env_installed=True)
    assert "locked environment is installed and on `PATH`" in with_env
    assert "uv run --no-project --with" in with_env


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Updated [push_bundle.py](file:///home/agent/repo/src/repoutils/commands/push_bundle.py).",
            "Updated `src/repoutils/commands/push_bundle.py`.",
        ),
        (
            "See [`foo.py`](file:///home/agent/repo/src/foo.py#L10-L20) and [upper](FILE:///home/agent/repo/a.py).",
            "See `src/foo.py#L10-L20` and upper (`a.py`).",
        ),
        ("Edited [my file.py](file://localhost/home/agent/repo/dir/my%20file.py).", "Edited `dir/my file.py`."),
        (
            "Changed [the parser](file:///home/agent/repo/src/x(1).py) and [b.py](file:///home/agent/repo/b.py#L1).",
            "Changed the parser (`src/x(1).py`) and `b.py#L1`.",
        ),
        ("Root [the repo](file:///home/agent/repo/) and [](file:///home/agent/repo).", "Root the repo and `.`."),
        (
            "Keep [web](https://example.com), [rel](src/a.py), [other](file:///etc/hosts), "
            "[remote](file://otherhost/home/agent/repo/a.py), and ![img](file:///home/agent/repo/a.png).",
            "Keep [web](https://example.com), [rel](src/a.py), [other](file:///etc/hosts), "
            "[remote](file://otherhost/home/agent/repo/a.py), and ![img](file:///home/agent/repo/a.png).",
        ),
        (
            "Example `[a.py](file:///home/agent/repo/a.py)` and `` [`b.py`](file:///home/agent/repo/b.py) `` "
            "plus [c.py](file:///home/agent/repo/c.py).",
            "Example `[a.py](file:///home/agent/repo/a.py)` and `` [`b.py`](file:///home/agent/repo/b.py) `` "
            "plus `c.py`.",
        ),
        (
            "Before [a.py](file:///home/agent/repo/a.py)\n```markdown\n[b.py](file:///home/agent/repo/b.py)\n"
            "~~~not-closing\n```\n~~~\n[c.py](file:///home/agent/repo/c.py)\n~~~\n"
            "After [d.py](file:///home/agent/repo/d.py)\n",
            "Before `a.py`\n```markdown\n[b.py](file:///home/agent/repo/b.py)\n"
            "~~~not-closing\n```\n~~~\n[c.py](file:///home/agent/repo/c.py)\n~~~\nAfter `d.py`\n",
        ),
        (
            "Kept [up](file:///home/agent/repo/../../etc/passwd), and [down](file:///home/agent/repo/x/../a.py).",
            "Kept [up](file:///home/agent/repo/../../etc/passwd), and down (`a.py`).",
        ),
        (
            "Ticks [a`b.py](file:///home/agent/repo/a%60b.py) and [](file:///home/agent/repo/%60b).",
            "Ticks ``a`b.py`` and `` `b ``.",
        ),
        (
            "Auto <file:///home/agent/repo/a.py>, <FILE:///home/agent/repo/> and <file:///etc/hosts>.",
            "Auto `a.py`, `.` and <file:///etc/hosts>.",
        ),
        (
            "Bare file:///home/agent/repo/a.py#L2, (file:///home/agent/repo/b.py) and file:///etc/hosts.",
            "Bare `a.py#L2`, (`b.py`) and file:///etc/hosts.",
        ),
        (
            "Wrapped `[a.py](file:///home/agent/repo/a.py)\n[b.py](file:///home/agent/repo/b.py)` and\n"
            "[c.py](file:///home/agent/repo/c.py) `x\n\ny` [d.py](file:///home/agent/repo/d.py)\n",
            "Wrapped `[a.py](file:///home/agent/repo/a.py)\n[b.py](file:///home/agent/repo/b.py)` and\n"
            "`c.py` `x\n\ny` `d.py`\n",
        ),
        (
            "[ref][1]\n\n[1]: file:///home/agent/repo/a.py\n",
            "[ref][1]\n\n[1]: file:///home/agent/repo/a.py\n",
        ),
    ],
)
def test_rewrite_file_links(text: str, expected: str) -> None:
    assert implement_issue.rewrite_file_links(text, [Path("/home/agent/repo")]) == expected


def test_rewrite_file_links_work_dirs(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    text = f"Both [a.py](file://{link}/a.py) and [b.py](file://{real}/b.py)."
    assert implement_issue.rewrite_file_links(text, []) == text
    assert implement_issue.rewrite_file_links(text, (link, link.resolve())) == "Both `a.py` and `b.py`."


@pytest.mark.parametrize(
    ("summary_text", "expected"),
    [
        ("Closes #7.\n\n## Summary\n\nDone.", "Closes #7.\n\n## Summary\n\nDone.\n"),
        ("Closes #7\n\nDone.", "Closes #7.\n\nDone.\n"),
        ("closes #7:\n   \n  - item", "Closes #7.\n\n  - item\n"),
        ("Fixes #7.\n\nDone.", "Closes #7.\n\nDone.\n"),
        ("Resolves o/r#7.\n\nDone.", "Closes #7.\n\nDone.\n"),
        ("Closes #7.", "Closes #7.\n"),
        ("Closes #8.\n\nDone.", "Closes #7.\n\nCloses #8.\n\nDone.\n"),
        ("Closes #7 by adding a helper.", "Closes #7.\n\nCloses #7 by adding a helper.\n"),
        ("Done.\n\nCloses #7.", "Closes #7.\n\nDone.\n\nCloses #7.\n"),
    ],
)
def test_format_pr_body(summary_text: str, expected: str) -> None:
    result = implement_issue.format_pr_body(summary_text, repo="o/r", number=7, work_dirs=(Path("/home/agent/repo"),))
    assert result == expected


@pytest.mark.usefixtures("no_links", "origin")
def test_main_sanitizes_pr_body_on_host(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    response = "Closes #7.\n\nUpdated [app.py](file://{repo_dir}/app.py#L1)."
    monkeypatch.setattr(issue_agent, "run_antigravity", _agent({"app.py": "x = 2\n"}, calls, response=response))
    created: list[dict[str, Any]] = []

    def fake_create(repo: str, token: str, **kw: Any) -> str:
        created.append(kw)
        return "u/pr/8"

    monkeypatch.setattr(pull_request, "create", fake_create)

    assert implement_issue.main([URL, "--on-host"]) == 0
    assert created[0]["body"] == "Closes #7.\n\nUpdated `app.py#L1`.\n"


@pytest.mark.usefixtures("no_links", "origin")
def test_main_sanitizes_pr_body_isolated(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[dict[str, Any]] = []
    response = "Closes o/r#7.\n\nAdded [file.py](file:///home/agent/repo/new/file.py)."
    monkeypatch.setattr(issue_agent, "run_antigravity", _agent({"new/file.py": "y = 1\n"}, calls, response=response))
    monkeypatch.setattr(issue_agent, "ensure_sandbox_volume", lambda **kw: None)

    assert implement_issue.main([URL, "--isolate", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.endswith("\nAdd a thing\n\nCloses #7.\n\nAdded `new/file.py`.\n")
