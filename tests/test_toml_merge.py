import re

import pytest

from repoutils import toml_merge

BASE = """\
[project]
name = "demo"  # a comment
version = "1.0"

[dependency-groups]
dev = [
    "mypy>=2.4.1",
    "pyright>=1.1.414",
    "pytest>=9.2.0",
]
"""


def _merge(ours: str, theirs: str, base: str = BASE) -> str:
    return toml_merge.merge(base, ours, theirs)


def test_adjacent_bumps_merge_and_keep_comments() -> None:
    ours = BASE.replace("mypy>=2.4.1", "mypy>=2.5.0")
    theirs = BASE.replace("pyright>=1.1.414", "pyright>=1.1.420")
    merged = _merge(ours, theirs)
    assert merged == BASE.replace("mypy>=2.4.1", "mypy>=2.5.0").replace("pyright>=1.1.414", "pyright>=1.1.420")
    assert "# a comment" in merged


def test_one_side_unchanged_takes_the_other() -> None:
    ours = BASE.replace('version = "1.0"', 'version = "1.1"')
    assert _merge(ours, BASE) == ours
    assert _merge(BASE, ours) == ours


def test_identical_edits_merge() -> None:
    ours = BASE.replace("mypy>=2.4.1", "mypy>=2.5.0")
    assert _merge(ours, ours) == ours


def test_same_package_changed_differently_conflicts() -> None:
    ours = BASE.replace("mypy>=2.4.1", "mypy>=2.5.0")
    theirs = BASE.replace("mypy>=2.4.1", "mypy>=2.6.0")
    with pytest.raises(toml_merge.TomlConflict, match=r"dependency-groups\.dev\.mypy"):
        _merge(ours, theirs)


def test_overlapping_line_edits_conflict_even_if_the_values_agree() -> None:
    base = 'a = "1"\n'
    ours = 'a = "1"  # ours\n'
    theirs = 'a = "1"  # theirs\n'
    with pytest.raises(toml_merge.TomlConflict, match="line 1"):
        _merge(ours, theirs, base)


def test_two_appends_at_the_same_point_merge() -> None:
    ours = BASE.replace('    "pytest>=9.2.0",\n', '    "pytest>=9.2.0",\n    "ruff>=0.17.7",\n')
    theirs = BASE.replace('    "pytest>=9.2.0",\n', '    "pytest>=9.2.0",\n    "zizmor>=1.0",\n')
    merged = _merge(ours, theirs)
    assert '    "ruff>=0.17.7",\n    "zizmor>=1.0",\n]' in merged


def test_same_package_added_twice_conflicts() -> None:
    ours = BASE.replace('    "mypy>=2.4.1",\n', '    "mypy>=2.4.1",\n    "zzz>=1",\n')
    theirs = BASE.replace('    "pytest>=9.2.0",\n', '    "pytest>=9.2.0",\n    "zzz>=2",\n')
    with pytest.raises(toml_merge.TomlConflict, match=r"dependency-groups\.dev\.zzz"):
        _merge(ours, theirs)


def test_same_insertion_point_in_an_unkeyed_array_conflicts() -> None:
    base = 'args = [\n    "-a",\n]\n'
    ours = 'args = [\n    "-a",\n    "-b",\n]\n'
    theirs = 'args = [\n    "-a",\n    "-c",\n]\n'
    with pytest.raises(toml_merge.TomlConflict, match="args"):
        _merge(ours, theirs, base)


def test_insertion_goes_before_a_replacement_at_the_same_line() -> None:
    base = 'a = "1"\nb = "2"\n'
    ours = 'x = "0"\na = "1"\nb = "2"\n'
    theirs = 'a = "9"\nb = "2"\n'
    assert _merge(ours, theirs, base) == 'x = "0"\na = "9"\nb = "2"\n'
    assert _merge(theirs, ours, base) == 'x = "0"\na = "9"\nb = "2"\n'


def test_delete_versus_change_conflicts() -> None:
    base = 'a = "1"\n\nb = "2"\n'
    ours = '\nb = "2"\n'
    theirs = 'a = "3"\n\nb = "2"\n'
    with pytest.raises(toml_merge.TomlConflict):
        _merge(ours, theirs, base)


def test_line_merge_that_breaks_the_parse_conflicts() -> None:
    # Both sides add table [c] with different keys, which merge by key, but
    # the merged lines define [c] twice.
    base = "[a]\nx = 1\n"
    ours = "[a]\nx = 1\n[c]\nz = 3\n"
    theirs = "[a]\nx = 1\n[c]\nw = 4\n"
    with pytest.raises(toml_merge.TomlConflict, match="doesn't match"):
        _merge(ours, theirs, base)


def test_insertion_before_a_renamed_table_stays_in_the_table_above() -> None:
    base = "[a]\nx = 1\n[b]\ny = 2\n"
    ours = "[a]\nx = 1\n[c]\ny = 2\n"
    theirs = "[a]\nx = 1\nk = 5\n[b]\ny = 2\n"
    assert _merge(ours, theirs, base) == "[a]\nx = 1\nk = 5\n[c]\ny = 2\n"


