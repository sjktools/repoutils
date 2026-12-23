"""Tests for repoutils.commands.review_pr."""

import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any, Self, override

import pytest

from repoutils import (
    agent_harness,
    agent_trust,
    agy_agent,
    codex_agent,
    github_comments,
    issue_agent,
    pr_conversation,
    pr_review_comment,
)
from repoutils.checkout import git_env
from repoutils.commands import agy_sandbox, review_pr

URL = "https://github.com/o/r/pull/7"
OWNER = {"author_association": "OWNER"}
MSB_0_7_14 = ["uvx", "microsandbox==0.7.14"]
SHA_A = "a" * 40
SHA_B = "b" * 40


@pytest.fixture(autouse=True)
def _default_trusted_bots(monkeypatch: pytest.MonkeyPatch) -> None:
    """Trust the default bots without reading the repository's pyproject.toml from GitHub."""

    def fake_trusted_bots(
        repo: str, token: str, *, default: Sequence[str] = agent_trust.DEFAULT_TRUSTED_BOTS
    ) -> tuple[str, ...]:
        return tuple(default)

    monkeypatch.setattr(agent_trust, "repo_trusted_bots", fake_trusted_bots)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, env=git_env(), check=True, capture_output=True, text=True
    ).stdout.strip()


CONTEXT = pr_review_comment.ReviewContext("main", "2026-01-02T10:00:00Z", False)
READ_AT = "2026-01-03T04:05:06Z"
# The base and --include-untrusted that CONTEXT records.


