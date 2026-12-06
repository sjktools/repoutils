"""Check that relative links in Markdown files point at files that exist, and
at headings that exist.

The files are ``[tool.repoutils.links]``'s ``files`` (default ``AGENTS.md``,
``README.md`` and ``docs/**/*.md``), which can be glob patterns; a missing one
is skipped.

A link's target is resolved from the directory of the file that has the link,
or from the current directory for a target that starts with ``/``, as GitHub
does. A target with a ``#heading`` part must name a heading of the Markdown
file it points at, or of the file it is in for a bare ``#heading``. The
heading's anchor is the one GitHub makes: the heading's text in lower case,
with punctuation removed and spaces made hyphens, and ``-1``, ``-2`` and so on
added to a repeated one. An HTML ``id`` or ``name`` attribute is an anchor too.

The check reads inline links and images, and link reference definitions, outside
code fences and code spans. It skips a target with a scheme (such as ``https:``
or ``mailto:``) or a host (``//``), and the ``#`` part of a link to a file that
isn't Markdown, or of a link with a query, such as ``?plain=1#L10``, as both
are line links.

A file that can't be read (one that isn't valid UTF-8, for example) is
reported, and fails the check.
"""

import argparse
import os
import re
import unicodedata
from pathlib import Path
from urllib.parse import unquote

from repoutils import config
from repoutils.docstrings import summary
from repoutils.markdown import INLINE_CODE_RE, UnreadableError, read_text, unfenced_lines

DEFAULT_FILES = ["AGENTS.md", "README.md", "docs/**/*.md"]
MARKDOWN_SUFFIXES = (".md", ".markdown")

# An inline link's or image's target, after "](": in angle brackets, or up to a space or ")", then an optional title.
_INLINE_RE = re.compile(r"\]\(\s*(?:<([^>\n]*)>|([^\s)]+))(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)")
# A link reference definition's target; not a footnote's ([^1]: text).
_DEFINITION_RE = re.compile(r"^ {0,3}\[(?!\^)[^\]]+\]:[ \t]*(?:<([^>\n]*)>|(\S+))")
_SCHEME_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*:")
_ATX_RE = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_HTML_ID_RE = re.compile(r"<[a-zA-Z][^>]*?\s(?:id|name)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_LINK_TEXT_RE = re.compile(r"!?\[([^\]]*)\](?:\([^)]*\)|\[[^\]]*\])")
_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")


def _slug(heading: str) -> str:
    """GitHub's anchor for a heading's Markdown text, before a repeat's number is added."""
    text = INLINE_CODE_RE.sub(lambda m: m[2], heading)
    text = _LINK_TEXT_RE.sub(r"\1", text)
    text = _TAG_RE.sub("", text).replace("*", "").lower()
    kept = "".join(c for c in text if c.isalnum() or c in " -_" or unicodedata.category(c)[0] == "M")
    return kept.replace(" ", "-")


def anchors(text: str) -> set[str]:
    """The anchors that GitHub gives the Markdown text: its headings' and its HTML ``id`` and ``name`` attributes'."""
    found: set[str] = set()
    counts: dict[str, int] = {}
    for _, line in unfenced_lines(_COMMENT_RE.sub(lambda m: "\n" * m[0].count("\n"), text)):
        for match in _HTML_ID_RE.finditer(line):
            found.add(match[1] if match[1] is not None else match[2])
        heading = _ATX_RE.match(line)
        if heading is None:
            continue
        slug = _slug(heading[2] or "")
        count = counts.get(slug, 0)
        counts[slug] = count + 1
        found.add(f"{slug}-{count}" if count else slug)
    return found


def targets(text: str) -> list[tuple[int, str]]:
    """Each link target in the Markdown text, outside code fences, code spans and comments, with its line number."""
    found = []
    blanked = _COMMENT_RE.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)
    for number, line in unfenced_lines(blanked):
        line = INLINE_CODE_RE.sub(lambda m: " " * len(m[0]), line)
        definition = _DEFINITION_RE.match(line)
        if definition:
            found.append((number, definition[1] if definition[1] is not None else definition[2]))
        for match in _INLINE_RE.finditer(line):
            found.append((number, match[1] if match[1] is not None else match[2]))
    return found


class _Checker:
    def __init__(self) -> None:
        self.anchors: dict[Path, set[str] | UnreadableError] = {}

    def anchors_of(self, path: Path) -> set[str] | UnreadableError:
        key = path.resolve()
        if key not in self.anchors:
            try:
                self.anchors[key] = anchors(read_text(str(path)))
            except UnreadableError as error:
                self.anchors[key] = error
        return self.anchors[key]

    def problem(self, source: str, target: str) -> str | None:
        """What's wrong with the link to target in the file source, if anything."""
        if target.startswith("//") or _SCHEME_RE.match(target):
            return None
        path_part, _, fragment = target.partition("#")
        path_part, query, _ = path_part.partition("?")
        path_part = unquote(path_part)
        if path_part:
            path = Path(path_part.lstrip("/")) if path_part.startswith("/") else Path(source).parent / path_part
            if not path.exists():
                return f"{target}: {os.path.normpath(path)} does not exist"
        else:
            path = Path(source)
        if not fragment or query or not path.is_file() or path.suffix.lower() not in MARKDOWN_SUFFIXES:
            return None
        found = self.anchors_of(path)
        if isinstance(found, UnreadableError):
            return f"{target}: {found}"
        if unquote(fragment) not in found:
            return f"{target}: {os.path.normpath(path)} has no heading or anchor #{unquote(fragment)}"
        return None


def files() -> list[str]:
    """The files to check, from config."""
    table = config.section("links")
    return config.expand_globs(config.string_list(table, "files", DEFAULT_FILES, "[tool.repoutils.links]"))


def main(paths: list[str] | None = None) -> int:
    if paths is None:
        paths = [path for path in files() if Path(path).is_file()]
    checker = _Checker()
    failures = []
    for path in paths:
        try:
            text = read_text(path)
        except UnreadableError as error:
            failures.append(str(error))
            continue
        for number, target in targets(text):
            problem = checker.problem(path, target)
            if problem:
                failures.append(f"{path}:{number}: {problem}")
    if failures:
        print("Link check failed:")
        for failure in failures:
            print(f"- {failure}")
        return 1
    print(f"{', '.join(paths)}: no broken relative links." if paths else "No Markdown files to check for links.")
    return 0


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-links", description=summary(__doc__))
    parser.add_argument("files", nargs="*", metavar="FILE", help="files to check (default: configured files)")
    args = parser.parse_args(argv)
    for path in args.files:
        if not Path(path).is_file():
            parser.error(f"{path} is not a file")
    return main(args.files or None)