def test_insertions_at_the_same_point_fall_back_to_theirs_first() -> None:
    # Ours first would put w in [c].
    base = "[a]\nx = 1\n[b]\ny = 2\n"
    ours = "[a]\nx = 1\n[c]\nz = 3\n[b]\ny = 2\n"
    theirs = "[a]\nx = 1\nw = 4\n[b]\ny = 2\n"
    assert _merge(ours, theirs, base) == "[a]\nx = 1\nw = 4\n[c]\nz = 3\n[b]\ny = 2\n"


def test_line_merge_that_differs_from_the_semantic_merge_conflicts() -> None:
    # Either order puts one side's new key in the other side's new table.
    base = "[a]\nx = 1\n[b]\ny = 2\n"
    ours = "[a]\nx = 1\nk = 1\n[c]\nz = 3\n[b]\ny = 2\n"
    theirs = "[a]\nx = 1\nw = 4\n[d]\nq = 1\n[b]\ny = 2\n"
    with pytest.raises(toml_merge.TomlConflict, match="doesn't match"):
        _merge(ours, theirs, base)


def test_invalid_toml_conflicts() -> None:
    with pytest.raises(toml_merge.TomlConflict, match="ours isn't valid TOML"):
        _merge("a = \n", BASE)


def test_bool_and_int_are_different_values() -> None:
    assert toml_merge.semantic_merge({"a": 1}, {"a": True}, {"a": 1}) == {"a": ("bool", True)}
    with pytest.raises(toml_merge.TomlConflict, match="both sides changed a"):
        toml_merge.semantic_merge({"a": 0}, {"a": 1}, {"a": True})


def _groups(*items: str) -> dict[str, object]:
    return {"dependency-groups": {"dev": list(items)}}


def test_requirements_merge_by_normalized_name() -> None:
    merged = toml_merge.semantic_merge(
        _groups("Foo_Bar>=1", "baz"),
        _groups("foo.bar>=2", "baz"),
        _groups("Foo_Bar>=1", "baz[x]>=3 ; python_version < '3.13'"),
    )
    assert merged == toml_merge.semantic_merge({}, {}, _groups("foo.bar>=2", "baz[x]>=3 ; python_version < '3.13'"))


@pytest.mark.parametrize(
    "path",
    [
        ("build-system", "requires"),
        ("project", "dependencies"),
        ("project", "optional-dependencies", "docs"),
        ("dependency-groups", "test"),
        ("tool", "uv", "dev-dependencies"),
        ("tool", "uv", "constraint-dependencies"),
        ("tool", "uv", "override-dependencies"),
        ("tool", "uv", "build-constraint-dependencies"),
    ],
)
def test_each_dependency_array_merges_by_name(path: tuple[str, ...]) -> None:
    def doc(*items: str) -> object:
        value: object = list(items)
        for key in reversed(path):
            value = {key: value}
        return value

    assert toml_merge.semantic_merge(doc("a"), doc("a", "b"), doc("c", "a")) == toml_merge.semantic_merge(
        {}, {}, doc("a", "b", "c")
    )


def test_other_string_arrays_keep_their_order() -> None:
    with pytest.raises(toml_merge.TomlConflict, match=re.escape("both sides changed tool.pytest.addopts")):
        toml_merge.semantic_merge(
            {"tool": {"pytest": {"addopts": ["-a"]}}},
            {"tool": {"pytest": {"addopts": ["-a", "b"]}}},
            {"tool": {"pytest": {"addopts": ["-a", "c"]}}},
        )


def test_dependency_group_added_on_both_sides_merges_by_name() -> None:
    merged = toml_merge.semantic_merge({}, _groups("a"), _groups("b"))
    assert merged == toml_merge.semantic_merge({}, {}, _groups("b", "a"))


def test_nan_equals_itself() -> None:
    nan = float("nan")
    assert toml_merge.semantic_merge({"a": nan}, {"a": nan}, {"a": 1.0}) == {"a": ("float", 1.0)}


def test_arrays_with_duplicate_names_compare_as_arrays() -> None:
    with pytest.raises(toml_merge.TomlConflict, match=re.escape("both sides changed dependency-groups.dev")):
        toml_merge.semantic_merge(_groups("a", "a"), _groups("a", "a", "b"), _groups("a", "a", "c"))


def test_added_tables_merge_by_key() -> None:
    merged = toml_merge.semantic_merge({}, {"tool": {"a": 1}}, {"tool": {"b": 2}})
    assert merged == {"tool": {"a": ("int", 1), "b": ("int", 2)}}


def test_deleted_key_is_dropped() -> None:
    merged = toml_merge.semantic_merge({"t": {"a": 1, "b": 2}}, {"t": {"a": 1}}, {"t": {"a": 1, "b": 2, "c": 3}})
    assert merged == {"t": {"a": ("int", 1), "c": ("int", 3)}}


def test_whole_file_conflict_names_the_file() -> None:
    with pytest.raises(toml_merge.TomlConflict, match="the file"):
        toml_merge._merge_values(1, 2, 3, "")  # pyright: ignore[reportPrivateUsage]


def test_arrays_of_other_values_compare_as_arrays() -> None:
    assert toml_merge.semantic_merge({"n": [1]}, {"n": [1, 2]}, {"n": [1]}) == {"n": [("int", 1), ("int", 2)]}
    with pytest.raises(toml_merge.TomlConflict, match="both sides changed n"):
        toml_merge.semantic_merge({"n": [1]}, {"n": [1, 2]}, {"n": [1, 3]})
