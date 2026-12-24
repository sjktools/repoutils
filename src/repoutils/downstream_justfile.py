"""`downstream bump`'s updates to a downstream's justfile, kept apart from the command for length.

When bumping `repoutils` itself, `sync` reads the downstream's justfile with
`just --dump --dump-format json` (which evaluates no assignments or recipes),
applies safe text-only edits to bring it up to the new standard while keeping
`just --fmt --check` passing, verifies the result with `just --dump`, and
reports what changed and any remaining `check-justfile` problems.

Stdlib-only, like every repoutils module."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from repoutils import config
from repoutils.commands import check_justfile
from repoutils.commands.requirements_min_versions import normalize_package_name
from repoutils.justfile_standard import RECIPES, VARIABLE, VARIABLE_TEXT, Recipe

# The names `just` looks for in a directory, in any case.
JUSTFILE_NAMES = ("justfile", ".justfile")
# The package whose standard justfile `downstream bump` syncs.
PACKAGE = "repoutils"

_RECIPE_INDEX = {recipe.name: index for index, recipe in enumerate(RECIPES)}
# A keyword followed by `-` starts a recipe name, such as `set-up`, not a directive.
_DIRECTIVE_RE = re.compile(r"^(?:set|alias|export|unexport|eager)(?![\w-])|^(?:import|mod)\??(?:\s|$)")
_HEADER_NAME_RE = re.compile(r"^(@?)([A-Za-z_][A-Za-z0-9_-]*)(?=\s|:|$)")


@dataclass(frozen=True)
class Result:
    """The outcome of syncing a downstream's justfile."""

    path: str | None = None
    changes: tuple[str, ...] = ()
    remaining: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Block:
    """A top-level recipe block in the root justfile."""

    name: str
    comment_start: int
    header_start: int
    header_end: int
    end_line: int


def applies(package: str) -> bool:
    """Whether `downstream bump` for package should sync the downstream's justfile."""
    return normalize_package_name(package) == PACKAGE


def find_justfile(directory: Path) -> Path | None:
    """The justfile directly inside directory, or None if there isn't one.

    Never walks up to parent directories, as `downstream-bump` checks out the
    downstream inside the upstream's checkout.
    """
    if not directory.is_dir():
        return None
    for entry in sorted(directory.iterdir()):
        if entry.name.lower() in JUSTFILE_NAMES and entry.is_file():
            return entry
    return None


def _skip_quoted(text: str, start: int) -> int:
    """Advance past a single-quoted, double-quoted or backtick string starting at start."""
    delim = text[start]
    i = start + 1
    length = len(text)
    while i < length:
        if delim == '"' and text[i] == "\\":
            i += 2
            continue
        if text[i] == delim:
            return i + 1
        i += 1
    return i


def _scan_quotes(line: str, quote: str | None) -> str | None:
    """Update quote state across line, returning the delimiter of a string still open at its end, or None.

    Any just string can span lines, not only a triple-quoted one.
    """
    i = 0
    length = len(line)
    while i < length:
        if quote is not None:
            if quote in ('"', '"""') and line[i] == "\\":
                i += 2
                continue
            if line.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
            i += 1
            continue
        char = line[i]
        if char == "#":
            break
        if line.startswith(('"""', "'''", "```"), i):
            quote = line[i : i + 3]
            i += 3
            continue
        if char in ('"', "'", "`"):
            quote = char
        i += 1
    return quote


def _header_colon(line: str) -> int | None:
    """Index of the recipe header's separating `:`, or None if line isn't a recipe header."""
    i = 0
    length = len(line)
    depth = 0
    while i < length:
        char = line[i]
        if char == "#" and depth == 0:
            return None
        if char in ('"', "'", "`"):
            i = _skip_quoted(line, i)
            continue
        if char == "(":
            depth += 1
        elif char == ")" and depth > 0:
            depth -= 1
        elif char == ":" and depth == 0:
            if i + 1 < length and line[i + 1] == "=":
                return None
            return i
        i += 1
    return None


