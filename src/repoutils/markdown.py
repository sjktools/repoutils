"""Markdown reading the prose checks share: skipping code fences, and pulling
the prose sentences, or the prose lines, out of a document.

It reads Markdown the way a README uses it, by line and by regular expression,
not as a full CommonMark parser.
"""

import itertools
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

# A code span: a run of backticks, then the shortest text up to a run of the same length; an unmatched run is literal.
INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
# What a code span becomes in a sentence's text: one word, whatever the code was.
CODE = "CODE"

# What stands for each character of a comment when a line keeps its columns: not a space, and not ``_FENCE``.
MASK = "\x01"

# A code span that may run over a paragraph's wrapped lines.
WRAPPED_CODE_RE = re.compile(INLINE_CODE_RE.pattern, re.DOTALL)
# What stands for a code fence while a document's lines are read: no comment
# runs over it, and it ends a paragraph.
_FENCE = "\0"
_COMMENT_RE = re.compile(r"<!--[^\0]*?-->")
# A list item: its number, if it has one, and its text.
_LIST_ITEM_RE = re.compile(r"(?:[-*+]|(\d+)[.)])\s+(.*)")
_RULE_RE = re.compile(r"[-*_=\s]{3,}")
_HTML_RE = re.compile(r"</?([a-zA-Z][a-zA-Z0-9-]*)(?=[\s/>]|$)")
# Tags that mark up words inside a sentence; a line that starts with any other tag is an HTML block.
_INLINE_TAGS = frozenset(
    "a abbr b bdi bdo big br cite code data del dfn em font i img ins kbd mark q s samp small span strike"
    " strong sub sup time tt u var wbr".split()
)
# Tags whose HTML block runs until its closing tag, even over blank lines; any other HTML block ends at a blank line.
_RAW_TAGS = frozenset({"pre", "script", "style", "textarea"})
_LINK_DEFINITION_RE = re.compile(r"\[[^\]]+\]:\s")
_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]*)\](?:\([^)]*\)|\[[^\]]*\])")
_AUTOLINK_RE = re.compile(r"<https?://[^>\s]+>")
# A tag starts with a letter, so that "a < b and c > d" keeps its words.
_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
# A bare URL, without the punctuation that closes its sentence or its brackets.
_URL_RE = re.compile(r"https?://\S+?(?=[.,!?;:)\]\"']*(?:\s|$))")
_EMPHASIS_RE = re.compile(r"(\*\*|__|\*|_)(\S.*?\S|\S)\1")
# "etc." isn't here: it usually ends its sentence, and it only splits one before a capital anyway.
_ABBREVIATION_RE = re.compile(r"\b(?:e\.g|i\.e|vs)\.", re.IGNORECASE)
# The gap between two sentences: after closing punctuation, before a capital, a digit or code.
# The group is the next sentence's first character, which the pattern can't test for a capital in every script.
_BOUNDARY_RE = re.compile(r"(?:(?<=[.!?])|(?<=[.!?][\"')\]]))\s+(?=[\"'(\[]?(\w))")
_SENTENCE_END_RE = re.compile(r"[.!?:][\"')\]]?$")
# A line that ends a sentence, so that the next line starts one, even with a lowercase word.
_LINE_END_RE = re.compile(r"[.!?][\"')\]]?$")
_WORD_RE = re.compile(r"[^\W_][\w'’.-]*")
# A sentence has at least this many words; anything shorter is a label or a fragment.
MIN_WORDS = 3


@dataclass(frozen=True)
class ProseLine:
    """A line of a paragraph or list item: its number, its prose ``text``, and the column that text starts at.

    The ``text`` leaves out the line's indent, list marker and trailing whitespace.
    """

    number: int
    start: int
    text: str


@dataclass(frozen=True)
class Sentence:
    """A prose sentence, with the number of the line it starts on, and whether it's in a list item."""

    line: int
    text: str
    in_list: bool = False


class UnreadableError(Exception):
    """A file couldn't be read; its message is the line to report, ``<path>: cannot read (<reason>)``."""


def read_text(path: str, newline: str | None = None) -> str:
    """The file's text, as UTF-8; raises `UnreadableError` if it can't be opened or isn't valid UTF-8.

    ``newline`` is as for `open`: ``""`` keeps the file's line endings.
    """
    try:
        with open(path, encoding="utf-8", newline=newline) as file:
            return file.read()
    except UnicodeDecodeError as error:
        raise UnreadableError(f"{path}: cannot read (not valid UTF-8)") from error
    except OSError as error:
        raise UnreadableError(f"{path}: cannot read ({error.strerror or error})") from error


def fence_marker(line: str) -> tuple[str, int] | None:
    """The fence character and its run length, if the line opens or closes a code fence."""
    stripped = line.lstrip()
    if stripped.startswith("```"):
        return ("`", len(stripped) - len(stripped.lstrip("`")))
    if stripped.startswith("~~~"):
        return ("~", len(stripped) - len(stripped.lstrip("~")))
    return None


