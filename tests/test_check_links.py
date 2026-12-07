import textwrap
from pathlib import Path

import pytest

from repoutils.commands.check_links import anchors, main, run, targets


def test_anchors_follow_github() -> None:
    text = textwrap.dedent("""\
        # repoutils
        ## Running PR Fixes with a command
        ### `check-pins` and *Markdown*
        ## C, C++ and Objective-C
        ## [Linked](https://example.com) heading ##
        ## Café_au_lait!
        ## Repeat
        ## Repeat
        ##
        ```
        ## Not a heading
        ```
        <!--
        ## Commented out
        -->
        <a name="named"></a> <span id='spanned'>x</span> `<a id="ghost"></a>` <a
        id="split"></a>
        #not-a-heading
            # Indented code
        # _Setup_ and `snake_case` and my_var
        # A &amp; B
        # A
        # A-1
        # A
        <a id=bare></a> <a id="primary" name="legacy"></a> <a title=" id='ghost2'" hidden ID=upper>
        # [Guide](guide(v2).md)
        # Hello<!-- note -->world
        """)
    assert anchors(text) == {
        "repoutils",
        "running-pr-fixes-with-a-command",
        "check-pins-and-markdown",
        "c-c-and-objective-c",
        "linked-heading",
        "café_au_lait",
        "repeat",
        "repeat-1",
        "",
        "named",
        "spanned",
        "split",
        "setup-and-snake_case-and-my_var",
        "a--b",
        "a",
        "a-1",
        "a-2",
        "bare",
        "primary",
        "legacy",
        "upper",
        "guide",
        "helloworld",
    }


def test_targets_skip_code_and_comments() -> None:
    text = textwrap.dedent("""\
        See [a](a.md), ![b](<b c.png> "title") and [c](c.md 'title').
        `[not](code.md)` and ``[not](code2.md)``
        [ref]: docs/ref.md#part
        [^1]: footnote.md
        <!-- [hidden](hidden.md) -->
        ```
        [fenced](fenced.md)
        ```
        [empty]()
        ```
        <!--
        ```
        [after](after.md) [paren](guide(v2).md)
        <!-- end -->
        Wrapped `code
        [in](code.md)
        span` here.

        Unclosed `tick

        [real](real.md)
        Text: ](bare.md) and \\[escaped](escaped.md), [x [y]](nested.md)
        [wrapped
        text](wrapped.md)

        [split

        paragraph](split.md)
        <!--
        ```
        -->
        [after-comment](after-comment.md) <!-- a --> [mid](mid.md) <!-- b
        [hidden2](hidden2.md) --> [end](end.md)
        \\\\[after-backslash](after-backslash.md)
        Code: `<!--`
        [after-code](after-code.md) [escaped-paren](guide\\(v2\\).md)
        """)
    assert targets(text) == [
        (1, "a.md"),
        (1, "b c.png"),
        (1, "c.md"),
        (3, "docs/ref.md#part"),
        (13, "after.md"),
        (13, "guide(v2).md"),
        (21, "real.md"),
        (22, "nested.md"),
        (24, "wrapped.md"),
        (32, "after-comment.md"),
        (32, "mid.md"),
        (33, "end.md"),
        (34, "after-backslash.md"),
        (36, "after-code.md"),
        (36, "guide\\(v2\\).md"),
    ]


def _write(tmp_path: Path, files: dict[str, str | bytes]) -> None:
    for name, contents in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents.encode() if isinstance(contents, str) else contents)


def test_main_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _write(
        tmp_path,
        {
            "README.md": (
                "# Top\n[a](docs/a.md#part-two) [b](#top) [c](https://x.org/#nope) [d](//host/x) [e](mailto:x@y)\n"
                "[f](docs/) [g](/AGENTS.md?plain=1#L3) [h](docs/my%20file.md) [i](src/x.py#L10) [j](docs/a.md)\n"
                "[k](docs/guide\\(v2\\).md#top)\n"
            ),
            "AGENTS.md": "x\n",
            "docs/a.md": "# Part one\n## Part two\n[up](../README.md#top)\n",
            "docs/my file.md": "x\n",
            "docs/guide(v2).md": "# Top\n",
            "src/x.py": "x = 1\n",
        },
    )
    monkeypatch.chdir(tmp_path)
    assert main() == 0
    assert (
        capsys.readouterr().out
        == "AGENTS.md, README.md, docs/a.md, docs/guide(v2).md, docs/my file.md: no broken relative links.\n"
    )


def test_main_reports_broken_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        {
            "README.md": "# Top\n[a](docs/missing.md) [b](#nowhere)\n\n[c](docs/a.md#Part-One) [d](docs/bad.md#x)\n",
            "docs/a.md": "# Part one\n[up](../README.md#gone) [up2](/README.md#top)\n",
            "docs/bad.md": b"\xff\n",
        },
    )
    monkeypatch.chdir(tmp_path)
    assert main(["README.md", "docs/a.md"]) == 1
    assert capsys.readouterr().out == (
        "Link check failed:\n"
        "- README.md:2: docs/missing.md: docs/missing.md does not exist\n"
        "- README.md:2: #nowhere: README.md has no heading or anchor #nowhere\n"
        "- README.md:4: docs/a.md#Part-One: docs/a.md has no heading or anchor #Part-One\n"
        "- README.md:4: docs/bad.md#x: docs/bad.md: cannot read (not valid UTF-8)\n"
        "- docs/a.md:2: ../README.md#gone: README.md has no heading or anchor #gone\n"
    )


def test_main_reports_unreadable_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, {"README.md": b"\xff\n"})
    monkeypatch.chdir(tmp_path)
    assert main() == 1
    assert capsys.readouterr().out == "Link check failed:\n- README.md: cannot read (not valid UTF-8)\n"


def test_main_reads_configured_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        {
            "pyproject.toml": '[tool.repoutils.links]\nfiles = ["guide/*.md", "absent.md"]\n',
            "README.md": "[broken](nowhere.md)\n",
            "guide/a.md": "[ok](a.md)\n",
        },
    )
    monkeypatch.chdir(tmp_path)
    assert main() == 0
    assert capsys.readouterr().out == "guide/a.md: no broken relative links.\n"


def test_main_with_no_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main() == 0
    assert capsys.readouterr().out == "No Markdown files to check for links.\n"


def test_run_checks_named_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, {"a.md": "[x](b.md)\n", "b.md": "\n"})
    monkeypatch.chdir(tmp_path)
    assert run(["a.md"]) == 0
    with pytest.raises(SystemExit):
        run(["missing.md"])
    assert "missing.md is not a file" in capsys.readouterr().err