def _parse_blocks(lines: list[str]) -> list[_Block]:
    """Top-level recipe blocks in lines, skipping assignments, directives and multiline strings."""
    blocks: list[_Block] = []
    i = 0
    total = len(lines)
    pending_start: int | None = None
    open_quote: str | None = None
    in_continuation = False

    while i < total:
        line = lines[i]
        if open_quote is not None or in_continuation:
            open_quote = _scan_quotes(line, open_quote)
            in_continuation = open_quote is None and line.rstrip().endswith("\\")
            pending_start = None
            i += 1
            continue

        stripped = line.strip()
        if not stripped:
            pending_start = None
            i += 1
            continue

        if line.startswith(("#", "[")):
            if pending_start is None:
                pending_start = i
            i += 1
            continue

        if not line[0].isspace() and not _DIRECTIVE_RE.match(line):
            match = _HEADER_NAME_RE.match(line)
            if match is not None and _header_colon(line) is not None:
                comment_start = pending_start if pending_start is not None else i
                header_start = i
                header_end = i + 1
                while header_end < total and lines[header_end - 1].rstrip().endswith("\\"):
                    header_end += 1
                end_line = header_end
                cursor = header_end
                while cursor < total:
                    body_line = lines[cursor]
                    if body_line.startswith((" ", "\t")):
                        end_line = cursor + 1
                        cursor += 1
                    elif not body_line.strip():
                        cursor += 1
                    else:
                        break
                blocks.append(_Block(match.group(2), comment_start, header_start, header_end, end_line))
                pending_start = None
                i = end_line
                continue

        # Assignment, directive, or unrecognized top-level line.
        open_quote = _scan_quotes(line, None)
        in_continuation = open_quote is None and line.rstrip().endswith("\\")
        pending_start = None
        i += 1

    return blocks


def _split_deps(after_colon: str) -> tuple[list[str], str, str]:
    """Split a single-line recipe header's text after `:` into (prior_tokens, subsequent, comment)."""
    comment = ""
    deps_part = after_colon
    i = 0
    depth = 0
    while i < len(after_colon):
        char = after_colon[i]
        if char in ('"', "'", "`"):
            i = _skip_quoted(after_colon, i)
            continue
        if char == "(":
            depth += 1
        elif char == ")" and depth > 0:
            depth -= 1
        elif char == "#" and depth == 0:
            deps_part = after_colon[:i]
            comment = after_colon[i:].rstrip()
            break
        i += 1

    prior_str = deps_part
    subsequent = ""
    i = 0
    depth = 0
    while i < len(deps_part):
        char = deps_part[i]
        if char in ('"', "'", "`"):
            i = _skip_quoted(deps_part, i)
            continue
        if char == "(":
            depth += 1
        elif char == ")" and depth > 0:
            depth -= 1
        elif depth == 0 and deps_part.startswith("&&", i):
            before_ok = i == 0 or deps_part[i - 1].isspace()
            after_ok = i + 2 == len(deps_part) or deps_part[i + 2].isspace()
            if before_ok and after_ok:
                prior_str = deps_part[:i]
                subsequent = deps_part[i:].strip()
                break
        i += 1

    tokens: list[str] = []
    start: int | None = None
    i = 0
    depth = 0
    while i < len(prior_str):
        char = prior_str[i]
        if char in ('"', "'", "`"):
            if start is None:
                start = i
            i = _skip_quoted(prior_str, i)
            continue
        if char == "(":
            # just reads `a(b c)` as two dependencies, `a` and `(b c)`.
            if depth == 0:
                if start is not None:
                    tokens.append(prior_str[start:i])
                start = i
            depth += 1
        elif char == ")" and depth > 0:
            depth -= 1
            if depth == 0 and start is not None:
                tokens.append(prior_str[start : i + 1])
                start = None
        elif char.isspace() and depth == 0:
            if start is not None:
                tokens.append(prior_str[start:i])
                start = None
        else:
            if start is None:
                start = i
        i += 1
    if start is not None:
        tokens.append(prior_str[start:])

    return tokens, subsequent, comment


def _token_name(token: str) -> str:
    """The recipe name referenced by a dependency token, bare or parenthesized."""
    if token.startswith("(") and token.endswith(")"):
        inner = token[1:-1].strip()
        return inner.split(None, 1)[0] if inner else ""
    return token


def _head(lines: list[str]) -> list[str]:
    """The attribute lines and the header line of a recipe's lines, without its comments and body."""
    return [line.rstrip() for line in lines if line and not line.startswith(("#", " ", "\t"))]


