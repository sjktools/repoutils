"""Tests for repoutils.pr_conversation."""

from typing import Any

import pytest

from repoutils import (
    github,
    pr_conversation,
    pr_review_comment,
)

OWNER = {"author_association": "OWNER"}


SHA_A = "a" * 40


SHA_B = "b" * 40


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


def test_fetch_open_pr_success_and_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "request", lambda method, url, tok: _pr(state="open"))
    monkeypatch.setattr(github, "issue_comments", lambda repo, num, tok: [{"id": 1}])
    monkeypatch.setattr(github, "pull_request_reviews", lambda repo, num, tok: [{"id": 2}])
    monkeypatch.setattr(github, "pull_request_review_comments", lambda repo, num, tok: [{"id": 3}])

    pr, comments, reviews, review_comments = pr_conversation.fetch_open_pr("o/r", 7, "tok")
    assert pr["number"] == 7
    assert comments == [{"id": 1}]
    assert reviews == [{"id": 2}]
    assert review_comments == [{"id": 3}]

    monkeypatch.setattr(github, "request", lambda method, url, tok: _pr(state="closed"))
    with pytest.raises(RuntimeError, match="not open"):
        pr_conversation.fetch_open_pr("o/r", 7, "tok")


def test_fetch_pr_last_edited_at(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        github,
        "graphql",
        lambda query, variables, tok: {"repository": {"pullRequest": {"lastEditedAt": "2026-01-02T03:04:05Z"}}},
    )
    assert pr_conversation.fetch_pr_last_edited_at("o/r", 7, "tok") == "2026-01-02T03:04:05Z"

    monkeypatch.setattr(github, "graphql", lambda query, variables, tok: {"repository": {"pullRequest": {}}})
    assert pr_conversation.fetch_pr_last_edited_at("o/r", 7, "tok") is None


def test_fetch_closing_issues_paginates_and_deduplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    cursors: list[str | None] = []

    def fake_graphql(query: str, variables: dict[str, Any], tok: str) -> dict[str, Any]:
        assert tok == "tok"
        cursors.append(variables["cursor"])
        if variables["cursor"] is None:
            return {
                "repository": {
                    "pullRequest": {
                        "closingIssuesReferences": {
                            "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                            "nodes": [
                                None,
                                {"number": True, "repository": {"nameWithOwner": "o/r"}},
                                {
                                    "number": 42,
                                    "lastEditedAt": "2026-01-05T00:00:00Z",
                                    "repository": {"nameWithOwner": "o/r"},
                                },
                            ],
                        }
                    }
                }
            }
        return {
            "repository": {
                "pullRequest": {
                    "closingIssuesReferences": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {"number": 42, "repository": {"nameWithOwner": "o/r"}},
                            {"number": 9, "repository": {"nameWithOwner": "o/other"}},
                        ],
                    }
                }
            }
        }

    def fake_request(method: str, url: str, tok: str) -> dict[str, Any]:
        assert method == "GET"
        if url.endswith("/repos/o/r/issues/42"):
            return {"number": 42, "title": "Main issue", "body": "Fix bug", "state": "open", **OWNER}
        if url.endswith("/repos/o/other/issues/9"):
            return {"number": 9, "title": "Cross-repo", "body": "Other", "state": "closed", **OWNER}
        raise AssertionError(url)

    monkeypatch.setattr(github, "graphql", fake_graphql)
    monkeypatch.setattr(github, "request", fake_request)
    monkeypatch.setattr(github, "issue_comments", lambda repo, num, tok: [{"body": f"comment on {repo}#{num}"}])

    linked = pr_conversation.fetch_closing_issues("o/r", 7, "tok")
    assert cursors == [None, "c1"]
    assert [(item.repo, item.issue["number"], item.comments, item.last_edited_at) for item in linked] == [
        ("o/r", 42, [{"body": "comment on o/r#42"}], "2026-01-05T00:00:00Z"),
        ("o/other", 9, [{"body": "comment on o/other#9"}], None),
    ]


