import json
from pathlib import Path
from typing import Any

import pytest

from repoutils import config, github
from repoutils.commands import issues
from repoutils.commands.issues import Group, Violation

LABELS = """
[[tool.repoutils.labels]]
name = "type:bug"

[[tool.repoutils.labels]]
name = "type:feature"

[[tool.repoutils.labels]]
name = "size:s"

[[tool.repoutils.labels]]
name = "size:l"

[[tool.repoutils.labels]]
name = "concern:security"

[[tool.repoutils.labels]]
name = "question"
"""

CONFIG = (
    LABELS
    + """
[[tool.repoutils.label-groups]]
prefix = "type"
required = true
exclusive = true

[[tool.repoutils.label-groups]]
prefix = "size"
required = true
exclusive = true
not-on = ["parent", "Question"]

[[tool.repoutils.label-groups]]
prefix = "concern"
"""
)


def _groups(tmp_path: Path, text: str = CONFIG) -> list[Group]:
    (tmp_path / "pyproject.toml").write_text(text, encoding="utf-8")
    return issues.load_groups(tmp_path)


def _issue(
    number: int, labels: list[str], body: str | None = "Body", *, sub_issues: int = 0, title: str = "An issue"
) -> dict[str, Any]:
    return {
        "number": number,
        "title": title,
        "html_url": f"https://github.com/o/r/issues/{number}",
        "labels": [{"name": name} for name in labels],
        "body": body,
        "sub_issues_summary": {"total": sub_issues},
    }


def test_load_groups(tmp_path: Path) -> None:
    assert _groups(tmp_path) == [
        Group("type", ("type:bug", "type:feature"), required=True, exclusive=True),
        Group("size", ("size:s", "size:l"), required=True, exclusive=True, not_on=frozenset({"parent", "question"})),
        Group("concern", ("concern:security",)),
    ]


def test_this_repos_groups_load() -> None:
    groups = issues.load_groups(Path(__file__).parent.parent)
    assert [group.prefix for group in groups] == ["type", "priority", "size", "concern"]


def test_no_groups(tmp_path: Path) -> None:
    # Without groups, the labels aren't read, so a project needs neither.
    assert _groups(tmp_path, "[[tool.repoutils.labels]]\nname = ''\n") == []


@pytest.mark.parametrize(
    ("groups", "error"),
    [
        ("[tool.repoutils]\nlabel-groups = 1\n", "must be an array of tables"),
        ("[[tool.repoutils.label-groups]]\nrequired = true\n", "needs a non-empty prefix without a colon"),
        ("[[tool.repoutils.label-groups]]\nprefix = 'type:'\n", "needs a non-empty prefix without a colon"),
        ("[[tool.repoutils.label-groups]]\nprefix = 'type'\ncolor = 'x'\n", "unknown setting(s): color"),
        (
            "[[tool.repoutils.label-groups]]\nprefix = 'type'\n[[tool.repoutils.label-groups]]\nprefix = 'TYPE'\n",
            "'TYPE' is defined twice",
        ),
        ("[[tool.repoutils.label-groups]]\nprefix = 'type'\nrequired = 'yes'\n", "required must be"),
        ("[[tool.repoutils.label-groups]]\nprefix = 'type'\nnot-on = 'parent'\n", "not-on must be a list"),
        ("[[tool.repoutils.label-groups]]\nprefix = 'type'\nnot-on = ['bug']\n", "not-on names 'bug', which"),
        ("[[tool.repoutils.label-groups]]\nprefix = 'priority'\n", "has no labels"),
        ("[[tool.repoutils.label-groups]]\nprefix = 'type'\nnot-on = ['type:bug']\n", "a label of the group itself"),
    ],
)
def test_load_groups_errors(tmp_path: Path, groups: str, error: str) -> None:
    with pytest.raises(config.ConfigError) as excinfo:
        _groups(tmp_path, LABELS + groups)
    assert error in str(excinfo.value)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (None, True),
        ("", True),
        (" \n\t", True),
        ("<!-- Describe the bug -->\n\n<!--\nmore\n-->\n", True),
        ("<!-- left open", True),
        ("<!-- a --> text", False),
        ("Text", False),
    ],
)
def test_blank(body: str | None, expected: bool) -> None:
    assert issues.blank(body) is expected


GROUPS = [
    Group("type", ("type:bug", "type:feature"), required=True, exclusive=True),
    Group("size", ("size:s", "size:l"), required=True, exclusive=True, not_on=frozenset({"parent", "question"})),
    Group("concern", ("concern:security",)),
]


