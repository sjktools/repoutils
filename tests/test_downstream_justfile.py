import subprocess
from pathlib import Path

import pytest

from repoutils import downstream_justfile
from repoutils.commands import check_justfile
from repoutils.justfile_standard import BY_NAME, IGNORE_REVS, RECIPES, SETUP, VARIABLE_TEXT


def _standard_justfile(
    settings: check_justfile.Settings | None = None,
    *,
    drop: set[str] | frozenset[str] = frozenset(),
    override: dict[str, str] | None = None,
    include_setup: bool = True,
    include_var: bool = True,
) -> str:
    """Build a valid, `just --fmt`-clean standard justfile for tests."""
    active = settings or check_justfile.Settings()
    render = check_justfile.Settings(
        features=active.features,
        omit=active.omit | frozenset(drop),
        omit_dependencies=active.omit_dependencies,
        default_branch=active.default_branch,
    )
    parts: list[str] = []
    if include_var:
        parts.append(VARIABLE_TEXT)
    if include_setup:
        parts.append(SETUP)
    for recipe in render.standard():
        text = override[recipe.name] if override and recipe.name in override else render.text(recipe)
        if not include_var:
            text = text.replace("{{ repoutils }}", "uv run repoutils")
        parts.append(text)
    return "\n".join(part.rstrip("\n") for part in parts) + "\n"