def test_filter_linked_issues(capsys: pytest.CaptureFixture[str]) -> None:
    trusted_issue = pr_conversation.LinkedIssue(
        "o/r",
        {"number": 42, "title": "T", "user": {"login": "alice"}, **OWNER},
        [
            {"body": "owner note", "user": {"login": "alice"}, **OWNER},
            {"body": "bot plan", "user": {"login": "github-actions[bot]", "type": "Bot"}, "author_association": "NONE"},
            {"body": "untrusted note", "user": {"login": "eve"}, "author_association": "NONE"},
        ],
    )
    untrusted_issue = pr_conversation.LinkedIssue(
        "o/r",
        {"number": 8, "title": "U", "user": {"login": "mallory"}, "author_association": "NONE"},
        [{"body": "ignored", "user": {"login": "alice"}, **OWNER}],
    )
    # An owner of another repository is no one this repository trusts.
    other_repo_issue = pr_conversation.LinkedIssue(
        "o/other",
        {"number": 9, "title": "X", "user": {"login": "olga"}, **OWNER},
        [{"body": "ignored", "user": {"login": "olga"}, **OWNER}],
    )
    issues = [trusted_issue, untrusted_issue, other_repo_issue]

    kept = pr_conversation.filter_linked_issues(issues, pr_repo="O/R", include_untrusted=False)
    assert len(kept) == 1
    assert kept[0].repo == "o/r"
    assert [c["body"] for c in kept[0].comments] == ["owner note", "bot plan"]
    err = capsys.readouterr().err
    assert "Warning: skipping linked issue #42 comment by @eve because the author is untrusted." in err
    assert "Warning: skipping linked issue #8 by @mallory because the author is untrusted." in err
    assert "Warning: skipping linked issue o/other#9 because it is in another repository." in err

    kept = pr_conversation.filter_linked_issues(
        [trusted_issue], pr_repo="o/r", include_untrusted=False, trusted_bots=["other[bot]"]
    )
    assert [c["body"] for c in kept[0].comments] == ["owner note"]
    capsys.readouterr()

    kept_all = pr_conversation.filter_linked_issues(issues, pr_repo="o/r", include_untrusted=True)
    assert kept_all == issues
    assert capsys.readouterr().err == ""


