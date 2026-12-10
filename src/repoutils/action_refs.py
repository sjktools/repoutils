"""Scanning, checking and fixing of remote ``uses:`` references in workflows and
local composite actions, shared by ``check-pins`` and ``downstream bump``.

Every remote ``uses:`` reference to the same repository across
``.github/workflows/*.y*ml`` and ``.github/actions/**/action.y*ml`` must use
the same ref, as a ref names a commit of the whole repository, whichever of
its actions a step uses. ``fix`` moves outdated version refs in composite actions to the
newest version ref, leaving workflow files untouched because ``/autofix`` and
``dependabot-push`` do not push changes under ``.github/workflows`` other than
``actions.lock``.
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

# A `uses:` line, as a step's key or a job's (a reusable workflow), whose ref
# is followed by nothing but a comment. The key may be quoted, as YAML allows.
_USES_RE = re.compile(
    r"""^\s*(?:-\s+)?(?P<key_quote>["']?)uses(?P=key_quote)\s*:\s*(?P<quote>["']?)"""
    r"""(?P<action>(?P<repo>[^/@\s"'#]+/[^/@\s"'#]+)(?:/[^@\s"'#]*)?)@(?P<ref>[^@\s"'#]+)(?P=quote)"""
    r"""\s*(?:#.*)?$"""
)
# A key whose value is a block scalar, such as `run: |`, whose lines follow,
# indented further than the key itself, which is after any `- ` that starts a
# sequence item. A sibling key, such as a step's `uses:`, is at the key's own
# indent. The key may be quoted, as in `"run": |`.
_BLOCK_RE = re.compile(
    r"""^(?P<indent>\s*(?:-\s+)?)(?:"[^"]*"|'[^']*'|[^\s#'"][^#]*?)\s*:\s*[|>][-+0-9]*\s*(?:#.*)?$"""
)
# A plain dotted numeric version ref, with an optional leading `v`.
_VERSION_RE = re.compile(r"^v?(?P<version>\d+(?:\.\d+)*)$")


@dataclass(frozen=True)
class Use:
    """A remote `uses:` line in a workflow or local composite action."""

    # The file, relative to the repository root, and its line, from 1.
    file: str
    line: int
    action: str
    ref: str

    @property
    def repo(self) -> str:
        """The action's repository, `owner/repo`, in lower case, as GitHub's
        names are case-insensitive."""
        return "/".join(self.action.split("/", 2)[:2]).lower()

    @property
    def where(self) -> str:
        """The file and line, with the action too if it is in a subdirectory
        of its repository."""
        if self.action.lower() == self.repo:
            return f"{self.file}:{self.line}"
        return f"{self.action} at {self.file}:{self.line}"


@dataclass(frozen=True)
class FixResult:
    """What ``fix`` changed and what it left for a person to update."""

    files: list[str]
    count: int
    skipped: list[str]


def workflow_files(root: Path) -> list[Path]:
    """The workflows, and the local composite actions they use, whose steps the
    checks read: .github/workflows/*.y*ml and .github/actions/**/action.y*ml."""
    github = root / ".github"
    return sorted([*(github / "workflows").glob("*.y*ml"), *(github / "actions").glob("**/action.y*ml")])


def _lines(path: Path, root: Path | None = None) -> list[str]:
    # newline="" keeps the file's own line endings, so the line numbers match move()'s.
    try:
        with path.open(encoding="utf-8", newline="") as f:
            return f.read().splitlines(keepends=True)
    except UnicodeDecodeError as error:
        where = path.relative_to(root).as_posix() if root is not None else str(path)
        raise ValueError(f"{where}: not valid UTF-8") from error


def _outside_blocks(lines: list[str]) -> list[tuple[int, str]]:
    """Each line, from 1, without its line ending, that isn't in a block scalar,
    such as a `run: |` script, whose text could read as a `uses:`."""
    found: list[tuple[int, str]] = []
    block: int | None = None
    for number, line in enumerate(lines, 1):
        body = line.rstrip("\r\n")
        if block is not None and (not body.strip() or len(body) - len(body.lstrip()) > block):
            continue
        block = None
        if match := _BLOCK_RE.match(body):
            block = len(match["indent"])
        found.append((number, body))
    return found


def all_uses(root: Path) -> list[Use]:
    """Every remote `uses:` in root's workflows and local composite actions,
    in file and line order."""
    found: list[Use] = []
    for path in workflow_files(root):
        where = path.relative_to(root).as_posix()
        for number, line in _outside_blocks(_lines(path, root)):
            match = _USES_RE.match(line)
            if match is not None:
                found.append(Use(where, number, match["action"], match["ref"]))
    return found


def move(root: Path, updates: list[tuple[Use, str]], *, reason: str = "updating action refs") -> list[str]:
    """Set the ref of each `uses:` in updates to its new ref, changing nothing
    else, and return the files that changed, relative to root. Raises
    RuntimeError, with no file changed, if a line has changed since it was
    read."""
    files: dict[str, list[str]] = {}
    for use, ref in updates:
        lines = files.setdefault(use.file, _lines(root / use.file, root))
        line = lines[use.line - 1] if use.line <= len(lines) else ""
        body = line.rstrip("\r\n")
        match = _USES_RE.match(body)
        if match is None or (match["action"], match["ref"]) != (use.action, use.ref):
            raise RuntimeError(f"{root / use.file}:{use.line} changed while {reason}")
        start, end = match.span("ref")
        lines[use.line - 1] = body[:start] + ref + body[end:] + line[len(body) :]
    for file, lines in files.items():
        with (root / file).open("w", encoding="utf-8", newline="") as f:
            f.write("".join(lines))
    return sorted(files)


def version_key(ref: str) -> tuple[int, ...] | None:
    """Numeric comparison key for a version ref such as ``v10.4.1``, ``v7`` or
    ``10.4.0``, with trailing zeros stripped, or None if ref isn't a plain
    dotted numeric version."""
    match = _VERSION_RE.fullmatch(ref)
    if match is None:
        return None
    parts = [int(part) for part in match["version"].split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _sort_refs(refs: set[str]) -> list[str]:
    keys = {ref: version_key(ref) for ref in refs}
    if all(key is not None for key in keys.values()):
        return sorted(refs, key=lambda ref: (keys[ref] or (), ref))
    return sorted(refs)


def _newest_version(action: str, refs: list[str]) -> tuple[str | None, str | None]:
    """The uniquely newest version ref in refs, or (None, reason) if refs can't
    be ordered unambiguously as versions."""
    non_versions = [ref for ref in refs if version_key(ref) is None]
    if non_versions:
        return None, f"skipping {action}: non-version ref ({', '.join(non_versions)})"
    if len({ref.startswith("v") for ref in refs}) > 1:
        return None, f"skipping {action}: refs mix 'v'-prefixed and unprefixed versions ({', '.join(refs)})"
    keyed = [(key, ref) for ref in refs if (key := version_key(ref)) is not None]
    best_key = max(key for key, _ in keyed)
    best_refs = [ref for key, ref in keyed if key == best_key]
    if len(best_refs) > 1:
        return None, f"skipping {action}: ambiguous newest version ({', '.join(best_refs)})"
    return best_refs[0], None


def mismatches(root: Path) -> dict[str, list[Use]]:
    """Repositories whose actions root's workflows and local composite actions
    reference at more than one ref, keyed by Use.repo."""
    by_action: dict[str, list[Use]] = defaultdict(list)
    for use in all_uses(root):
        by_action[use.repo].append(use)
    return {action: uses for action, uses in sorted(by_action.items()) if len({use.ref for use in uses}) > 1}


def check(root: Path) -> list[str]:
    """Each repository whose actions workflows and local composite actions
    reference at more than one ref."""
    problems: list[str] = []
    for action, uses in mismatches(root).items():
        by_ref: dict[str, list[str]] = defaultdict(list)
        for use in uses:
            by_ref[use.ref].append(use.where)
        parts = [f"{ref} ({', '.join(by_ref[ref])})" for ref in _sort_refs(set(by_ref))]
        problems.append(f"{action} uses multiple refs: {', '.join(parts)}")
    return problems


def fix(root: Path) -> FixResult:
    """Move outdated version refs in local composite actions
    (`.github/actions/**/action.y*ml`) to the newest version ref used for that
    action's repository, leaving workflow files untouched."""
    updates: list[tuple[Use, str]] = []
    skipped: list[str] = []
    for action, uses in mismatches(root).items():
        refs = _sort_refs({use.ref for use in uses})
        newest, reason = _newest_version(action, refs)
        if newest is None:
            assert reason is not None
            skipped.append(reason)
            continue
        outdated = [use for use in uses if use.ref != newest]
        workflow_outdated = [use for use in outdated if not use.file.startswith(".github/actions/")]
        for use in outdated:
            if use.file.startswith(".github/actions/"):
                updates.append((use, newest))
        if workflow_outdated:
            where = ", ".join(f"{use.where} ({use.ref})" for use in workflow_outdated)
            skipped.append(f"skipping {action} in workflow files (update to {newest} by hand): {where}")
    files = move(root, updates) if updates else []
    return FixResult(files=files, count=len(updates), skipped=skipped)