def _can_replace(block: _Block, lines: list[str], recipe: Recipe, text: str) -> bool:
    """Whether block is an unmodified previous version of recipe that may be safely replaced.

    Its attributes and header must be those of text, the recipe's standard text.
    """
    if not recipe.previous_bodies or block.header_end != block.header_start + 1:
        return False
    if _head(lines[block.comment_start : block.header_end]) != _head(text.split("\n")):
        return False
    body_lines = tuple(line.strip() for line in lines[block.header_end : block.end_line] if line.strip())
    if body_lines and body_lines[0].startswith("#!"):
        return False
    return body_lines in recipe.previous_bodies


def _append(lines: list[str], new_lines: Sequence[str]) -> list[str]:
    """Return lines with new_lines at the end, after one blank line, dropping blank lines at the end of lines."""
    trimmed = list(lines)
    while trimmed and not trimmed[-1].strip():
        trimmed.pop()
    return [*trimmed, "", *new_lines] if trimmed else list(new_lines)


def _insert_recipe(lines: list[str], blocks: list[_Block], recipe: Recipe, text: str) -> list[str]:
    """Return lines with recipe's standard text inserted in RECIPES order, keeping single blank lines."""
    new_lines = text.rstrip("\n").split("\n")
    target_index = _RECIPE_INDEX[recipe.name]
    standard_blocks = [(b, _RECIPE_INDEX[b.name]) for b in blocks if b.name in _RECIPE_INDEX]

    preceding = [(b, idx) for b, idx in standard_blocks if idx < target_index]
    if preceding:
        pos = max(preceding, key=lambda pair: pair[1])[0].end_line
        insert = ["", *new_lines]
        if pos < len(lines) and lines[pos].strip():
            insert.append("")
        return lines[:pos] + insert + lines[pos:]

    following = [
        (b, idx)
        for b, idx in standard_blocks
        if idx > target_index and (recipe.name == "default" or b.name != "default")
    ]
    if following:
        pos = min(following, key=lambda pair: pair[1])[0].comment_start
        insert = [*new_lines, ""]
        if pos > 0 and lines[pos - 1].strip():
            insert.insert(0, "")
        return lines[:pos] + insert + lines[pos:]

    return _append(lines, new_lines)


def _insert_variable(lines: list[str]) -> list[str]:
    """Return lines with the standard repoutils variable before the first recipe, or at the end if there's none."""
    new_lines = VARIABLE_TEXT.rstrip("\n").split("\n")
    blocks = _parse_blocks(lines)
    if not blocks:
        return _append(lines, new_lines)
    pos = blocks[0].comment_start
    insert = [*new_lines, ""]
    if pos > 0 and lines[pos - 1].strip():
        insert.insert(0, "")
    return lines[:pos] + insert + lines[pos:]


def _add_dependencies(header: str, recipe: Recipe, missing: list[str]) -> str:
    """Insert missing dependencies into a single-line aggregate header in recipe.dependencies order."""
    colon = _header_colon(header)
    assert colon is not None
    prefix = header[: colon + 1]
    tokens, subsequent, comment = _split_deps(header[colon + 1 :])
    calls = dict(recipe.calls)
    dep_order = {name: idx for idx, name in enumerate(recipe.dependencies)}

    for dep in missing:
        dep_idx = dep_order[dep]
        token = calls.get(dep, dep)
        before = [
            i
            for i, existing in enumerate(tokens)
            if dep_order.get(_token_name(existing), -1) < dep_idx and _token_name(existing) in dep_order
        ]
        if before:
            tokens.insert(before[-1] + 1, token)
        else:
            after = [i for i, existing in enumerate(tokens) if dep_order.get(_token_name(existing), -1) > dep_idx]
            if after:
                tokens.insert(after[0], token)
            else:
                tokens.append(token)

    parts = [part for part in (" ".join(tokens), subsequent, comment) if part]
    return f"{prefix} {' '.join(parts)}" if parts else prefix