def test_format_pr_context_includes_sections_and_skips_marker() -> None:
    marker = pr_review_comment.review_marker()
    pr = _pr(body="", draft=True)
    pr["user"] = None
    comments: list[dict[str, Any]] = [
        {"body": f"{marker}\nold review", "user": {"login": "bot"}, "created_at": "2026-01-01"},
        {"body": "Please check edge cases.", "user": None, "created_at": "2026-01-02"},
    ]
    reviews: list[dict[str, Any]] = [
        {"body": "", "state": "COMMENTED", "user": {"login": "bob"}, "submitted_at": "2026-01-02"},
        {"body": "Mostly good.", "state": "CHANGES_REQUESTED", "user": {"login": "bob"}, "submitted_at": "2026-01-03"},
    ]
    inline: list[dict[str, Any]] = [
        {
            "body": "Use a helper here.",
            "user": {"login": "carol"},
            "path": "src/app.py",
            "line": 42,
            "created_at": "2026-01-03",
        },
        {
            "body": "Old line note.",
            "user": None,
            "path": "src/old.py",
            "line": None,
            "original_line": 10,
            "created_at": "2026-01-03",
        },
        {
            "body": "File-level note.",
            "user": {"login": "dan"},
            "path": "README.md",
            "line": None,
            "original_line": None,
            "created_at": "2026-01-03",
        },
    ]

    text = pr_conversation.format_pr_context(
        pr, comments, reviews, inline, head_sha=SHA_B, merge_base=SHA_B, marker=marker
    )
    assert "# Pull Request #7: Improve widget" in text
    assert "Author: @unknown" in text
    assert "Draft: yes" in text
    assert f"Merge base: {SHA_B}" in text
    assert "_No description provided._" in text
    assert "old review" not in text
    assert "### Comment 1 by @unknown (2026-01-02)" in text
    assert "Please check edge cases." in text
    assert "### Review 1 by @bob (CHANGES_REQUESTED, 2026-01-03)" in text
    assert "Mostly good." in text
    assert "### Inline Comment 1 by @carol on `src/app.py` (line 42, 2026-01-03)" in text
    assert "### Inline Comment 2 by @unknown on `src/old.py` (line 10, 2026-01-03)" in text
    assert "### Inline Comment 3 by @dan on `README.md` (2026-01-03)" in text
    assert "## Linked Issues" not in text

    linked = [
        pr_conversation.LinkedIssue(
            "o/r",
            {
                "number": 42,
                "title": "Widget crashes",
                "html_url": "https://github.com/o/r/issues/42",
                "user": {"login": "alice"},
                "state": "open",
                "body": "Steps to reproduce.",
            },
            [{"body": "Confirmed.", "user": {"login": "bob"}, "created_at": "2026-01-01"}],
        ),
        pr_conversation.LinkedIssue(
            "o/other",
            {
                "number": 9,
                "title": "Upstream issue",
                "html_url": "https://github.com/o/other/issues/9",
                "user": {"login": "carol"},
                "state": "closed",
                "body": "",
            },
            [],
        ),
    ]
    with_linked = pr_conversation.format_pr_context(
        pr, [], [], [], head_sha=SHA_A, merge_base=SHA_B, marker=marker, linked_issues=linked, pr_repo="o/r"
    )
    # The head is the commit that was checked out, which may be newer than the one the API gave.
    assert f"Head: fork:feature ({SHA_A})" in with_linked
    assert "## Linked Issues" in with_linked
    assert "### Issue #42: Widget crashes" in with_linked
    assert "Steps to reproduce." in with_linked
    assert "##### Comment 1 by @bob (2026-01-01)" in with_linked
    assert "Confirmed." in with_linked
    assert "### Issue o/other#9: Upstream issue" in with_linked
    assert "State: closed" in with_linked


def test_fetch_open_pr_leaves_out_pending_reviews(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "request", lambda method, url, tok: _pr())
    monkeypatch.setattr(github, "issue_comments", lambda repo, num, tok: [])
    submitted = {"id": 1, "state": "COMMENTED", "body": "done"}
    pending = {"id": 2, "state": "PENDING", "body": "draft", "submitted_at": None}
    monkeypatch.setattr(github, "pull_request_reviews", lambda repo, num, tok: [submitted, pending])
    monkeypatch.setattr(github, "pull_request_review_comments", lambda repo, num, tok: [])
    assert pr_conversation.fetch_open_pr("o/r", 7, "tok")[2] == [submitted]


def test_fetch_closing_issues_can_skip_other_repositories(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    nodes = [
        {"number": 42, "repository": {"nameWithOwner": "O/R"}},
        {"number": 9, "repository": {"nameWithOwner": "o/other"}},
    ]
    page = {"pageInfo": {"hasNextPage": False}, "nodes": nodes}
    monkeypatch.setattr(
        github, "graphql", lambda q, v, tok: {"repository": {"pullRequest": {"closingIssuesReferences": page}}}
    )
    urls: list[str] = []

    def fake_request(method: str, url: str, tok: str) -> dict[str, Any]:
        urls.append(url)
        return {"number": int(url.rsplit("/", 1)[1])}

    monkeypatch.setattr(github, "request", fake_request)
    monkeypatch.setattr(github, "issue_comments", lambda repo, num, tok: [])
    linked = pr_conversation.fetch_closing_issues("o/r", 7, "tok", other_repos=False)
    assert [item.repo for item in linked] == ["O/R"]
    assert urls == [f"{github.API_URL}/repos/O/R/issues/42"]
    assert "skipping linked issue o/other#9 because it is in another repository" in capsys.readouterr().err