@pytest.mark.parametrize(
    ("issue", "expected"),
    [
        (_issue(1, ["type:bug", "size:s"]), []),
        (_issue(2, ["Type:Bug", "SIZE:S", "concern:security"]), []),
        # No labels is reported alone, with a blank body still reported too.
        (_issue(3, [], ""), [Violation("unlabelled"), Violation("blank-body")]),
        (_issue(4, ["concern:security"]), [Violation("missing", "type"), Violation("missing", "size")]),
        (
            _issue(5, ["type:bug", "type:feature", "size:s"]),
            [Violation("multiple", "type", ["type:bug", "type:feature"])],
        ),
        (
            _issue(6, ["type:bug", "size:s", "concern:other"]),
            [Violation("undefined", "concern", ["concern:other"])],
        ),
        (
            _issue(7, ["type:bug", "type:p4", "size:s"]),
            [Violation("undefined", "type", ["type:p4"]), Violation("multiple", "type", ["type:bug", "type:p4"])],
        ),
        # A parent needn't have a size: label, and mustn't have one.
        (_issue(8, ["type:feature"], sub_issues=3), []),
        (_issue(9, ["type:feature", "size:l"], sub_issues=3), [Violation("not-on", "size", ["size:l"])]),
        (_issue(10, ["type:feature", "Question"]), []),
        (
            _issue(11, ["type:feature", "question", "size:s", "size:x"]),
            [Violation("not-on", "size", ["size:s", "size:x"])],
        ),
        (_issue(12, ["type:bug", "size:l"], "<!-- template -->"), [Violation("blank-body")]),
    ],
)
def test_violations(issue: dict[str, object], expected: list[Violation]) -> None:
    assert issues.violations(issue, GROUPS) == expected


def test_violations_without_groups() -> None:
    assert issues.violations(_issue(1, ["anything"]), []) == []
    assert issues.violations(_issue(1, []), []) == [Violation("unlabelled")]


def test_violations_without_sub_issues_summary() -> None:
    issue = _issue(1, ["type:bug"])
    del issue["sub_issues_summary"]
    assert issues.violations(issue, GROUPS) == [Violation("missing", "size")]


ISSUES = [
    _issue(1, ["type:bug", "size:s"]),
    _issue(2, [], title="No [labels](https://example.com) *here*"),
    {**_issue(3, []), "pull_request": {}},
    _issue(4, ["type:bug", "type:feature", "size:l"], " "),
]


class FakeGitHub:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = items
        self.urls: list[str] = []

    def __call__(self, method: str, url: str, token: str, **kwargs: object) -> Any:
        assert (method, token) == ("GET", "tok")
        self.urls.append(url)
        prefix = (
            f"{github.API_URL}/repos/o/r/issues?state=open&sort=created&direction=asc&per_page={issues.PER_PAGE}&page="
        )
        assert url.startswith(prefix)
        page = int(url.removeprefix(prefix))
        return self.items[(page - 1) * issues.PER_PAGE : page * issues.PER_PAGE]


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, items: list[dict[str, Any]], argv: list[str], text: str = CONFIG
) -> int:
    (tmp_path / "pyproject.toml").write_text(text, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setattr(github, "request", FakeGitHub(items))
    return issues.main(["check", *argv, "--repo", "o/r"])


def test_check_markdown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(tmp_path, monkeypatch, ISSUES, []) == 1
    assert capsys.readouterr().out == (
        "- [#2](https://github.com/o/r/issues/2) No \\[labels\\]\\(https://example.com\\) \\*here\\*\n"
        "  - has no labels\n"
        "- [#4](https://github.com/o/r/issues/4) An issue\n"
        "  - has more than one `type:` label: `type:bug`, `type:feature`\n"
        "  - has a blank body\n"
        "\n"
        "2 of 3 open issue(s) in o/r break the label rules or have a blank body.\n"
    )


def test_check_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(tmp_path, monkeypatch, ISSUES[:1], []) == 0
    assert capsys.readouterr().out == "All 1 open issue(s) in o/r meet the label rules and have a body.\n"


def test_check_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(tmp_path, monkeypatch, ISSUES, ["--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out) == [
        {
            "number": 2,
            "title": "No [labels](https://example.com) *here*",
            "url": "https://github.com/o/r/issues/2",
            "violations": [{"kind": "unlabelled", "group": None, "labels": []}],
        },
        {
            "number": 4,
            "title": "An issue",
            "url": "https://github.com/o/r/issues/4",
            "violations": [
                {"kind": "multiple", "group": "type", "labels": ["type:bug", "type:feature"]},
                {"kind": "blank-body", "group": None, "labels": []},
            ],
        },
    ]


def test_check_output_exit_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "report.json"
    assert _run(tmp_path, monkeypatch, ISSUES, ["--format", "json", "--output", str(output), "--exit-zero"]) == 0
    assert capsys.readouterr().out == f"2 of 3 open issue(s) in o/r break the label rules; see {output}.\n"
    assert [report["number"] for report in json.loads(output.read_text(encoding="utf-8"))] == [2, 4]


def test_check_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    items = [_issue(n, ["type:bug", "size:s"]) for n in range(1, issues.PER_PAGE + 2)]
    assert _run(tmp_path, monkeypatch, items, []) == 0
    assert f"All {issues.PER_PAGE + 1} open issue(s)" in capsys.readouterr().out


def test_exit_zero_still_fails_on_bad_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    text = LABELS + "[[tool.repoutils.label-groups]]\nprefix = 'priority'\n"
    assert _run(tmp_path, monkeypatch, ISSUES, ["--exit-zero"], text) == 1
    assert "has no labels" in capsys.readouterr().err


def test_exit_zero_still_fails_on_github_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "pyproject.toml").write_text(CONFIG, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")

    def fail(method: str, url: str, token: str, **kwargs: object) -> Any:
        raise OSError("network down")

    monkeypatch.setattr(github, "request", fail)
    assert issues.main(["check", "--exit-zero", "--repo", "o/r"]) == 1
    assert "network down" in capsys.readouterr().err