def fenced(lines: Iterable[str]) -> Iterator[tuple[str, bool]]:
    """Each line, and whether it opens, closes or lies inside a code fence."""
    fence: tuple[str, int] | None = None
    for line in lines:
        marker = fence_marker(line)
        if marker is not None:
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and marker[1] >= fence[1] and not line.strip().strip(fence[0]):
                fence = None
            yield line, True
        else:
            yield line, fence is not None


def unfenced_lines(text: str) -> Iterator[tuple[int, str]]:
    """Each line outside a code fence, with its number (from 1); the fence lines themselves are left out."""
    for number, (line, in_fence) in enumerate(fenced(text.splitlines()), 1):
        if not in_fence:
            yield number, line


def words(text: str) -> list[str]:
    """The words of a sentence's text; a code span counts as one."""
    return _WORD_RE.findall(text)


def _clean(line: str) -> str:
    line = _IMAGE_RE.sub("", line)
    line = _LINK_RE.sub(r"\1", line)
    line = _AUTOLINK_RE.sub("URL", line)
    line = _TAG_RE.sub("", line)
    line = _URL_RE.sub("URL", line)
    line = _EMPHASIS_RE.sub(r"\2", line)
    return " ".join(line.split())


def _skipped(stripped: str) -> bool:
    # Headings, tables, block quotes (often terminal output), rules, HTML and link definitions aren't prose.
    tag = _HTML_RE.match(stripped)
    return bool(
        stripped.startswith(("#", "|", ">"))
        or _RULE_RE.fullmatch(stripped)
        or (tag and tag[1].lower() not in _INLINE_TAGS)
        or _LINK_DEFINITION_RE.match(stripped)
    )


def _html_end(stripped: str) -> str | None:
    """What ends the HTML block that the line starts, after this line: its raw tag's name, ``""`` for a blank line,
    or ``None`` if the line doesn't start an HTML block or ends one."""
    tag = _HTML_RE.match(stripped)
    name = tag[1].lower() if tag else ""
    if not name or name in _INLINE_TAGS or stripped.startswith("</"):
        return None
    if name in _RAW_TAGS:
        return None if f"</{name}>" in stripped.lower() else name
    return ""


def _list_item(stripped: str, *, in_paragraph: bool) -> re.Match[str] | None:
    """The line's match as the start of a list item, if it is one."""
    item = _LIST_ITEM_RE.match(stripped)
    # Only a bullet or "1." starts a list in the middle of a paragraph, so a wrapped "2024. Then" doesn't.
    if item and in_paragraph and item[1] is not None and int(item[1]) != 1:
        return None
    return item


def _prose_lines(text: str, *, keep_columns: bool = False) -> Iterator[tuple[int, str]]:
    """Each line outside a code fence, with its number and without its comments; a fence is one ``_FENCE`` line.

    With ``keep_columns``, each character of a comment but a newline becomes
    ``MASK``, so the text after it keeps its columns.
    """
    lines = [_FENCE] * len(text.splitlines())
    for number, line in unfenced_lines(text):
        lines[number - 1] = line

    def uncomment(match: re.Match[str]) -> str:
        # Keep a comment's newlines, so the lines after it keep their numbers.
        if keep_columns:
            return re.sub(r"[^\n]", MASK, match[0])
        return "\n" * match[0].count("\n")

    uncommented = _COMMENT_RE.sub(uncomment, "\n".join(lines))
    in_fence = False
    for number, line in enumerate(uncommented.split("\n"), 1):
        if line != _FENCE:
            in_fence = False
            yield number, line
        elif not in_fence:
            in_fence = True
            yield number, line


def _indent(line: str) -> int:
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip())


