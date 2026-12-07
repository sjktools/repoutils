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

The check reads inline links and images, and link reference definitions whose
label is on one line, outside code fences, code spans and HTML comments. It
skips a target with a scheme (such as ``https:`` or ``mailto:``) or a host
(``//``), and the ``#`` part of a link to a file that
isn't Markdown, or of a link with a query, such as ``?plain=1#L10``, as both
are line links.

A file that can't be read (one that isn't valid UTF-8, for example) is
reported, and fails the check.
"""

import argparse
import html
import os
import re
import unicodedata
from pathlib import Path
from urllib.parse import unquote

from repoutils import config
from repoutils.docstrings import summary
from repoutils.markdown import INLINE_CODE_RE, UnreadableError, fence_marker, read_text

DEFAULT_FILES = ["AGENTS.md", "README.md", "docs/**/*.md"]
MARKDOWN_SUFFIXES = (".md", ".markdown")

# A link destination: characters, backslash escapes such as "\\(", and one level of balanced
# parentheses, as in "guide(v2).md".
_DESTINATION = r"(?:\\.|[^\s()\\]|\((?:\\.|[^\s()\\])*\))+"
# A backslash escape of ASCII punctuation, which stands for the punctuation itself.
_ESCAPE_RE = re.compile(r"\\([!-/:-@\[-`{-~])")
# An inline link's or image's target: a "[" after no backslash or an escaped one, and its text
# (which may hold one level of brackets, and run over a paragraph's lines), then "](", the target
# in angle brackets or a destination, and an optional title.
_INLINE_RE = re.compile(
    r"(?<!\\)(?:\\\\)*\[(?:(?!\n[ \t]*\n)[^\[\]]|\[[^\[\]]*\])*?\]\(\s*(?:<([^>\n]*)>|("
    + _DESTINATION
    + r"))(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)"
)
# A link reference definition's target; not a footnote's ([^1]: text).
_DEFINITION_RE = re.compile(r"^ {0,3}\[(?!\^)[^\]]+\]:[ \t]*(?:<([^>\n]*)>|(\S+))")
_SCHEME_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*:")
_ATX_RE = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
# An HTML tag, which may run over lines, and each attribute in it in turn, with its value quoted or
# not, so that text inside one attribute's quoted value isn't read as another attribute.
_HTML_TAG_RE = re.compile(
    r"<[a-zA-Z][-a-zA-Z0-9]*((?:\s+[^\s\"'>/=]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?)*)\s*/?>"
)
_HTML_ATTRIBUTE_RE = re.compile(r"\s+([^\s\"'>/=]+)(?:\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'=<>`]+)))?")
# A code span, which may run over the lines of one paragraph, but not over a blank line.
_CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`)((?:(?!\n[ \t]*\n).)+?)(?<!`)\1(?!`)", re.DOTALL)
_LINK_TEXT_RE = re.compile(r"!?\[([^\]]*)\](?:\((?:\\.|[^()\\]|\((?:\\.|[^()\\])*\))*\)|\[[^\]]*\])")
_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
# Emphasis underscores: a run at the start or end of a word, not one inside it, as in "snake_case".
_EMPHASIS_UNDERSCORE_RE = re.compile(r"(?<!\w)_+|_+(?!\w)")


def _blank(match: re.Match[str]) -> str:
    return re.sub(r"[^\n]", " ", match[0])


def _uncommented(line: str, in_comment: bool, fill: str) -> tuple[str, bool]:
    """The line with each character of its comments made fill (" " keeps the columns, "" removes them),
    and whether a comment is still open at its end. A "<!--" in a code span doesn't open a comment."""
    kept = []
    while line:
        if in_comment:
            end = line.find("-->")
            if end < 0:
                kept.append(fill * len(line))
                break
            kept.append(fill * (end + 3))
            line, in_comment = line[end + 3 :], False
        else:
            start = INLINE_CODE_RE.sub(lambda m: " " * len(m[0]), line).find("<!--")
            if start < 0:
                kept.append(line)
                break
            kept.append(line[:start] + fill * 4)
            line, in_comment = line[start + 4 :], True
    return "".join(kept), in_comment


