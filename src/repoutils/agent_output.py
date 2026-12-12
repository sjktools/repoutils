"""Shared helpers for cleaning Antigravity (``agy``) Markdown output.

``implement-issue`` and ``review-pr`` use these helpers to extract a delimited
Markdown section from ``agy``'s response and rewrite local ``file://`` URLs
into repository-relative inline code spans."""

import itertools
import posixpath
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import unquote, urlparse

from repoutils import markdown

# The file:// URLs that rewrite_file_links rewrites: a link's, an autolink's and a bare one's.
# Code spans (which may wrap over a paragraph's lines), link reference definitions, images, HTML comments
# and HTML tags (whose attributes a code span would break) come first, so the URLs in them are left as they are.
_FILE_LINK_RE = re.compile(
    rf"{markdown.WRAPPED_CODE_RE.pattern}"
    r"|^ {0,3}\[[^\]]+\]:[^\n]*"
    r"|!\[[^\]]*\]\([^)]*\)"
    r"|<!--.*?-->"
    # An open tag as CommonMark defines it, so text such as "a<b and c>d" isn't one.
    r"|<[A-Za-z][A-Za-z0-9-]*"
    r"(?:\s+[A-Za-z_:][\w.:-]*(?:\s*=\s*(?:[^\s\"'=<>`]+|'[^']*'|\"[^\"]*\"))?)*\s*/?>"
    r"|\[(?P<label>[^\]]*)\]\((?P<url>(?i:file)://(?:[^()\s]|\([^()\s]*\))+)\)"
    r"|<(?P<autolink>(?i:file)://[^>\s]+)>"
    r"|(?<![\w<])(?P<bare>(?i:file)://[^\s<>()`]+)",
    re.DOTALL | re.MULTILINE,
)
# Punctuation that ends a sentence after a bare URL, rather than ending the URL.
_TRAILING_PUNCTUATION = ".,:;!?'\"*_~"


def _code_span(text: str) -> str:
    """``text`` as an inline code span, fenced by more backticks than any run of them in it."""
    longest = max((len(run) for run in re.findall("`+", text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _repo_path(url: str, work_dirs: Sequence[Path]) -> str | None:
    """The repository-relative path (with its fragment) that a ``file://`` URL inside ``work_dirs`` names."""
    parsed = urlparse(url)
    if parsed.netloc.lower() not in {"", "localhost"}:
        return None
    # Normalized, so a path that climbs out of the working copy with ".." isn't inside it.
    path = Path(posixpath.normpath(unquote(parsed.path)))
    for base in work_dirs:
        try:
            rel = path.relative_to(base)
        except ValueError:
            continue
        return f"{rel.as_posix()}#{parsed.fragment}" if parsed.fragment else rel.as_posix()
    return None


def _rewrite_link_match(match: re.Match[str], work_dirs: Sequence[Path]) -> str:
    if (url := match.group("url")) is not None:
        target = _repo_path(url, work_dirs)
        if target is None:
            return match.group(0)
        label = match.group("label")
        if target == ".":
            return label or "`.`"
        # A label that only names the file adds nothing to its path.
        if label.strip("` ") in {"", target, posixpath.basename(target.partition("#")[0])}:
            return _code_span(target)
        return f"{label} ({_code_span(target)})"
    if (url := match.group("autolink")) is not None:
        target = _repo_path(url, work_dirs)
        return match.group(0) if target is None else _code_span(target)
    if (url := match.group("bare")) is not None:
        trimmed = url.rstrip(_TRAILING_PUNCTUATION)
        target = _repo_path(trimmed, work_dirs)
        return match.group(0) if target is None else _code_span(target) + url[len(trimmed) :]
    return match.group(0)


def rewrite_file_links(text: str, work_dirs: Sequence[Path]) -> str:
    """Rewrite Markdown links, autolinks and bare URLs to ``file://`` paths inside ``work_dirs``
    as repository-relative inline code, outside code fences and code spans."""
    if not work_dirs:
        return text
    out: list[str] = []
    # A paragraph at a time, as a code span can't run past one.
    lines = markdown.fenced(text.splitlines(keepends=True))
    for kept, group in itertools.groupby(lines, key=lambda item: item[1] or not item[0].strip()):
        chunk = "".join(line for line, _ in group)
        out.append(chunk if kept else _FILE_LINK_RE.sub(lambda match: _rewrite_link_match(match, work_dirs), chunk))
    return "".join(out)


def extract_delimited_section(text: str, start_marker: str, end_marker: str, *, target_label: str) -> str:
    """Return the section between the last ``start_marker`` line and the first
    ``end_marker`` line after it, or ``text`` unchanged, with a warning, if no start marker appears.

    Markers in a code fence don't count, unless no start marker lies outside one,
    as an unclosed fence in agy's commentary would otherwise hide the section's markers."""
    lines = text.splitlines()
    fenced_lines = list(markdown.fenced(lines))
    for marked in (fenced_lines, [(line, False) for line in lines]):
        starts = [
            index for index, (line, in_fence) in enumerate(marked) if not in_fence and line.strip() == start_marker
        ]
        if starts:
            start = starts[-1]
            for index in range(start + 1, len(marked)):
                line, in_fence = marked[index]
                if not in_fence and line.strip() == end_marker:
                    return "\n".join(lines[start + 1 : index])
            return "\n".join(lines[start + 1 :])
    print(
        f"agy's output has no {start_marker} line, so all of it goes into the {target_label}.",
        file=sys.stderr,
    )
    return text