def sync(directory: Path, package: str, *, just: str = "just") -> Result:
    """Bring directory's justfile up to the standard when bumping repoutils.

    Returns a Result with the modified relative path (if any), bullet lines
    describing the changes made, and any remaining `check-justfile` problems.
    """
    if not applies(package):
        return Result()
    justfile_path = find_justfile(directory)
    if justfile_path is None:
        return Result()
    rel = justfile_path.relative_to(directory).as_posix()
    try:
        settings = check_justfile.Settings.from_config(directory)
    except config.ConfigError as error:
        return Result(remaining=(f"Couldn't read `[tool.repoutils.justfile]` settings: {error}",))
    if "check-justfile" in settings.omit:
        return Result()
    try:
        justfile = check_justfile.read_justfile(just, str(justfile_path))
    except RuntimeError as error:
        return Result(remaining=(f"Couldn't read `{rel}`: {error}",))
    if not justfile.resolve("check-justfile"):
        return Result()

    found, missing = check_justfile.problems(justfile, settings)
    more, _ = check_justfile.setup_problems(justfile, settings)
    initial_remaining = tuple(found + more)
    if not initial_remaining:
        return Result()

    if justfile_path.is_symlink():
        return Result(remaining=(f"`{rel}` is a symlink, so it was left as it is.", *initial_remaining))
    raw = justfile_path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        return Result(remaining=(f"Couldn't decode `{rel}` as UTF-8: {error}", *initial_remaining))
    eol = "\r\n" if "\r\n" in text else "\n"
    normalized = text.replace("\r\n", "\n")
    lines = normalized.split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    changes: list[str] = []
    outdated = [recipe for recipe in missing if justfile.resolve(recipe.name)]
    absent = [recipe for recipe in missing if not justfile.resolve(recipe.name)]

    # 1. Add the repoutils variable before the first recipe.
    if VARIABLE not in justfile.variables:
        lines = _insert_variable(lines)
        changes.append(f"- `{rel}`: add `{VARIABLE}` variable")

    # 2. Replace unmodified outdated standard recipes.
    for recipe in outdated:
        blocks_by_name = {block.name: block for block in _parse_blocks(lines)}
        block = blocks_by_name.get(recipe.name)
        text = settings.text(recipe)
        if block is not None and _can_replace(block, lines, recipe, text):
            replacement = text.rstrip("\n").split("\n")
            # Keep the recipe's own comment, which may say more than the standard one.
            comment = [line for line in lines[block.comment_start : block.header_start] if line.startswith("#")]
            if comment:
                while replacement[0].startswith("#"):
                    replacement.pop(0)
            lines = lines[: block.comment_start] + comment + replacement + lines[block.end_line :]
            changes.append(f"- `{rel}`: update `{recipe.name}` recipe")

    # 3. Add missing standard recipes in RECIPES order.
    for recipe in absent:
        blocks = _parse_blocks(lines)
        lines = _insert_recipe(lines, blocks, recipe, settings.text(recipe))
        changes.append(f"- `{rel}`: add `{recipe.name}` recipe")

    # 4. Add missing dependencies to existing aggregate recipes.
    for recipe in settings.standard():
        if not justfile.resolve(recipe.name):
            continue
        missing_deps = [dep for dep in settings.dependencies(recipe) if not justfile.reaches(recipe.name, dep)]
        if not missing_deps:
            continue
        blocks_by_name = {block.name: block for block in _parse_blocks(lines)}
        block = blocks_by_name.get(recipe.name)
        if block is None or block.header_end != block.header_start + 1:
            continue
        lines[block.header_start] = _add_dependencies(lines[block.header_start], recipe, missing_deps)
        changes.extend(f"- `{rel}`: add `{dep}` to `{recipe.name}`" for dep in missing_deps)

    if not changes:
        return Result(remaining=initial_remaining)

    updated_bytes = (eol.join(lines) + eol).encode("utf-8")
    justfile_path.write_bytes(updated_bytes)
    try:
        updated = check_justfile.read_justfile(just, str(justfile_path))
    except RuntimeError as error:
        justfile_path.write_bytes(raw)
        return Result(
            remaining=(
                f"Reverted `{rel}` because `just --dump` failed after editing: {error}",
                *initial_remaining,
            )
        )

    after_found, _ = check_justfile.problems(updated, settings)
    after_more, _ = check_justfile.setup_problems(updated, settings)
    return Result(path=rel, changes=tuple(changes), remaining=tuple(after_found + after_more))


def pr_notes(result: Result) -> list[str]:
    """Paragraphs for a bump pull request's body about justfile updates and remaining problems."""
    notes: list[str] = []
    if result.changes:
        notes.append(
            "Documentation describing the recipes (such as `AGENTS.md` and `README.md`) "
            "wasn't updated and is left for a person to update."
        )
    if result.remaining:
        items = "\n".join(f"- {problem}" for problem in result.remaining)
        notes.append(
            "Some `check-justfile` problems couldn't be fixed automatically, "
            f"so CI may fail until they're addressed by hand:\n\n{items}"
        )
    return notes