def _prose(text: str, *, mask_code: bool) -> list[str]:
    """The text's lines, with code fences' lines and comments blanked, and code spans too if mask_code.
    Without mask_code, comments are removed rather than blanked, as a heading's text is read without them.

    A fence marker inside a comment doesn't open a fence, and a comment marker inside a fence doesn't open a comment.
    """
    lines: list[str] = []
    fence: tuple[str, int] | None = None
    in_comment = False
    for line in text.splitlines():
        marker = fence_marker(line)
        if fence is not None:
            if marker and marker[0] == fence[0] and marker[1] >= fence[1] and not line.strip().strip(fence[0]):
                fence = None
            lines.append("")
        elif marker is not None and not in_comment:
            fence = marker
            lines.append("")
        else:
            uncommented, in_comment = _uncommented(line, in_comment, " " if mask_code else "")
            lines.append(uncommented)
    joined = "\n".join(lines)
    if mask_code:
        joined = _CODE_SPAN_RE.sub(_blank, joined)
    return joined.split("\n")


def _slug(heading: str) -> str:
    """GitHub's anchor for a heading's Markdown text, before a repeat's number is added."""
    parts = []
    # Code keeps its text as it is; the rest loses its link syntax, tags, emphasis and character references.
    for index, part in enumerate(INLINE_CODE_RE.split(heading)):
        if index % 3 == 2:
            parts.append(part)
        elif index % 3 == 0:
            part = _TAG_RE.sub("", _LINK_TEXT_RE.sub(r"\1", part))
            parts.append(html.unescape(_EMPHASIS_UNDERSCORE_RE.sub("", part.replace("*", ""))))
    text = "".join(parts).lower()
    kept = "".join(c for c in text if c.isalnum() or c in " -_" or unicodedata.category(c)[0] == "M")
    return kept.replace(" ", "-")


def anchors(text: str) -> set[str]:
    """The anchors that GitHub gives the Markdown text: its headings' and its HTML ``id`` and ``name`` attributes'."""
    found: set[str] = set()
    counts: dict[str, int] = {}
    # A tag's attributes may run over its lines.
    for tag in _HTML_TAG_RE.finditer("\n".join(_prose(text, mask_code=True))):
        for match in _HTML_ATTRIBUTE_RE.finditer(tag[1]):
            value = next((value for value in match.groups()[1:] if value is not None), None)
            if match[1].lower() in ("id", "name") and value is not None:
                found.add(value)
    for line in _prose(text, mask_code=False):
        heading = _ATX_RE.match(line)
        if heading is None:
            continue
        # As GitHub does: a repeat takes the next number whose anchor no heading has yet.
        base = slug = _slug(heading[2] or "")
        count = counts.get(base, 0)
        if base in counts:
            while True:
                count += 1
                slug = f"{base}-{count}"
                if slug not in counts:
                    break
        counts[slug] = 0
        counts[base] = count
        found.add(slug)
    return found


def targets(text: str) -> list[tuple[int, str]]:
    """Each link target in the Markdown text, outside code fences, code spans and comments, with its line number."""
    lines = _prose(text, mask_code=True)
    found = []
    for number, line in enumerate(lines, 1):
        definition = _DEFINITION_RE.match(line)
        if definition:
            found.append((number, definition[1] if definition[1] is not None else definition[2]))
    # A link's text may run over its paragraph's lines, so links are found in the whole text, at the line of the target.
    joined = "\n".join(lines)
    for match in _INLINE_RE.finditer(joined):
        group = 1 if match[1] is not None else 2
        found.append((joined.count("\n", 0, match.start(group)) + 1, match[group]))
    return sorted(found, key=lambda target: target[0])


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
        path_part, _, fragment = _ESCAPE_RE.sub(r"\1", target).partition("#")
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