def _cleaned(block: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """The block's lines with their markup reduced to words, less the lines that leaves empty."""
    # A code span can run over wrapped lines: put ``CODE`` on its first line, and keep the line breaks.
    masked = WRAPPED_CODE_RE.sub(lambda match: CODE + "\n" * match[0].count("\n"), "\n".join(line for _, line in block))
    cleaned = [(number, _clean(line)) for (number, _), line in zip(block, masked.split("\n"), strict=True)]
    return [(number, line) for number, line in cleaned if line]


def _raw_blocks(text: str, *, keep_columns: bool = False) -> list[tuple[bool, list[ProseLine]]]:
    """The paragraphs and list items, each as whether it's in a list item and its lines."""
    blocks: list[tuple[bool, list[ProseLine]]] = []
    block: list[ProseLine] = []
    block_in_list = False
    after_blank = True
    in_list = False
    in_quote = False
    # The column an indented code block starts at: four past the text of the list item it's in, if any.
    code_indent = 4
    # What ends the HTML block the lines are in, as `_html_end` gives it.
    html_end: str | None = None

    def flush() -> None:
        nonlocal block
        if block:
            blocks.append((block_in_list, block))
        block = []

    for number, line in _prose_lines(text, keep_columns=keep_columns):
        stripped = line.strip()
        if html_end:
            if f"</{html_end}>" in stripped.lower():
                html_end = None
            continue
        # A line that holds only a comment is blank, as it is where comments are removed.
        if not stripped.replace(MASK, "").strip() or line == _FENCE:
            flush()
            after_blank = True
            in_quote = False
            html_end = None
            continue
        if html_end is not None:
            continue
        quoted = stripped.startswith(">")
        # A block quote's paragraph can go on without a ">" on each line, until a blank line or another kind of block.
        if in_quote and not quoted and not _skipped(stripped) and not _list_item(stripped, in_paragraph=True):
            continue
        in_quote = quoted
        indent = _indent(line)
        # Indented text after a blank line is a code block, unless it's a list item's own paragraph.
        code = after_blank and indent >= code_indent
        if code or _skipped(stripped):
            flush()
            after_blank = indent >= code_indent
            html_end = None if code else _html_end(stripped)
            continue
        after_blank = False
        start = len(line) - len(line.lstrip())
        item = _list_item(stripped, in_paragraph=bool(block) and not block_in_list)
        if item:
            flush()
            in_list = True
            code_indent = indent + len(stripped) - len(item[2]) + 4
            start += len(stripped) - len(item[2])
            stripped = item[2]
        elif not block and not indent:
            # A paragraph that isn't indented at all ends the list; a "- " item's own paragraphs have two spaces.
            in_list = False
            code_indent = 4
        if not block:
            block_in_list = in_list
        block.append(ProseLine(number, start, stripped))
    flush()
    return blocks


def _blocks(text: str) -> list[tuple[bool, list[tuple[int, str]]]]:
    """The paragraphs and list items, each as whether it's in a list item and its (line number, cleaned text) lines."""
    blocks: list[tuple[bool, list[tuple[int, str]]]] = []
    for in_list, block in _raw_blocks(text):
        cleaned = _cleaned([(line.number, line.text) for line in block])
        if cleaned:
            blocks.append((in_list, cleaned))
    return blocks


def prose_blocks(text: str) -> list[list[ProseLine]]:
    """The document's paragraphs and list items, as their lines, with the same parts left out as `prose_sentences`.

    Each character of a comment, other than a newline, is ``MASK`` in a
    line's ``text``, so every column is the same as in the document.
    Code spans are left in.
    """
    return [block for _, block in _raw_blocks(text, keep_columns=True)]


def _split(block: list[tuple[int, str]], in_list: bool) -> Iterator[Sentence]:
    starts: list[tuple[int, int]] = []  # (offset into the joined text, line number)
    offset = 0
    for number, line in block:
        starts.append((offset, number))
        offset += len(line) + 1
    joined = " ".join(line for _, line in block)
    # Hide an abbreviation's full stop from the boundary search, without moving anything.
    hidden = _ABBREVIATION_RE.sub(lambda match: match[0][:-1] + "\0", joined)
    # Each gap between two sentences, as where one ends and where the next begins.
    gaps = {
        (boundary.start(), boundary.end())
        for boundary in _BOUNDARY_RE.finditer(hidden)
        if boundary[1].isupper() or boundary[1].isdigit()
    }
    for (line_start, _), (next_start, _) in itertools.pairwise(starts):
        if _LINE_END_RE.search(hidden[line_start : next_start - 1]):
            gaps.add((next_start - 1, next_start))
    begin = 0
    for end, next_begin in [*sorted(gaps), (len(joined), len(joined))]:
        first_line = max(number for start, number in starts if start <= begin)
        yield Sentence(first_line, joined[begin:end].strip(), in_list)
        begin = next_begin


def prose_sentences(text: str) -> list[Sentence]:
    """The document's prose sentences, in order.

    Code blocks, headings, tables, block quotes, comments and HTML blocks are
    left out. An HTML block starts with a line that starts with a block tag, and
    ends at a blank line, or for ``<pre>`` and the like, at its closing tag. Inline
    code becomes the single word ``CODE``, a link becomes its text, and a bare
    URL becomes ``URL``. A paragraph's wrapped lines are joined, and each list
    item is read on its own, and its sentences are marked. A sentence ends
    before a capital, a digit or code, or at the end of a line. Text that isn't
    a sentence (no closing punctuation, or under three words) is dropped, such
    as a terse bullet.
    """
    return [
        sentence
        for in_list, block in _blocks(text)
        for sentence in _split(block, in_list)
        if _SENTENCE_END_RE.search(sentence.text) and len(words(sentence.text)) >= MIN_WORDS
    ]