def _assert_just_fmt_clean(path: Path) -> None:
    result = subprocess.run(
        ["just", "--justfile", str(path), "--fmt", "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"just --fmt --check failed:\n{result.stderr}\n{path.read_text(encoding='utf-8')}"


def _make_project(
    tmp_path: Path,
    justfile_text: str,
    *,
    pyproject: str = '[project]\nname = "down"\n',
    ignore_revs: bool = True,
    filename: str = "justfile",
) -> Path:
    (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    (tmp_path / filename).write_text(justfile_text, encoding="utf-8")
    if ignore_revs:
        (tmp_path / IGNORE_REVS).write_text("", encoding="utf-8")
    return tmp_path


def test_applies_normalizes_package_name() -> None:
    assert downstream_justfile.applies("repoutils")
    assert downstream_justfile.applies("RepoUtils")
    assert not downstream_justfile.applies("other-pkg")


def test_find_justfile_does_not_walk_up(tmp_path: Path) -> None:
    (tmp_path / "justfile").write_text("default:\n    @just --list\n", encoding="utf-8")
    child = tmp_path / "downstream"
    child.mkdir()
    assert downstream_justfile.find_justfile(child) is None
    assert downstream_justfile.find_justfile(tmp_path) == tmp_path / "justfile"
    assert downstream_justfile.find_justfile(tmp_path / "missing") is None


def test_sync_skips_non_repoutils_or_missing_justfile(tmp_path: Path) -> None:
    assert downstream_justfile.sync(tmp_path, "other") == downstream_justfile.Result()
    assert downstream_justfile.sync(tmp_path, "repoutils") == downstream_justfile.Result()


def test_sync_skips_when_check_justfile_omitted_or_absent(tmp_path: Path) -> None:
    _make_project(
        tmp_path,
        "default:\n    @just --list\n",
        pyproject='[project]\nname = "down"\n[tool.repoutils.justfile]\nomit = ["check-justfile"]\n',
    )
    assert downstream_justfile.sync(tmp_path, "repoutils") == downstream_justfile.Result()

    _make_project(tmp_path, "default:\n    @just --list\n")
    assert downstream_justfile.sync(tmp_path, "repoutils") == downstream_justfile.Result()


def test_sync_noop_when_already_standard(tmp_path: Path) -> None:
    text = _standard_justfile()
    _make_project(tmp_path, text)
    assert downstream_justfile.sync(tmp_path, "repoutils") == downstream_justfile.Result()
    assert (tmp_path / "justfile").read_text(encoding="utf-8") == text


def test_sync_adds_missing_recipe_dependency_and_updates_actions_lock(tmp_path: Path) -> None:
    """Reproduces issue #223 (taxtracker bump to 0.5.7): missing pins-fix, fix dep, outdated actions-lock."""
    text = _standard_justfile(
        drop={"pins-fix"},
        override={
            "fix": "# Fix\nfix: fmt just-fmt lint-fix doubled-spaces-fix actions-lock\n",
            "actions-lock": "# Lock actions\nactions-lock:\n    gh actions-lock\n",
        },
    )
    _make_project(tmp_path, text)
    _assert_just_fmt_clean(tmp_path / "justfile")

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path == "justfile"
    assert result.remaining == ()
    assert "- `justfile`: update `actions-lock` recipe" in result.changes
    assert "- `justfile`: add `pins-fix` recipe" in result.changes
    assert "- `justfile`: add `pins-fix` to `fix`" in result.changes

    updated = (tmp_path / "justfile").read_text(encoding="utf-8")
    # pins-fix is inserted right after check-pins.
    assert updated.index("check-pins:") < updated.index("pins-fix:") < updated.index("check-checkout-credentials:")
    assert "fix: fmt just-fmt lint-fix requirements-fix doubled-spaces-fix pins-fix actions-lock\n" in updated
    assert "{{ repoutils }} actions-lock\n" in updated
    _assert_just_fmt_clean(tmp_path / "justfile")
    assert check_justfile.problems(
        check_justfile.read_justfile("just", str(tmp_path / "justfile")), check_justfile.Settings()
    ) == ([], [])


def test_sync_adds_check_agents_md_to_check(tmp_path: Path) -> None:
    """A downstream bump brings in check-agents-md, so the bump fails until AGENTS.md is small enough."""
    check_line = next(line for line in _standard_justfile().splitlines() if line.startswith("check:"))
    text = _standard_justfile(
        drop={"check-agents-md"},
        override={"check": "# Run all checks\n" + check_line.replace(" check-agents-md", "") + "\n"},
    )
    _make_project(tmp_path, text)
    assert "check-agents-md" not in text

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert "- `justfile`: add `check-agents-md` recipe" in result.changes
    assert "- `justfile`: add `check-agents-md` to `check`" in result.changes
    assert result.remaining == ()
    updated = (tmp_path / "justfile").read_text(encoding="utf-8")
    assert "check-agents-md:\n    {{ repoutils }} check-agents-md\n" in updated
    assert updated.index("check-build-hooks:") < updated.index("check-agents-md:")
    _assert_just_fmt_clean(tmp_path / "justfile")


def test_sync_adds_check_repoutils_group_to_check(tmp_path: Path) -> None:
    """A downstream bump brings in check-repoutils-group, after check-build-hooks."""
    check_line = next(line for line in _standard_justfile().splitlines() if line.startswith("check:"))
    text = _standard_justfile(
        drop={"check-repoutils-group"},
        override={"check": "# Run all checks\n" + check_line.replace(" check-repoutils-group", "") + "\n"},
    )
    _make_project(tmp_path, text)
    assert "check-repoutils-group" not in text

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert "- `justfile`: add `check-repoutils-group` recipe" in result.changes
    assert "- `justfile`: add `check-repoutils-group` to `check`" in result.changes
    assert result.remaining == ()
    updated = (tmp_path / "justfile").read_text(encoding="utf-8")
    assert "check-repoutils-group:\n    {{ repoutils }} check-repoutils-group\n" in updated
    assert updated.index("check-build-hooks:") < updated.index("check-repoutils-group:")
    _assert_just_fmt_clean(tmp_path / "justfile")


def test_sync_respects_features_omit_omit_dependencies_and_default_branch(tmp_path: Path) -> None:
    pyproject = """\
[project]
name = "down"

[tool.repoutils]
features = ["pypi-publication"]
default-branch = "develop"

[tool.repoutils.justfile]
omit = ["smoke", "prose-check"]
omit-dependencies = { fix = ["doubled-spaces-fix"] }
"""
    settings = check_justfile.Settings(
        features=frozenset({"pypi-publication"}),
        omit=frozenset({"smoke", "prose-check"}),
        omit_dependencies=(("fix", frozenset({"doubled-spaces-fix"})),),
        default_branch="develop",
    )
    text = _standard_justfile(
        settings,
        drop={"build", "diff-cover", "patch-coverage"},
        override={"ci": "# CI\nci: lock-check sync check coverage\n"},
    )
    _make_project(tmp_path, text, pyproject=pyproject)

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path == "justfile"
    assert result.remaining == ()
    assert "- `justfile`: add `build` recipe" in result.changes
    assert "- `justfile`: add `diff-cover` recipe" in result.changes
    assert "- `justfile`: add `patch-coverage` recipe" in result.changes
    assert "- `justfile`: add `build` to `ci`" in result.changes

    updated = (tmp_path / "justfile").read_text(encoding="utf-8")
    assert "smoke:" not in updated
    assert "prose-check:" not in updated
    assert "origin/develop" in updated
    assert "ci: lock-check sync check coverage build\n" in updated
    _assert_just_fmt_clean(tmp_path / "justfile")


def test_sync_aggregate_header_edge_cases(tmp_path: Path) -> None:
    """Empty deps, parameterized (diff-cover base), && subsequent deps, and trailing # comments."""
    text = _standard_justfile(
        override={
            "patch-coverage": "# Patch\npatch-coverage base='origin/main': coverage\n",
            "fix": "# Fix\nfix: && custom-after # keep comment\n",
        },
    )
    text += "\ncustom-after:\n    @echo done\n"
    _make_project(tmp_path, text)
    _assert_just_fmt_clean(tmp_path / "justfile")

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path == "justfile"
    assert result.remaining == ()
    updated = (tmp_path / "justfile").read_text(encoding="utf-8")
    assert "patch-coverage base='origin/main': coverage (diff-cover base)\n" in updated
    assert (
        "fix: fmt just-fmt lint-fix requirements-fix doubled-spaces-fix pins-fix actions-lock"
        " && custom-after # keep comment\n" in updated
    )
    _assert_just_fmt_clean(tmp_path / "justfile")


@pytest.mark.parametrize(
    "custom_actions_lock",
    [
        # Extra line
        "# Custom\nactions-lock:\n    echo locking\n    gh actions-lock\n",
        # Custom flag
        "# Custom\nactions-lock:\n    gh actions-lock --extra\n",
        # Parameter
        "# Custom\nactions-lock arg='x':\n    gh actions-lock\n",
        # Dependency
        "# Custom\nactions-lock: sync\n    gh actions-lock\n",
        # Attribute
        "# Custom\n[private]\nactions-lock:\n    gh actions-lock\n",
        # Quiet header
        "# Custom\n@actions-lock:\n    gh actions-lock\n",
        # Alias
        "alias actions-lock := custom-lock\n\ncustom-lock:\n    gh actions-lock\n",
        # Shebang
        "# Custom\nactions-lock:\n    #!/usr/bin/env bash\n    gh actions-lock\n",
    ],
)
def test_sync_leaves_hand_edited_actions_lock_untouched(tmp_path: Path, custom_actions_lock: str) -> None:
    text = _standard_justfile(override={"actions-lock": custom_actions_lock})
    _make_project(tmp_path, text)

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path is None
    assert result.changes == ()
    assert any("actions-lock" in problem for problem in result.remaining)
    assert (tmp_path / "justfile").read_text(encoding="utf-8") == text


def test_sync_leaves_multiline_imported_and_aliased_aggregates_untouched(tmp_path: Path) -> None:
    (tmp_path / "imported.just").write_text("ci: lock-check sync check\n", encoding="utf-8")
    text = "import 'imported.just'\n\n" + _standard_justfile(
        drop={"ci"},
        override={
            "fix": "# Multiline\nfix: fmt \\\n    just-fmt\n",
            "patch-coverage": "alias patch-coverage := my-patch\n\nmy-patch:\n    @echo hi\n",
        },
    )
    _make_project(tmp_path, text)

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path is None
    assert result.changes == ()
    assert any("`fix` doesn't reach" in problem for problem in result.remaining)
    assert any("`ci` doesn't reach `coverage`" in problem for problem in result.remaining)
    assert any("`patch-coverage` doesn't reach `coverage`" in problem for problem in result.remaining)
    assert (tmp_path / "justfile").read_text(encoding="utf-8") == text


def test_sync_preserves_detached_section_comments(tmp_path: Path) -> None:
    section = "# Section header comment\n\n"
    text = _standard_justfile(
        override={"actions-lock": f"{section}# Old doc\nactions-lock:\n    gh actions-lock\n"},
    )
    _make_project(tmp_path, text)

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path == "justfile"
    assert result.remaining == ()
    updated = (tmp_path / "justfile").read_text(encoding="utf-8")
    assert "# Section header comment\n\n# Old doc\nactions-lock:\n    {{ repoutils }} actions-lock\n" in updated
    _assert_just_fmt_clean(tmp_path / "justfile")


def test_sync_adds_the_variable_and_reports_remaining_setup_problems(tmp_path: Path) -> None:
    text = "set quiet\n\n" + _standard_justfile(drop={"pins-fix"}, include_setup=False, include_var=False)
    _make_project(tmp_path, text, ignore_revs=False)

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path == "justfile"
    updated = (tmp_path / "justfile").read_text(encoding="utf-8")
    assert updated.startswith(f"set quiet\n\n{VARIABLE_TEXT}\n# List available recipes\ndefault:\n")
    assert "check-pins:\n    {{ repoutils }} check-pins\n" in updated
    assert "long-files *args:\n    {{ repoutils }} long-files" in updated
    _assert_just_fmt_clean(tmp_path / "justfile")
    assert "- `justfile`: add `repoutils` variable" in result.changes
    assert not any("`repoutils` variable" in problem for problem in result.remaining)
    # Every standard recipe that ran `uv run repoutils` now runs the variable.
    assert not any("`uv run repoutils`" in problem for problem in result.remaining)
    assert any("`eager` assignment" in problem for problem in result.remaining)
    assert any(IGNORE_REVS in problem for problem in result.remaining)


def test_sync_runs_nothing_from_justfile(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    text = f"eager _boom := shell('touch ' + '{marker}')\nx := `touch '{marker}'`\n\n" + _standard_justfile(
        drop={"pins-fix"}
    )
    _make_project(tmp_path, text)

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path == "justfile"
    assert not marker.exists()


def test_sync_preserves_crlf(tmp_path: Path) -> None:
    text = _standard_justfile(drop={"pins-fix"}).replace("\n", "\r\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "down"\n', encoding="utf-8")
    (tmp_path / "justfile").write_bytes(text.encode("utf-8"))
    (tmp_path / IGNORE_REVS).write_text("", encoding="utf-8")

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path == "justfile"
    assert result.remaining == ()
    raw = (tmp_path / "justfile").read_bytes()
    assert b"\r\n" in raw
    assert b"\n" not in raw.replace(b"\r\n", b"")


def test_sync_ignores_triple_quoted_strings_and_inserts_before_following_recipe(tmp_path: Path) -> None:
    multiline_var = 'note := """\ndefault:\n    echo fake\n"""\n'
    text = multiline_var + "\n" + _standard_justfile(drop={"default"})
    _make_project(tmp_path, text)

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path == "justfile"
    assert result.remaining == ()
    updated = (tmp_path / "justfile").read_text(encoding="utf-8")
    assert updated.index('"""\n') < updated.index("# List available recipes\ndefault:") < updated.index("lock-check:")
    _assert_just_fmt_clean(tmp_path / "justfile")


def test_sync_handles_bad_config_and_dump_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _make_project(
        tmp_path,
        _standard_justfile(),
        pyproject='[project]\nname = "down"\n[tool.repoutils.justfile]\nomit = ["no-such-recipe"]\n',
    )
    bad_cfg = downstream_justfile.sync(tmp_path, "repoutils")
    assert bad_cfg.path is None
    assert any("no-such-recipe" in problem for problem in bad_cfg.remaining)

    _make_project(tmp_path, "this is not valid justfile syntax :=\n")
    bad_syntax = downstream_justfile.sync(tmp_path, "repoutils")
    assert bad_syntax.path is None
    assert any("Couldn't read `justfile`" in problem for problem in bad_syntax.remaining)

    # Revert if post-edit `just --dump` fails.
    original = _standard_justfile(drop={"pins-fix"})
    _make_project(tmp_path, original)
    real_read = check_justfile.read_justfile
    calls = 0

    def fail_second_read(just: str, path: str | None = None) -> check_justfile.Justfile:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("boom")
        return real_read(just, path)

    monkeypatch.setattr(check_justfile, "read_justfile", fail_second_read)
    reverted = downstream_justfile.sync(tmp_path, "repoutils")
    assert reverted.path is None
    assert reverted.changes == ()
    assert any("Reverted `justfile`" in problem for problem in reverted.remaining)
    assert (tmp_path / "justfile").read_text(encoding="utf-8") == original


def test_pr_notes() -> None:
    assert downstream_justfile.pr_notes(downstream_justfile.Result()) == []
    notes = downstream_justfile.pr_notes(
        downstream_justfile.Result(
            path="justfile",
            changes=("- `justfile`: add `pins-fix` recipe",),
            remaining=("`actions-lock` doesn't run `repoutils actions-lock`.",),
        )
    )
    assert len(notes) == 2
    assert "AGENTS.md" in notes[0]
    assert "actions-lock" in notes[1]


def test_standard_recipes_order_covers_all() -> None:
    assert len(downstream_justfile._RECIPE_INDEX) == len(RECIPES)


def test_sync_quoted_parenthesized_dep_and_order_before_later_dep(tmp_path: Path) -> None:
    text = _standard_justfile(
        override={
            "fix": "# Fix\nfix: (helper 'a # b' \"c && d\") actions-lock\n",
        },
    )
    text += "\nhelper a b:\n    @echo {{ a }} {{ b }}\n"
    _make_project(tmp_path, text)

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path == "justfile"
    assert result.remaining == ()
    updated = (tmp_path / "justfile").read_text(encoding="utf-8")
    assert (
        "fix: (helper 'a # b' \"c && d\") fmt just-fmt lint-fix requirements-fix"
        " doubled-spaces-fix pins-fix actions-lock\n" in updated
    )
    _assert_just_fmt_clean(tmp_path / "justfile")


def test_sync_appends_at_eof_when_root_has_no_standard_recipes(tmp_path: Path) -> None:
    (tmp_path / "base.just").write_text(_standard_justfile(drop={"pins-fix"}), encoding="utf-8")
    _make_project(tmp_path, "import 'base.just'\n")

    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path == "justfile"
    assert "- `justfile`: add `pins-fix` recipe" in result.changes
    updated = (tmp_path / "justfile").read_text(encoding="utf-8")
    assert updated.startswith("import 'base.just'\n\n# Update outdated action version references")
    _assert_just_fmt_clean(tmp_path / "justfile")


def test_parse_blocks_reads_recipes_named_after_directive_keywords() -> None:
    lines = ["set-up:", '    echo """', "", "# Run the tests", "test:", "    pytest"]
    blocks = downstream_justfile._parse_blocks(lines)
    assert [block.name for block in blocks] == ["set-up", "test"]
    assert blocks[1].comment_start == 3


def test_parse_blocks_skips_strings_comments_and_continuations() -> None:
    lines = [
        r'a := "x\"y" + """it\"""s"""',
        "b := '''",
        "fake:",
        "'''",
        "c := 'one' + \\",
        "    'two'",
        "d := `echo ':'`  # e: f",
        'g := "',
        "fake:",
        '    \\\\"',
        "h := '",
        "fake2:",
        "'",
        "",
        "[private]",
        "# Doc",
        "@quiet param='a:b': dep",
        "    echo",
    ]
    blocks = downstream_justfile._parse_blocks(lines)
    assert [block.name for block in blocks] == ["quiet"]
    block = blocks[0]
    assert (block.comment_start, block.header_start, block.end_line) == (14, 16, 18)


def test_header_colon_ignores_comments_and_quoted_colons() -> None:
    assert downstream_justfile._header_colon("# a: b") is None
    assert downstream_justfile._header_colon("a # b: c") is None
    assert downstream_justfile._header_colon("a x=':' (y):") == 11
    assert downstream_justfile._header_colon("a") is None
    assert downstream_justfile._header_colon('a x="\\":":') == 9
    assert downstream_justfile._header_colon('a x="') is None


def test_split_deps_needs_spaces_around_subsequent_marker() -> None:
    tokens, subsequent, comment = downstream_justfile._split_deps(' a&&b "c d" (e "f)") && g # h')
    assert (tokens, subsequent, comment) == (["a&&b", '"c d"', '(e "f)")'], "&& g", "# h")
    # just reads a call glued to a name on either side as separate dependencies.
    assert downstream_justfile._split_deps(' b(a ("1"))c') == (["b", '(a ("1"))', "c"], "", "")


def test_can_replace_only_an_unmodified_recipe_with_the_standard_header() -> None:
    recipe = BY_NAME["actions-lock"]
    text = check_justfile.Settings().text(recipe)
    cases = {
        "actions-lock:\n    gh actions-lock": True,
        "# Own doc\nactions-lock:\n    uv run repoutils actions-lock": True,
        "@actions-lock:\n    gh actions-lock": False,
        "[private]\nactions-lock:\n    gh actions-lock": False,
        "actions-lock *args:\n    gh actions-lock": False,
        "actions-lock: fmt\n    gh actions-lock": False,
        "actions-lock:\n    #!/bin/sh\n    gh actions-lock": False,
        "actions-lock:\n    gh actions-lock --verify": False,
    }
    for case, expected in cases.items():
        lines = case.split("\n")
        (block,) = downstream_justfile._parse_blocks(lines)
        assert downstream_justfile._can_replace(block, lines, recipe, text) is expected, case
    lint = BY_NAME["lint"]
    lines = ["lint:", "    gh actions-lock"]
    assert not downstream_justfile._can_replace(
        downstream_justfile._parse_blocks(lines)[0], lines, lint, check_justfile.Settings().text(lint)
    )
    # A recipe with the standard's attributes and parameters has the standard header.
    blame = BY_NAME["blame-ignore-revs-check"]
    text = check_justfile.Settings().text(blame)
    header = 'blame-ignore-revs-check target="":'
    body = '    uv run repoutils check-blame-ignore-revs {{ if target == "" { "" } else { quote(target) } }}'
    for case, expected in ((header, True), ("blame-ignore-revs-check target='':", False)):
        lines = [case, body]
        (block,) = downstream_justfile._parse_blocks(lines)
        assert downstream_justfile._can_replace(block, lines, blame, text) is expected, case
    long_files = BY_NAME["long-files"]
    text = check_justfile.Settings().text(long_files)
    for attributes, expected in ((["[positional-arguments]"], True), ([], False), (["[private]"], False)):
        lines = [*attributes, "long-files *args:", '    uv run repoutils long-files "$@"']
        (block,) = downstream_justfile._parse_blocks(lines)
        assert downstream_justfile._can_replace(block, lines, long_files, text) is expected, attributes


def test_insert_variable() -> None:
    variable = VARIABLE_TEXT.rstrip("\n").split("\n")
    assert downstream_justfile._insert_variable([]) == variable
    assert downstream_justfile._insert_variable(["set quiet", ""]) == ["set quiet", "", *variable]
    assert downstream_justfile._insert_variable(["x := 'a'", "# Doc", "a:", "    echo"]) == [
        "x := 'a'",
        "",
        *variable,
        "",
        "# Doc",
        "a:",
        "    echo",
    ]
    assert downstream_justfile._insert_variable(["a:", "    echo"]) == [*variable, "", "a:", "    echo"]


def test_insert_recipe_before_following_recipe_and_into_empty_file() -> None:
    recipe = RECIPES[0]
    lines = ["x := '1'", "lock-check:", "    uv lock --check"]
    blocks = downstream_justfile._parse_blocks(lines)
    inserted = downstream_justfile._insert_recipe(lines, blocks, recipe, "default:\n    @just --list\n")
    assert inserted == ["x := '1'", "", "default:", "    @just --list", "", "lock-check:", "    uv lock --check"]
    spaced = ["x := '1'", "", "lock-check:", "    uv lock --check"]
    blocks = downstream_justfile._parse_blocks(spaced)
    assert downstream_justfile._insert_recipe(spaced, blocks, recipe, "default:\n    @just --list\n") == inserted
    assert downstream_justfile._insert_recipe(["", ""], [], recipe, "default:\n    @just --list\n") == [
        "default:",
        "    @just --list",
    ]


def test_sync_adds_a_final_line_break(tmp_path: Path) -> None:
    _make_project(tmp_path, _standard_justfile(drop={"pins-fix"}).rstrip("\n"))
    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.remaining == ()
    updated = (tmp_path / "justfile").read_text(encoding="utf-8")
    assert updated.endswith("\n") and not updated.endswith("\n\n")
    _assert_just_fmt_clean(tmp_path / "justfile")


def test_sync_reports_a_justfile_that_is_not_utf8(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _make_project(tmp_path, _standard_justfile(drop={"pins-fix"}))
    real_read_bytes = Path.read_bytes

    def read_bytes(path: Path) -> bytes:
        return b"\xff" if path.name == "justfile" else real_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path is None
    assert result.remaining[0].startswith("Couldn't decode `justfile` as UTF-8")


def test_sync_adds_the_standard_comment_to_an_uncommented_recipe(tmp_path: Path) -> None:
    _make_project(tmp_path, _standard_justfile(override={"actions-lock": "actions-lock:\n    gh actions-lock\n"}))
    assert downstream_justfile.sync(tmp_path, "repoutils").remaining == ()
    assert (tmp_path / "justfile").read_text(encoding="utf-8") == _standard_justfile()


def test_find_justfile_ignores_case(tmp_path: Path) -> None:
    (tmp_path / "JUSTFILE").write_text("", encoding="utf-8")
    (tmp_path / "justfile.bak").write_text("", encoding="utf-8")
    assert downstream_justfile.find_justfile(tmp_path) == tmp_path / "JUSTFILE"


def test_sync_leaves_a_symlinked_justfile(tmp_path: Path) -> None:
    text = _standard_justfile(drop={"pins-fix"})
    _make_project(tmp_path, text, filename="recipes.just")
    (tmp_path / "justfile").symlink_to("recipes.just")
    result = downstream_justfile.sync(tmp_path, "repoutils")
    assert result.path is None
    assert result.remaining[0] == "`justfile` is a symlink, so it was left as it is."
    assert (tmp_path / "recipes.just").read_text(encoding="utf-8") == text
