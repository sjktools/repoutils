import subprocess
from pathlib import Path

import pytest

from repoutils import markdown_actions


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)


def test_references_finds_prose_inline_and_fenced_code(tmp_path: Path) -> None:
    doc = tmp_path / "README.md"
    doc.write_text(
        "Use Example/Tool/.github/actions/setup@v1.2.0.\n"
        "Inline `example/tool/.github/actions/a@v1.0` and `example/tool/.github/actions/b@v2.3.4`.\n"
        "```yaml\n"
        "- uses: example/tool/.github/actions/run@v0.5.5\n"
        "```\n",
        encoding="utf-8",
    )
    found = markdown_actions.references(tmp_path, {"example/tool"})
    assert [(r.file, r.line, r.action, r.repo, r.ref, r.version) for r in found] == [
        ("README.md", 1, "Example/Tool/.github/actions/setup", "example/tool", "v1.2.0", "1.2.0"),
        ("README.md", 2, "example/tool/.github/actions/a", "example/tool", "v1.0", "1.0"),
        ("README.md", 2, "example/tool/.github/actions/b", "example/tool", "v2.3.4", "2.3.4"),
        ("README.md", 4, "example/tool/.github/actions/run", "example/tool", "v0.5.5", "0.5.5"),
    ]


def test_references_ignores_non_release_refs_placeholders_and_prefix_matches(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text(
        "placeholder: example/tool/.github/actions/a@v<version>\n"
        "branch: example/tool/.github/actions/a@main\n"
        "sha: example/tool/.github/actions/a@0123456789abcdef0123456789abcdef01234567\n"
        "rc: example/tool/.github/actions/a@v0.5.6-rc1\n"
        "dev: example/tool/.github/actions/a@v0.5.6.dev1\n"
        "alpha: example/tool/.github/actions/a@v0.5.6a1\n"
        "local: example/tool/.github/actions/a@v0.5.6+local\n"
        "branch with a slash: example/tool/.github/actions/a@v0.5/topic\n"
        "prefix: other-example/tool/.github/actions/a@v0.5.5\n"
        "url: https://github.com/example/tool/.github/actions/a@v0.5.5\n"
        "other repo: someone/else/.github/actions/a@v0.5.5\n",
        encoding="utf-8",
    )
    assert markdown_actions.references(tmp_path, {"example/tool"}) == []


def test_replace_preserves_casing_multiple_per_line_and_crlf(tmp_path: Path) -> None:
    doc = tmp_path / "docs" / "guide.md"
    doc.parent.mkdir()
    original = (
        b"First Example/Tool/.github/actions/a@v1.0.0 and example/tool/.github/actions/b@v1.2.0.\r\n"
        b"Already current: example/tool/.github/actions/c@v2.0.0\r\n"
    )
    doc.write_bytes(original)
    refs = markdown_actions.references(tmp_path, {"example/tool"})
    changed = markdown_actions.replace(tmp_path, [(r, "v2.0.0") for r in refs])
    assert changed == ["docs/guide.md"]
    assert doc.read_bytes() == (
        b"First Example/Tool/.github/actions/a@v2.0.0 and example/tool/.github/actions/b@v2.0.0.\r\n"
        b"Already current: example/tool/.github/actions/c@v2.0.0\r\n"
    )


def test_replace_refuses_if_file_changed_concurrently(tmp_path: Path) -> None:
    doc = tmp_path / "README.md"
    doc.write_text("uses: example/tool/.github/actions/a@v1.0.0\n", encoding="utf-8")
    refs = markdown_actions.references(tmp_path)
    doc.write_text("uses: example/tool/.github/actions/a@v1.1.0\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed while updating action references"):
        markdown_actions.replace(tmp_path, [(refs[0], "v2.0.0")])
    assert doc.read_text(encoding="utf-8") == "uses: example/tool/.github/actions/a@v1.1.0\n"


def test_replace_refuses_if_the_rest_of_the_line_changed(tmp_path: Path) -> None:
    doc = tmp_path / "README.md"
    doc.write_text("uses: example/tool/.github/actions/a@v1.0.0\n", encoding="utf-8")
    refs = markdown_actions.references(tmp_path)
    doc.write_text("uses: example/tool/.github/actions/a@v1.0.0.dev1\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed while updating action references"):
        markdown_actions.replace(tmp_path, [(refs[0], "v2.0.0")])
    assert doc.read_text(encoding="utf-8") == "uses: example/tool/.github/actions/a@v1.0.0.dev1\n"


def test_replace_refuses_if_line_disappeared(tmp_path: Path) -> None:
    doc = tmp_path / "README.md"
    doc.write_text("line1\nuses: example/tool/.github/actions/a@v1.0.0\n", encoding="utf-8")
    refs = markdown_actions.references(tmp_path)
    doc.write_text("line1\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed while updating action references"):
        markdown_actions.replace(tmp_path, [(refs[0], "v2.0.0")])


def test_references_raises_on_invalid_utf8(tmp_path: Path) -> None:
    (tmp_path / "BAD.md").write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        markdown_actions.references(tmp_path)


def test_markdown_files_uses_git_ls_files_and_ignores_untracked(tmp_path: Path) -> None:
    _git(tmp_path, "init", "--quiet")
    tracked = tmp_path / "README.md"
    tracked.write_text("example/tool/.github/actions/a@v1.0.0\n", encoding="utf-8")
    untracked = tmp_path / "NOTES.md"
    untracked.write_text("example/tool/.github/actions/a@v0.1.0\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    assert markdown_actions.markdown_files(tmp_path) == [tracked]
    assert [r.file for r in markdown_actions.references(tmp_path)] == ["README.md"]


def test_markdown_files_skips_symlinks(tmp_path: Path) -> None:
    real = tmp_path / "REAL.md"
    real.write_text("hi\n", encoding="utf-8")
    (tmp_path / "LINK.md").symlink_to(real)
    assert markdown_actions.markdown_files(tmp_path) == [real]
