"""Tests for repoutils.agent_output."""

from pathlib import Path

import pytest

from repoutils import agent_output


def test_extract_delimited_section_extracts_between_markers(capsys: pytest.CaptureFixture[str]) -> None:
    text = "Checking files...\nBEGIN-SECTION\n## Review\n\nLooks good.\nEND-SECTION\nDone.\n"
    assert (
        agent_output.extract_delimited_section(text, "BEGIN-SECTION", "END-SECTION", target_label="review")
        == "## Review\n\nLooks good."
    )
    assert capsys.readouterr().err == ""


def test_extract_delimited_section_ignores_markers_inside_fences(capsys: pytest.CaptureFixture[str]) -> None:
    text = (
        "```markdown\n"
        "BEGIN-SECTION\n"
        "example\n"
        "END-SECTION\n"
        "```\n"
        "BEGIN-SECTION\n"
        "Real body\n"
        "```python\n"
        "END-SECTION\n"
        "```\n"
        "Still body\n"
        "END-SECTION\n"
    )
    assert (
        agent_output.extract_delimited_section(text, "BEGIN-SECTION", "END-SECTION", target_label="review")
        == "Real body\n```python\nEND-SECTION\n```\nStill body"
    )
    assert capsys.readouterr().err == ""


def test_extract_delimited_section_falls_back_when_unclosed_fence_hides_markers() -> None:
    text = "```text\nunclosed\nBEGIN-SECTION\nRecovered\nEND-SECTION\n"
    assert (
        agent_output.extract_delimited_section(text, "BEGIN-SECTION", "END-SECTION", target_label="review")
        == "Recovered"
    )


def test_extract_delimited_section_without_end_marker_takes_remainder() -> None:
    text = "preamble\nBEGIN-SECTION\nline 1\nline 2"
    assert (
        agent_output.extract_delimited_section(text, "BEGIN-SECTION", "END-SECTION", target_label="review")
        == "line 1\nline 2"
    )


def test_extract_delimited_section_without_start_marker_warns(capsys: pytest.CaptureFixture[str]) -> None:
    text = "plain output"
    assert (
        agent_output.extract_delimited_section(text, "BEGIN-SECTION", "END-SECTION", target_label="pull request review")
        == text
    )
    assert "no BEGIN-SECTION line, so all of it goes into the pull request review." in capsys.readouterr().err


def test_rewrite_file_links_rewrites_links_autolinks_and_bare_urls() -> None:
    work = Path("/home/agent/repo")
    text = (
        "See [app.py](file:///home/agent/repo/src/app.py#L10-L20), "
        "[the handler](file:///home/agent/repo/src/app.py), "
        "<file:///home/agent/repo/README.md>, "
        "and file:///home/agent/repo/tests/test_app.py.\n"
        "Keep `file:///home/agent/repo/in_code.py` and file:///etc/passwd.\n"
    )
    expected = (
        "See `src/app.py#L10-L20`, "
        "the handler (`src/app.py`), "
        "`README.md`, "
        "and `tests/test_app.py`.\n"
        "Keep `file:///home/agent/repo/in_code.py` and file:///etc/passwd.\n"
    )
    assert agent_output.rewrite_file_links(text, (work,)) == expected
    assert agent_output.rewrite_file_links(text, ()) == text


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
            '<a href="file:///home/agent/repo/a.py">a</a> <!-- file:///home/agent/repo/b.py --> '
            "<br/> file:///home/agent/repo/c.py",
            '<a href="file:///home/agent/repo/a.py">a</a> <!-- file:///home/agent/repo/b.py --> <br/> `c.py`',
        ),
        (
            "Compare a<b and [x](file:///home/agent/repo/x.py) when c>d, "
            "<img src='file:///home/agent/repo/y.png' alt=y data-x = z>.",
            "Compare a<b and x (`x.py`) when c>d, <img src='file:///home/agent/repo/y.png' alt=y data-x = z>.",
        ),
        (
            "[ref][1]\n\n[1]: file:///home/agent/repo/a.py\n",
            "[ref][1]\n\n[1]: file:///home/agent/repo/a.py\n",
        ),
    ],
)
def test_rewrite_file_links(text: str, expected: str) -> None:
    assert agent_output.rewrite_file_links(text, [Path("/home/agent/repo")]) == expected


def test_rewrite_file_links_work_dirs(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    text = f"Both [a.py](file://{link}/a.py) and [b.py](file://{real}/b.py)."
    assert agent_output.rewrite_file_links(text, []) == text
    assert agent_output.rewrite_file_links(text, (link, link.resolve())) == "Both `a.py` and `b.py`."