def _pr(
    *,
    number: int = 7,
    state: str = "open",
    head_sha: str = SHA_A,
    base_sha: str = SHA_B,
    base_ref: str = "main",
    head_label: str = "fork:feature",
    body: str = "Changes.",
    draft: bool = False,
    association: str = "OWNER",
) -> dict[str, Any]:
    return {
        "number": number,
        "title": "Improve widget",
        "state": state,
        "draft": draft,
        "html_url": f"https://github.com/o/r/pull/{number}",
        "body": body,
        "user": {"login": "alice"},
        "author_association": association,
        "base": {"ref": base_ref, "sha": base_sha},
        "head": {"ref": "feature", "label": head_label, "sha": head_sha, "repo": None},
    }


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str, str]:
    """A bare repository with main, a PR commit at refs/pull/7/head, and a newer commit on main.
    Returns ``(bare_path, pr_head_sha, merge_base_sha)``."""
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
    _git(seed, "commit", "--quiet", "--message", "base")
    merge_base_sha = _git(seed, "rev-parse", "HEAD")
    _git(seed, "push", "--quiet", str(bare), "main")

    # Create a PR branch from merge_base_sha and push to refs/pull/7/head.
    _git(seed, "checkout", "--quiet", "-b", "feature")
    (seed / "app.py").write_text("x = 2\n")
    _git(seed, "commit", "--quiet", "--all", "--message", "pr change")
    pr_head_sha = _git(seed, "rev-parse", "HEAD")
    _git(seed, "push", "--quiet", str(bare), "HEAD:refs/pull/7/head")

    # Advance main so merge-base differs from origin/main.
    _git(seed, "checkout", "--quiet", "main")
    (seed / "other.py").write_text("y = 1\n")
    _git(seed, "add", "other.py")
    _git(seed, "commit", "--quiet", "--message", "main moves ahead")
    _git(seed, "push", "--quiet", str(bare), "main")

    real_run_cmd = issue_agent.run_cmd

    def fake_run_cmd(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["gh", "repo", "clone"]:
            assert cmd[3] == "github.com/o/r"
            assert cmd[5:] == ["--", "--origin", "origin"]
            return real_run_cmd(["git", "clone", "--quiet", *cmd[6:], str(bare), cmd[4]])
        return real_run_cmd(cmd, **kw)

    monkeypatch.setattr(issue_agent, "run_cmd", fake_run_cmd)
    monkeypatch.setattr(
        pr_conversation,
        "fetch_open_pr",
        lambda repo, num, tok: (_pr(head_sha=pr_head_sha, base_sha=merge_base_sha), [], [], []),
    )
    monkeypatch.setattr(pr_conversation, "fetch_closing_issues", lambda repo, num, tok, **kw: [])
    return bare, pr_head_sha, merge_base_sha


def test_parse_args_requires_isolate_or_on_host() -> None:
    with pytest.raises(SystemExit):
        review_pr.parse_args([URL])
    with pytest.raises(SystemExit):
        review_pr.parse_args([URL, "--isolate", "--on-host"])


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        (["https://example.com/o/r/pull/1", "--on-host"], "Not a GitHub pull request URL"),
        (["https://github.com/o/r/issues/1", "--on-host"], "Expected URL of the form"),
        ([URL, "--isolate", "--agy-cmd", "my-agy"], "--isolate cannot be combined with --agy-cmd"),
        ([URL, "--on-host", "--agy-cmd", "   "], "--agy-cmd must not be empty"),
        ([URL, "--on-host", "--setup", "echo hi"], "--setup and --no-setup need --isolate"),
        ([URL, "--on-host", "--no-setup"], "--setup and --no-setup need --isolate"),
        ([URL, "--isolate", "--setup", "a", "--no-setup"], "--setup cannot be combined with --no-setup"),
        ([URL, "--on-host", "--memory", "8G"], "--memory needs --isolate"),
        ([URL, "--on-host", "--microsandbox-version", "0.7.14"], "--microsandbox-version needs --isolate"),
        ([URL, "--on-host", "--include-untrusted"], "--include-untrusted needs --isolate"),
        ([URL, "--isolate", "--include-untrusted"], "--include-untrusted needs --no-setup or --setup"),
        ([URL, "--on-host", "--expect-head", "abc123"], "--expect-head must be a full commit SHA"),
        ([URL, "--on-host", "--expect-head", SHA_A.upper()], "--expect-head must be a full commit SHA"),
    ],
)
def test_argument_validation_errors(argv: list[str], error: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert review_pr.main(argv) == 1
    assert error in capsys.readouterr().err


def test_untrusted_pr_and_comments_filtered(
    origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, pr_head_sha, merge_base_sha = origin
    # Untrusted PR author refused without --include-untrusted.
    monkeypatch.setattr(
        pr_conversation,
        "fetch_open_pr",
        lambda repo, num, tok: (_pr(head_sha=pr_head_sha, base_sha=merge_base_sha, association="NONE"), [], [], []),
    )
    assert review_pr.main([URL, "--on-host", "--dry-run"]) == 1
    assert "--include-untrusted to review it anyway" in capsys.readouterr().err

    # A trusted PR keeps the comments of trusted bots, and leaves out other bots' and untrusted people's, with warnings.
    comments = [
        {"body": "trusted comment", "user": {"login": "alice"}, "created_at": "2026-01-01", **OWNER},
        {
            "body": "bot coverage comment",
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "created_at": "2026-01-01",
            "author_association": "NONE",
        },
        {
            "body": "coderabbit comment",
            "user": {"login": "coderabbitai[bot]", "type": "Bot"},
            "created_at": "2026-01-01",
            "author_association": "NONE",
        },
        {
            "body": "other bot comment",
            "user": {"login": "other-bot[bot]", "type": "Bot"},
            "created_at": "2026-01-01",
            "author_association": "NONE",
        },
        {
            "body": "untrusted comment",
            "user": {"login": "mallory"},
            "created_at": "2026-01-01",
            "author_association": "NONE",
        },
    ]
    reviews = [
        {
            "body": "coderabbit review summary",
            "state": "COMMENTED",
            "user": {"login": "coderabbitai[bot]", "type": "Bot"},
            "author_association": "NONE",
        },
        {
            "body": "ghas review summary",
            "state": "COMMENTED",
            "user": {"login": "github-advanced-security[bot]", "type": "Bot"},
            "author_association": "NONE",
        },
        {
            "body": "cubic review summary",
            "state": "COMMENTED",
            "user": {"login": "cubic-dev-ai[bot]", "type": "Bot"},
            "author_association": "NONE",
        },
        {
            "body": "other bot review summary",
            "state": "COMMENTED",
            "user": {"login": "other-bot[bot]", "type": "Bot"},
            "author_association": "NONE",
        },
        {"body": "untrusted review", "state": "COMMENTED", "user": {"login": "mallory"}, "author_association": "NONE"},
    ]
    inline = [
        {
            "body": "coderabbit inline suggestion",
            "path": "app.py",
            "line": 2,
            "user": {"login": "coderabbitai[bot]", "type": "Bot"},
            "author_association": "NONE",
        },
        {
            "body": "ghas inline alert",
            "path": "app.py",
            "line": 2,
            "user": {"login": "github-advanced-security[bot]", "type": "Bot"},
            "author_association": "NONE",
        },
        {
            "body": "cubic inline suggestion",
            "path": "app.py",
            "line": 2,
            "user": {"login": "cubic-dev-ai[bot]", "type": "Bot"},
            "author_association": "NONE",
        },
        {
            "body": "other bot inline suggestion",
            "path": "app.py",
            "line": 2,
            "user": {"login": "other-bot[bot]", "type": "Bot"},
            "author_association": "NONE",
        },
        {
            "body": "untrusted inline",
            "path": "app.py",
            "line": 1,
            "user": {"login": "mallory"},
            "author_association": "NONE",
        },
    ]
    monkeypatch.setattr(
        pr_conversation,
        "fetch_open_pr",
        lambda repo, num, tok: (_pr(head_sha=pr_head_sha, base_sha=merge_base_sha), comments, reviews, inline),
    )
    linked = [
        pr_conversation.LinkedIssue(
            "o/r",
            {
                "number": 42,
                "title": "Linked bug",
                "html_url": "https://github.com/o/r/issues/42",
                "user": {"login": "alice"},
                "state": "open",
                "body": "Linked issue details.",
                **OWNER,
            },
            [
                {
                    "body": "bot plan on issue",
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                    "created_at": "2026-01-01",
                    "author_association": "NONE",
                },
                {
                    "body": "untrusted issue comment",
                    "user": {"login": "mallory"},
                    "created_at": "2026-01-01",
                    "author_association": "NONE",
                },
            ],
        ),
        pr_conversation.LinkedIssue(
            "o/r",
            {
                "number": 99,
                "title": "Untrusted issue",
                "html_url": "https://github.com/o/r/issues/99",
                "user": {"login": "mallory"},
                "state": "open",
                "body": "Untrusted issue body.",
                "author_association": "NONE",
            },
            [],
        ),
    ]
    monkeypatch.setattr(pr_conversation, "fetch_closing_issues", lambda repo, num, tok, **kw: linked)
    prompts: list[str] = []

    def fake_agy(repo_dir: Path, prompt: str, **kw: Any) -> agent_harness.AgentRun:
        prompts.append(prompt)
        return agent_harness.AgentRun("BEGIN-PR-REVIEW\n## Review\nEND-PR-REVIEW", None)

    monkeypatch.setattr(issue_agent, "run_agent_result", fake_agy)
    assert review_pr.main([URL, "--on-host", "--dry-run"]) == 0
    captured = capsys.readouterr()
    assert "Warning: skipping comment by @mallory because the author is untrusted." in captured.err
    assert "Warning: skipping comment by @other-bot[bot] because the author is untrusted." in captured.err
    assert "Warning: skipping review by @mallory because the author is untrusted." in captured.err
    assert "Warning: skipping review by @other-bot[bot] because the author is untrusted." in captured.err
    assert "Warning: skipping review comment by @mallory because the author is untrusted." in captured.err
    assert "Warning: skipping review comment by @other-bot[bot] because the author is untrusted." in captured.err
    assert "Warning: skipping linked issue #42 comment by @mallory because the author is untrusted." in captured.err
    assert "Warning: skipping linked issue #99 by @mallory because the author is untrusted." in captured.err
    for default_bot in pr_conversation.DEFAULT_TRUSTED_BOTS:
        assert f"@{default_bot}" not in captured.err
    assert "trusted comment" in prompts[0]
    assert "bot coverage comment" in prompts[0]
    assert "coderabbit comment" in prompts[0]
    assert "coderabbit review summary" in prompts[0]
    assert "ghas review summary" in prompts[0]
    assert "cubic review summary" in prompts[0]
    assert "coderabbit inline suggestion" in prompts[0]
    assert "ghas inline alert" in prompts[0]
    assert "cubic inline suggestion" in prompts[0]
    assert "other bot comment" not in prompts[0]
    assert "other bot review summary" not in prompts[0]
    assert "other bot inline suggestion" not in prompts[0]
    assert "Linked issue details." in prompts[0]
    assert "bot plan on issue" in prompts[0]
    assert "untrusted comment" not in prompts[0]
    assert "untrusted review" not in prompts[0]
    assert "untrusted inline" not in prompts[0]
    assert "untrusted issue comment" not in prompts[0]
    assert "Untrusted issue body." not in prompts[0]

    # An explicit [tool.repoutils.agy] trusted-bots on the default branch overrides the defaults.
    prompts.clear()

    def override_trusted_bots(
        repo: str, tok: str, *, default: Sequence[str] = agent_trust.DEFAULT_TRUSTED_BOTS
    ) -> tuple[str, ...]:
        assert tuple(default) == pr_conversation.DEFAULT_TRUSTED_BOTS
        return ("other-bot[bot]",)

    monkeypatch.setattr(agent_trust, "repo_trusted_bots", override_trusted_bots)
    assert review_pr.main([URL, "--on-host", "--dry-run"]) == 0
    assert "other bot comment" in prompts[0]
    assert "other bot review summary" in prompts[0]
    assert "other bot inline suggestion" in prompts[0]
    assert "bot coverage comment" not in prompts[0]
    assert "coderabbit comment" not in prompts[0]
    assert "coderabbit review summary" not in prompts[0]
    assert "ghas review summary" not in prompts[0]
    assert "cubic review summary" not in prompts[0]
    capsys.readouterr()

    # With --include-untrusted (which needs --isolate), all are included with no warnings.
    prompts.clear()
    monkeypatch.setattr(agy_agent, "ensure_sandbox_volume", lambda **kw: None)
    # The pull request's own [tool.repoutils.agy] memory isn't read.
    monkeypatch.setattr(agy_sandbox, "memory", lambda *a: (_ for _ in ()).throw(AssertionError("read the PR's config")))
    seen: list[dict[str, Any]] = []

    def isolated_agy(repo_dir: Path, prompt: str, **kw: Any) -> agent_harness.AgentRun:
        seen.append(kw)
        return fake_agy(repo_dir, prompt, **kw)

    monkeypatch.setattr(issue_agent, "run_agent_result", isolated_agy)
    assert review_pr.main([URL, "--isolate", "--no-setup", "--dry-run", "--include-untrusted"]) == 0
    assert seen[0]["memory"] == agy_sandbox.DEFAULT_MEMORY
    assert seen[0]["trusted_config"] is False
    assert seen[0]["setup"] == []
    assert "Warning: skipping" not in capsys.readouterr().err
    assert "untrusted comment" in prompts[0]
    assert "untrusted review" in prompts[0]
    assert "untrusted inline" in prompts[0]
    assert "untrusted issue comment" in prompts[0]
    assert "Untrusted issue body." in prompts[0]

    args = [URL, "--harness", "codex", "--isolate", "--dry-run", "--include-untrusted"]
    assert review_pr.main(args) == 1
    assert "needs --no-setup or --setup" in capsys.readouterr().err
    assert review_pr.main([*args, "--no-setup"]) == 0
    assert seen[-1]["harness"] == "codex"
    assert seen[-1]["isolate"] and seen[-1]["read_only"]
    assert seen[-1]["setup"] == []
    assert "can't write files" not in prompts[-1]


def test_skip_if_current_skips_clone_and_agy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    marker = pr_review_comment.review_marker()
    existing = {
        "body": pr_review_comment.format_review_comment(marker, SHA_A, "## Done", context=CONTEXT),
        "updated_at": "2026-01-02T10:00:00Z",
        **OWNER,
    }
    monkeypatch.setattr(
        pr_conversation, "fetch_open_pr", lambda repo, num, tok: (_pr(head_sha=SHA_A), [existing], [], [])
    )
    monkeypatch.setattr(pr_conversation, "fetch_closing_issues", lambda repo, num, tok, **kw: [])
    monkeypatch.setattr(pr_conversation, "fetch_pr_last_edited_at", lambda repo, num, tok: None)
    monkeypatch.setattr(
        issue_agent, "run_cmd", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not clone"))
    )
    monkeypatch.setattr(
        issue_agent,
        "run_agent_result",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not run agy")),
    )
    assert review_pr.main([URL, "--on-host", "--skip-if-current"]) == 0
    assert f"Skipping: o/r#7 already has a current review for {SHA_A[:12]}." in capsys.readouterr().out


def test_skip_if_current_reruns_on_newer_default_trusted_bot_review(
    origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, pr_head_sha, merge_base_sha = origin
    marker = pr_review_comment.review_marker()
    existing = {
        "body": pr_review_comment.format_review_comment(marker, pr_head_sha, "## Done", context=CONTEXT),
        "updated_at": "2026-01-02T10:00:00Z",
        **OWNER,
    }
    newer_bot_review = {
        "body": "Security finding.",
        "state": "COMMENTED",
        "submitted_at": "2026-01-02T11:00:00Z",
        "user": {"login": "github-advanced-security[bot]", "type": "Bot"},
        "author_association": "NONE",
    }
    monkeypatch.setattr(
        pr_conversation,
        "fetch_open_pr",
        lambda repo, num, tok: (
            _pr(head_sha=pr_head_sha, base_sha=merge_base_sha),
            [existing],
            [newer_bot_review],
            [],
        ),
    )
    monkeypatch.setattr(pr_conversation, "fetch_pr_last_edited_at", lambda repo, num, tok: None)
    prompts: list[str] = []

    def fake_agy(repo_dir: Path, prompt: str, **kw: Any) -> agent_harness.AgentRun:
        prompts.append(prompt)
        return agent_harness.AgentRun("BEGIN-PR-REVIEW\n## Updated review\nEND-PR-REVIEW", None)

    monkeypatch.setattr(issue_agent, "run_agent_result", fake_agy)
    assert review_pr.main([URL, "--on-host", "--dry-run", "--skip-if-current"]) == 0
    captured = capsys.readouterr()
    assert "newer review submitted after the review" in captured.err
    assert "## Updated review" in captured.out
    assert "Security finding." in prompts[0]


def test_update_only_skips_when_no_earlier_comment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setattr(pr_conversation, "fetch_open_pr", lambda repo, num, tok: (_pr(), [], [], []))
    monkeypatch.setattr(pr_conversation, "fetch_closing_issues", lambda repo, num, tok, **kw: [])
    monkeypatch.setattr(github_comments, "comment_author", lambda author, tok: "alice")
    monkeypatch.setattr(
        issue_agent, "run_cmd", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not clone"))
    )
    monkeypatch.setattr(
        issue_agent,
        "run_agent_result",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not run agy")),
    )
    assert review_pr.main([URL, "--on-host", "--post-mode", "update-only"]) == 0
    assert "Not posting: o/r#7 has no earlier comment to update." in capsys.readouterr().out


def test_replace_resolves_author_before_cloning(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setattr(pr_conversation, "fetch_open_pr", lambda repo, num, tok: (_pr(), [], [], []))
    monkeypatch.setattr(pr_conversation, "fetch_closing_issues", lambda repo, num, tok, **kw: [])
    monkeypatch.setattr(
        github_comments, "comment_author", lambda author, tok: (_ for _ in ()).throw(RuntimeError("no /user"))
    )
    monkeypatch.setattr(
        issue_agent, "run_cmd", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not clone"))
    )
    assert review_pr.main([URL, "--on-host", "--post-mode", "replace"]) == 1
    assert "no /user" in capsys.readouterr().err


def test_main_isolated_and_posts_hide_previous(
    origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, pr_head_sha, merge_base_sha = origin
    monkeypatch.setattr(review_pr, "read_time", lambda: READ_AT)
    volumes: list[Any] = []
    monkeypatch.setattr(agy_agent, "ensure_sandbox_volume", lambda **kw: volumes.append(kw["msb_cmd"]))
    calls: list[dict[str, Any]] = []

    def fake_agy(repo_dir: Path, prompt: str, **kw: Any) -> agent_harness.AgentRun:
        calls.append({"repo_dir": repo_dir, "prompt": prompt, **kw})
        assert _git(repo_dir, "rev-parse", "HEAD") == pr_head_sha
        assert (repo_dir / "app.py").read_text() == "x = 2\n"
        response = (
            "Thinking...\n"
            "BEGIN-PR-REVIEW\n"
            f"## Review\n\nCheck [app.py](file://{agy_sandbox.GUEST_REPO_DIR}/app.py#L1).\n"
            "END-PR-REVIEW\n"
        )
        return agent_harness.AgentRun(response, agent_harness.AgentModel("gemini-x-high", "Gemini X (High)"))

    monkeypatch.setattr(issue_agent, "run_agent_result", fake_agy)
    posted: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def fake_post(*args: Any, **kwargs: Any) -> int:
        posted.append((args, kwargs))
        return 2

    monkeypatch.setattr(github_comments, "post_marked_comment", fake_post)

    assert (
        review_pr.main([URL, "--isolate", "--memory", "8G", "--microsandbox-version", "0.7.14", "--effort", "high"])
        == 0
    )
    out = capsys.readouterr().out
    assert out == "Posted review to o/r#7, and hid 2 earlier comment(s).\n"
    assert volumes == [MSB_0_7_14]
    assert calls[0]["isolate"] is True
    assert calls[0]["read_only"] is True
    assert calls[0]["dangerously_skip_permissions"] is True
    assert calls[0]["name_prefix"] == "review-pr"
    assert calls[0]["effort"] == "high"
    assert calls[0]["memory"] == "8G"
    assert calls[0]["msb_cmd"] == MSB_0_7_14
    assert calls[0]["ask_model"] is True
    assert calls[0]["setup"] == ["uv tool install rust-just==1.58.0", "uv sync --locked --group dev"]
    assert f"git diff {merge_base_sha}..HEAD" in calls[0]["prompt"]
    assert "locked environment is installed and on `PATH`" in calls[0]["prompt"]
    assert "mounted read-only" in calls[0]["prompt"]
    # Temporary directory cleaned up after run.
    assert not calls[0]["repo_dir"].parent.exists()

    marker = pr_review_comment.review_marker()
    expected_body = (
        f"{marker}\n<!-- repoutils-review-commit: {pr_head_sha} -->\n"
        f"<!-- repoutils-review-context: base=main read={READ_AT} untrusted=no -->\n## Review\n\nCheck `app.py#L1`.\n\n"
        "---\n_Generated by AI: Antigravity (`agy`) with Gemini X (High) (`gemini-x-high`), "
        "run by `repoutils review-pr`._\n"
    )
    assert posted[0][0] == ("o/r", 7, marker, expected_body, "tok")
    assert posted[0][1] == {"mode": "hide-previous", "author": None}


def test_main_on_host_dry_run_rewrites_host_links_and_cleans_up_on_error(
    origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_agy(repo_dir: Path, prompt: str, **kw: Any) -> agent_harness.AgentRun:
        calls.append({"repo_dir": repo_dir, "prompt": prompt, **kw})
        return agent_harness.AgentRun(
            f"BEGIN-PR-REVIEW\nLook at [app.py](file://{repo_dir}/app.py).\nEND-PR-REVIEW", None
        )

    monkeypatch.setattr(issue_agent, "run_agent_result", fake_agy)
    monkeypatch.setattr(
        github_comments,
        "post_marked_comment",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not post")),
    )
    assert review_pr.main([URL, "--on-host", "--dry-run", "--agy-cmd", "my agy", "--sandbox"]) == 0
    assert capsys.readouterr().out == "Look at `app.py`.\n"
    assert calls[0]["agy_cmd"] == ["my", "agy"]
    assert calls[0]["sandbox"] is True
    assert calls[0]["dangerously_skip_permissions"] is False
    assert calls[0]["read_only"] is True
    # A dry run prints no footer, so it doesn't ask agy for its model.
    assert calls[0]["ask_model"] is False
    assert "locked environment is installed and on `PATH`" not in calls[0]["prompt"]
    assert not calls[0]["repo_dir"].parent.exists()

    # On failure, temp dir is still cleaned up.
    failed_dirs: list[Path] = []

    def fail_agy(repo_dir: Path, prompt: str, **kw: Any) -> agent_harness.AgentRun:
        failed_dirs.append(repo_dir)
        raise RuntimeError("boom")

    monkeypatch.setattr(issue_agent, "run_agent_result", fail_agy)
    assert review_pr.main([URL, "--on-host"]) == 1
    assert "boom" in capsys.readouterr().err
    assert not failed_dirs[0].parent.exists()

    # An empty review isn't posted.
    monkeypatch.setattr(
        issue_agent,
        "run_agent_result",
        lambda *a, **kw: agent_harness.AgentRun("BEGIN-PR-REVIEW\nEND-PR-REVIEW", None),
    )
    assert review_pr.main([URL, "--on-host"]) == 1
    assert "agy's review of o/r#7 is empty." in capsys.readouterr().err


@pytest.mark.parametrize(
    ("mode", "hidden", "out"),
    [
        ("keep-previous", 0, "Posted review to o/r#7."),
        ("replace", 0, "Posted review to o/r#7."),
        ("update-only", None, "Not posting: o/r#7 has no earlier comment to update."),
    ],
)
def test_main_reports_post_modes(
    origin: tuple[Path, str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    hidden: int | None,
    out: str,
) -> None:
    _, pr_head_sha, merge_base_sha = origin
    marker = pr_review_comment.review_marker()
    earlier = [{"body": f"{marker}\nold", "user": {"login": "alice"}, "author_association": "NONE"}]
    monkeypatch.setattr(
        pr_conversation,
        "fetch_open_pr",
        lambda repo, num, tok: (_pr(head_sha=pr_head_sha, base_sha=merge_base_sha), earlier, [], []),
    )
    monkeypatch.setattr(github_comments, "comment_author", lambda author, tok: "alice")
    monkeypatch.setattr(
        issue_agent,
        "run_agent_result",
        lambda *a, **kw: agent_harness.AgentRun("BEGIN-PR-REVIEW\n## Review\nEND-PR-REVIEW", None),
    )
    posts: list[dict[str, Any]] = []

    def fake_post(*a: Any, **kw: Any) -> int | None:
        posts.append(kw)
        return hidden

    monkeypatch.setattr(github_comments, "post_marked_comment", fake_post)
    assert review_pr.main([URL, "--on-host", "--post-mode", mode]) == 0
    assert capsys.readouterr().out.strip() == out
    # Only replace and update-only look for the author's earlier comment.
    assert posts == [{"mode": mode, "author": None if mode == "keep-previous" else "alice"}]


def test_checkout_pr_falls_back_when_merge_base_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_run_cmd(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{SHA_A}\n", stderr="")
        if cmd[:2] == ["git", "merge-base"]:
            raise RuntimeError("no common ancestor")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(issue_agent, "run_cmd", fake_run_cmd)
    head_sha, merge_base = review_pr._checkout_pr("o/r", 7, _pr(head_sha=SHA_A, base_sha=SHA_B), tmp_path / "repo")
    assert head_sha == SHA_A
    assert merge_base == SHA_B
    err = capsys.readouterr().err
    assert (
        f"found no merge base of origin/main and {SHA_A[:12]}, so diffing against the base commit {SHA_B[:12]}." in err
    )
    assert "moved" not in err

    # The head GitHub gave may have moved by the time it is fetched: the fetched one is reviewed.
    head_sha, _ = review_pr._checkout_pr("o/r", 7, _pr(head_sha=SHA_B, base_sha=SHA_B), tmp_path / "repo")
    assert head_sha == SHA_A
    assert f"o/r#7's head moved from {SHA_B[:12]} to {SHA_A[:12]} since it was read" in capsys.readouterr().err

    # With --expect-head, a fetched head other than the expected one is refused.
    assert review_pr._checkout_pr("o/r", 7, _pr(), tmp_path / "repo", SHA_A)[0] == SHA_A
    with pytest.raises(RuntimeError, match=f"o/r#7's head is {SHA_A}, not the --expect-head {SHA_B}"):
        review_pr._checkout_pr("o/r", 7, _pr(head_sha=SHA_B), tmp_path / "repo", SHA_B)


def test_main_refuses_an_unexpected_head_before_cloning(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setattr(pr_conversation, "fetch_open_pr", lambda repo, num, tok: (_pr(head_sha=SHA_A), [], [], []))
    monkeypatch.setattr(
        review_pr, "_checkout_pr", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not clone"))
    )
    assert review_pr.main([URL, "--on-host", "--expect-head", SHA_B]) == 1
    assert f"o/r#7's head is {SHA_A}, not the --expect-head {SHA_B}." in capsys.readouterr().err


def test_skip_if_current_reviews_again_when_the_review_is_stale(
    origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, pr_head_sha, merge_base_sha = origin
    marker = pr_review_comment.review_marker()
    stale = {
        "body": pr_review_comment.format_review_comment(marker, SHA_A, "## Old", context=CONTEXT),
        "updated_at": "2026-01-02",
        **OWNER,
    }
    monkeypatch.setattr(
        pr_conversation,
        "fetch_open_pr",
        lambda repo, num, tok: (_pr(head_sha=pr_head_sha, base_sha=merge_base_sha), [stale], [], []),
    )
    monkeypatch.setattr(pr_conversation, "fetch_pr_last_edited_at", lambda repo, num, tok: None)
    monkeypatch.setattr(
        issue_agent,
        "run_agent_result",
        lambda *a, **kw: agent_harness.AgentRun("BEGIN-PR-REVIEW\n## New\nEND-PR-REVIEW", None),
    )
    assert review_pr.main([URL, "--on-host", "--skip-if-current", "--dry-run"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "## New\n"
    assert f"Reviewing o/r#7: pull request head moved from {SHA_A[:12]} to {pr_head_sha[:12]}." in captured.err


def test_read_time_is_utc_to_the_second(monkeypatch: pytest.MonkeyPatch) -> None:
    class FixedClock(datetime):
        @override
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            assert tz is UTC
            return cls(2026, 1, 2, 3, 4, 5, 999999, tzinfo=UTC)

    monkeypatch.setattr(review_pr, "datetime", FixedClock)
    assert review_pr.read_time() == "2026-01-02T03:04:05Z"


@pytest.mark.parametrize("fail", [True, False])
def test_codex_review_publication(origin: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch, fail: bool) -> None:
    _, head, base = origin
    monkeypatch.setattr(pr_conversation, "fetch_open_pr", lambda *a: (_pr(head_sha=head, base_sha=base), [], [], []))

    def run(*args: Any, **kwargs: Any) -> str:
        assert kwargs["read_only"]
        if fail:
            raise RuntimeError("Codex turn failed")
        return "BEGIN-PR-REVIEW\nReview text\nEND-PR-REVIEW"

    monkeypatch.setattr(codex_agent, "run", run)
    posts: list[str] = []

    def post(*args: Any, **kwargs: Any) -> int:
        posts.append(args[3])
        return 0

    monkeypatch.setattr(github_comments, "post_marked_comment", post)
    status = review_pr.main([URL, "--on-host", "--harness", "codex", "--post-mode", "keep-previous"])
    if fail:
        assert status == 1
        assert not posts
    else:
        assert status == 0
        assert len(posts) == 1
        assert "Review text" in posts[0]
        assert "Codex (`codex`)" in posts[0]
