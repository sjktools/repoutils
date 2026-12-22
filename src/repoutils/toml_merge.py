"""Three-way merge of ``pyproject.toml`` text, checked against a merge of its parsed values.

``autofix merge`` uses it to resolve a ``pyproject.toml`` conflict, such as two
Dependabot pull requests that raise the bounds of neighbouring entries in one
array. Git puts adjacent changes in one hunk, though the changes don't interact.

The merge has three steps:

1. A line merge applies the edits of both sides to the base, and allows edits
   that are adjacent but don't overlap. Edits overlap if they replace a common
   line. An insertion goes before a replacement at the same point, and two
   insertions at the same point are tried in both orders, ours first.
2. A semantic merge of the three parsed files merges tables by key: equal sides
   win, a side equal to the base yields to the other, and tables recurse. A
   dependency array (``_REQUIREMENT_ARRAYS``) of PEP 508 strings with distinct
   package names is merged as a table keyed by normalized name.
3. The line-merged text is accepted only if it parses to a value equal to the
   semantic merge.

The text comes from the files themselves, so comments and formatting are kept,
and nothing here writes TOML. Anything the check can't confirm raises
``TomlConflict``.
"""

import difflib
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass


class TomlConflict(RuntimeError):
    """The two sides' changes can't be merged safely."""


@dataclass
class _Requirements:
    """An array of PEP 508 strings with distinct names, keyed by normalized name.

    A dataclass equals only another of its class, so it never equals a table."""

    by_name: dict[str, object]


class _Missing:
    """A key absent from one of the three files."""


_MISSING = _Missing()

# The arrays of PEP 508 requirements, by key path; "*" matches any key. Other
# arrays, such as pytest's addopts, can depend on their order.
_REQUIREMENT_ARRAYS = (
    ("build-system", "requires"),
    ("project", "dependencies"),
    ("project", "optional-dependencies", "*"),
    ("dependency-groups", "*"),
    ("tool", "uv", "dev-dependencies"),
    ("tool", "uv", "constraint-dependencies"),
    ("tool", "uv", "override-dependencies"),
    ("tool", "uv", "build-constraint-dependencies"),
)

# The project name at the start of a PEP 508 requirement.
_NAME = re.compile(r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:[\[(<>=!~;@ ]|$)")

_Edit = tuple[int, int, tuple[str, ...]]


def _requirement_name(text: str) -> str | None:
    match = _NAME.match(text)
    return re.sub(r"[-_.]+", "-", match.group(1)).lower() if match else None


def _is_requirement_array(path: tuple[str, ...]) -> bool:
    return any(
        len(pattern) == len(path) and all(want in ("*", key) for want, key in zip(pattern, path, strict=True))
        for pattern in _REQUIREMENT_ARRAYS
    )


def _normalize(value: object, path: tuple[str, ...] = ()) -> object:
    """Value with each scalar tagged with its type and requirement arrays keyed.

    Python treats ``True == 1`` and ``1 == 1.0`` as equal, and TOML doesn't,
    and NaN doesn't equal itself."""
    if isinstance(value, dict):
        return {key: _normalize(item, (*path, key)) for key, item in value.items()}  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, list):
        items: list[object] = list(value)  # pyright: ignore[reportUnknownArgumentType]
        if _is_requirement_array(path) and all(isinstance(item, str) for item in items):
            names = [_requirement_name(str(item)) for item in items]
            if None not in names and len(set(names)) == len(names):
                return _Requirements({str(name): _normalize(item) for name, item in zip(names, items, strict=True)})
        return [_normalize(item, path) for item in items]
    if isinstance(value, float) and value != value:
        return ("float", "nan")
    return (type(value).__name__, value)


def _merge_maps(
    base: Mapping[str, object], ours: Mapping[str, object], theirs: Mapping[str, object], path: str
) -> dict[str, object]:
    merged: dict[str, object] = {}
    for key in dict.fromkeys([*base, *ours, *theirs]):
        value = _merge_values(
            base.get(key, _MISSING),
            ours.get(key, _MISSING),
            theirs.get(key, _MISSING),
            f"{path}.{key}" if path else key,
        )
        if value is not _MISSING:
            merged[key] = value
    return merged


def _merge_values(base: object, ours: object, theirs: object, path: str) -> object:
    if ours == theirs:
        return ours
    if ours == base:
        return theirs
    if theirs == base:
        return ours
    if isinstance(ours, dict) and isinstance(theirs, dict) and isinstance(base, dict | _Missing):
        base_map: dict[str, object] = {} if isinstance(base, _Missing) else base  # pyright: ignore[reportUnknownVariableType]
        return _merge_maps(base_map, ours, theirs, path)  # pyright: ignore[reportUnknownArgumentType]
    if (
        isinstance(ours, _Requirements)
        and isinstance(theirs, _Requirements)
        and isinstance(base, _Requirements | _Missing)
    ):
        base_names = {} if isinstance(base, _Missing) else base.by_name
        return _Requirements(_merge_maps(base_names, ours.by_name, theirs.by_name, path))
    raise TomlConflict(f"both sides changed {path or 'the file'}")


def semantic_merge(base: object, ours: object, theirs: object) -> object:
    """The three-way merge of three parsed TOML documents, normalized."""
    return _merge_values(_normalize(base), _normalize(ours), _normalize(theirs), "")


def _edits(base: list[str], side: list[str]) -> list[_Edit]:
    matcher = difflib.SequenceMatcher(None, base, side, autojunk=False)
    return [(i1, i2, tuple(side[j1:j2])) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal"]


def line_merge(base: list[str], ours: list[str], theirs: list[str], *, ours_first: bool = True) -> list[str]:
    """Apply both sides' line edits to base, which may be adjacent but not overlap.

    An insertion goes before a replacement at the same point. Two insertions
    at the same point go in ours' order first, or theirs' first if
    ``ours_first`` is false."""
    first, second = (ours, theirs) if ours_first else (theirs, ours)
    tagged = [(edit, 0) for edit in _edits(base, first)] + [(edit, 1) for edit in _edits(base, second)]
    tagged.sort(key=lambda item: (item[0][0], item[0][1], item[1]))
    out: list[str] = []
    position = 0
    previous: _Edit | None = None
    for edit, _ in tagged:
        start, end, lines = edit
        if previous is not None:
            if edit == previous:
                continue
            # Insertions sort before a replacement at the same point, so only
            # an edit that starts inside the previous one overlaps it.
            if start < previous[1]:
                raise TomlConflict(f"both sides changed line {start + 1}")
        out += base[position:start]
        out += lines
        position = end
        previous = edit
    out += base[position:]
    return out


def _parse(text: str, which: str) -> dict[str, object]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise TomlConflict(f"{which} isn't valid TOML: {error}") from error


def merge(base: str, ours: str, theirs: str) -> str:
    """The merged text of three versions of a TOML file, or raise TomlConflict."""
    wanted = semantic_merge(_parse(base, "the base"), _parse(ours, "ours"), _parse(theirs, "theirs"))
    base_lines, ours_lines, theirs_lines = (text.splitlines(keepends=True) for text in (base, ours, theirs))
    candidates = dict.fromkeys(
        "".join(line_merge(base_lines, ours_lines, theirs_lines, ours_first=ours_first)) for ours_first in (True, False)
    )
    for text in candidates:
        try:
            merged = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            continue
        if _normalize(merged) == wanted:
            return text
    raise TomlConflict("the line merge doesn't match the merge of the parsed files")
