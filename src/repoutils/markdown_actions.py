"""Find and update pinned references to GitHub composite actions in Markdown
files, of the form ``owner/repo/.github/actions/<action>@v<version>``.

Shared by ``check-pins`` (to check and ``--fix`` references against
``uv.lock``) and ``downstream bump`` (to update them alongside workflow
``uses:`` lines). Stdlib-only, like every repoutils module.
"""

import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from repoutils import checkout

# Matches owner/repo/.github/actions/<action>@v<version> in Markdown prose or code.
# Leaves placeholders (@v<version>), branches (@main), SHAs and suffixed versions
# (@v0.5.6-rc1, @v0.5.6.dev1, @v0.5.6+local, @v0.5/topic) untouched, while still matching a ref before a
# sentence-ending period.
_ACTION_REF_RE = re.compile(
    r"""(?<![A-Za-z0-9._/-])"""
    r"""(?P<action>(?P<repo>[A-Za-z0-9](?:-?[A-Za-z0-9])*/[A-Za-z0-9._-]+)/\.github/actions/[^/@\s"'`<>()\[\]]+)"""
    r"""@(?P<ref>v(?P<version>[0-9]+(?:\.[0-9]+)*))"""
    r"""(?![0-9A-Za-z_+/-]|\.[0-9A-Za-z])"""
)


@dataclass(frozen=True)
class Reference:
    """A pinned reference to a composite action in a Markdown file."""

    # The file, relative to root as a POSIX path, and its 1-based line number.
    file: str
    line: int
    # Start and end offsets of `ref` (e.g. `v0.5.5`) within the line.
    span: tuple[int, int]
    action: str
    # Lowercased `owner/repo`.
    repo: str
    ref: str
    version: str
    # The whole line, without its line ending, as it was read.
    text: str


def markdown_files(root: Path) -> list[Path]:
    """The Markdown files under root to inspect: Git-tracked ``*.md`` files
    when root is in a Git work tree, or else every non-symlink ``*.md`` file
    under root."""
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z", "--", "*.md"],
            cwd=root,
            env=checkout.git_env(),
            check=True,
            capture_output=True,
        ).stdout
    except (FileNotFoundError, subprocess.CalledProcessError):
        return sorted(p for p in root.rglob("*.md") if p.is_file() and not p.is_symlink())
    paths: list[Path] = []
    for raw in listed.split(b"\0"):
        if not raw:
            continue
        path = root / raw.decode("utf-8", errors="surrogateescape")
        if path.is_file() and not path.is_symlink():
            paths.append(path)
    return sorted(paths)


def _read_lines(path: Path, rel: str) -> list[str]:
    try:
        with path.open(encoding="utf-8", newline="") as f:
            return f.read().splitlines(keepends=True)
    except UnicodeDecodeError as e:
        raise ValueError(f"{rel}: not valid UTF-8: {e}") from e


def references(root: Path, repos: set[str] | None = None) -> list[Reference]:
    """Every pinned composite-action reference in root's Markdown files, in
    file and line order. When ``repos`` is given, only references whose
    lowercased ``owner/repo`` is in ``repos`` are returned."""
    wanted = {repo.lower() for repo in repos} if repos is not None else None
    found: list[Reference] = []
    for path in markdown_files(root):
        rel = path.relative_to(root).as_posix()
        for number, raw in enumerate(_read_lines(path, rel), 1):
            line = raw.rstrip("\r\n")
            for match in _ACTION_REF_RE.finditer(line):
                repo = match["repo"].lower()
                if wanted is not None and repo not in wanted:
                    continue
                found.append(
                    Reference(
                        file=rel,
                        line=number,
                        span=match.span("ref"),
                        action=match["action"],
                        repo=repo,
                        ref=match["ref"],
                        version=match["version"],
                        text=line,
                    )
                )
    return found


def replace(root: Path, updates: list[tuple[Reference, str]]) -> list[str]:
    """Rewrite each reference in ``updates`` to its new ref, changing nothing
    else, and return the sorted POSIX paths of files that changed. Raises
    RuntimeError, with no file changed, if a line has changed since
    ``references()`` read it."""
    by_file: dict[str, dict[int, list[tuple[Reference, str]]]] = defaultdict(lambda: defaultdict(list))
    for ref, new_ref in updates:
        if ref.ref != new_ref:
            by_file[ref.file][ref.line].append((ref, new_ref))
    prepared: dict[str, list[str]] = {}
    for rel, by_line in by_file.items():
        lines = _read_lines(root / rel, rel)
        for number, line_updates in by_line.items():
            if number > len(lines):
                raise RuntimeError(f"{root / rel}:{number} changed while updating action references")
            raw = lines[number - 1]
            body = raw.rstrip("\r\n")
            ending = raw[len(body) :]
            if any(ref.text != body for ref, _ in line_updates):
                raise RuntimeError(f"{root / rel}:{number} changed while updating action references")
            # Replace right-to-left so earlier column spans stay valid.
            for ref, new_ref in sorted(line_updates, key=lambda item: item[0].span[0], reverse=True):
                start, end = ref.span
                body = body[:start] + new_ref + body[end:]
            lines[number - 1] = body + ending
        prepared[rel] = lines
    for rel, lines in prepared.items():
        with (root / rel).open("w", encoding="utf-8", newline="") as f:
            f.write("".join(lines))
    return sorted(prepared)
