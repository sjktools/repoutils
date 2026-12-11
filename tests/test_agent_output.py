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
