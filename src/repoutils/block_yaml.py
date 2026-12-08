"""Reading a small YAML file, such as ``.github/dependabot.yml``, without a YAML parser.

It reads block mappings and block sequences, with flow sequences and flow
mappings of scalars on one line, and block scalars (``|`` and ``>``), whose
text it keeps only roughly. Every scalar is a string, quoted or not, as the
commands that use it compare names and never need a number or a boolean.
It refuses anchors, aliases, tags, multi-line plain or flow scalars, invalid
escapes and more than one document, with a YamlError that names the line,
rather than read them wrongly. Stdlib-only, like every repoutils module.
"""

import re
from dataclasses import dataclass

# A mapping's key and the value on the same line, if any. After a quoted key,
# the value may follow the colon without a space, as in {"a":"b"}; after a
# plain key it can't, as a:b is a plain scalar.
_KEY_RE = re.compile(
    r"""(?P<quoted>"(?:[^"\\]|\\.)*"|'(?:[^']|'')*')\s*:(?:\s*(?P<quoted_value>\S.*))?"""
    r"""|(?P<plain>[^\s'"#\[\]{},-][^:]*?|-[^\s:][^:]*?)\s*:(?:\s+(?P<value>.*))?"""
)
# The escapes of a double-quoted scalar that stand for one character.
_ESCAPES = {
    "0": "\0",
    "a": "\a",
    "b": "\b",
    "t": "\t",
    "\t": "\t",
    "n": "\n",
    "v": "\v",
    "f": "\f",
    "r": "\r",
    "e": "\x1b",
    " ": " ",
    '"': '"',
    "/": "/",
    "\\": "\\",
    "N": "\x85",
    "_": "\xa0",
    "L": "\u2028",
    "P": "\u2029",
}
# The escapes of a double-quoted scalar that give a code point in hex, with their number of digits.
_HEX_ESCAPES = {"x": 2, "u": 4, "U": 8}


class YamlError(ValueError):
    """The text isn't YAML that ``parse`` can read; the message names the line."""


type Node = str | list["Node"] | dict[str, "Node"] | None


@dataclass(frozen=True)
class _Line:
    number: int
    indent: int
    text: str


def _is_item(text: str) -> bool:
    return text == "-" or text.startswith("- ")


def _key_value(text: str) -> tuple[str, str | None] | None:
    """The key, as written, and the value of a mapping entry, or None if text isn't one."""
    match = _KEY_RE.fullmatch(text)
    if not match:
        return None
    if match.group("quoted") is not None:
        return match.group("quoted"), match.group("quoted_value")
    return match.group("plain"), match.group("value")


def _opens_quote(text: str, i: int, *, in_flow: bool = False) -> bool:
    """Whether the quote at text[i] opens a quoted scalar, rather than being part of a plain one.

    It does where a scalar starts: at the start of text, after a [ or { that opens a
    flow collection, after a , inside one, or after a -, ? or : indicator (one
    followed by a space, or a : right after a quoted key, as in {"a":"b"}), with
    spaces between. Anywhere else, as in team's, team- 's or build[ 's, a quote is
    part of a plain scalar.
    With in_flow, text is the inside of a flow collection, as _split reads it.
    """
    start = True
    after_quoted = False
    depth = 1 if in_flow else 0
    j = 0
    while j < i:
        char = text[j]
        if char in "'\"" and start:
            j = _quoted_end(text, j)
            if j < 0 or j > i:
                return False
            start, after_quoted = False, True
            continue
        if char not in " \t":
            spaced = text[j + 1 : j + 2] in ("", " ", "\t")
            opens = char in "[{" and (start or depth > 0)
            if opens:
                depth += 1
            elif char in "]}" and depth > 0:
                depth -= 1
            start = (
                opens
                or (char == "," and depth > 0)
                or (char in "-?" and start and spaced)
                or (char == ":" and (spaced or after_quoted))
            )
            after_quoted = False
        j += 1
    return start


def _quoted_end(text: str, i: int) -> int:
    """The index just after the quoted scalar that opens at text[i], or -1 if it isn't closed."""
    quote = text[i]
    j = i + 1
    while j < len(text):
        if quote == '"' and text[j] == "\\":
            j += 2
            continue
        if text[j] == quote:
            # In single quotes, '' is a quote.
            if quote == "'" and text[j + 1 : j + 2] == "'":
                j += 2
                continue
            return j + 1
        j += 1
    return -1


def without_comment(line: str) -> str:
    """line up to its comment: a # that starts the line or follows whitespace, outside a quoted scalar."""
    i = 0
    while i < len(line):
        char = line[i]
        if char in "'\"" and _opens_quote(line, i):
            end = _quoted_end(line, i)
            if end < 0:
                return line
            i = end
            continue
        if char == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i]
        i += 1
    return line


def _double_quoted(body: str, number: int) -> str:
    """The value of a double-quoted scalar, from the text between its quotes."""
    out: list[str] = []
    i = 0
    while i < len(body):
        char = body[i]
        if char != "\\":
            out.append(char)
            i += 1
            continue
        code = body[i + 1 : i + 2]
        if code in _ESCAPES:
            out.append(_ESCAPES[code])
            i += 2
            continue
        digits = body[i + 2 : i + 2 + _HEX_ESCAPES.get(code, 0)]
        if code not in _HEX_ESCAPES or len(digits) != _HEX_ESCAPES[code] or not re.fullmatch(r"[0-9A-Fa-f]+", digits):
            raise YamlError(f"line {number}: invalid escape {body[i : i + 2 + len(digits)]!r}")
        value = int(digits, 16)
        if value > 0x10FFFF:
            raise YamlError(f"line {number}: invalid escape {body[i : i + 2 + len(digits)]!r}")
        out.append(chr(value))
        i += 2 + len(digits)
    return "".join(out)


def scalar(text: str, number: int = 0) -> str:
    """A scalar's value: a quoted one without its quotes, and a plain one as it is."""
    text = text.strip()
    if text[:1] in "&*!|>[{@`%":
        raise YamlError(f"line {number}: can't read {text!r} (anchors, aliases, tags and flow values aren't supported)")
    if text.startswith('"'):
        if _quoted_end(text, 0) != len(text):
            raise YamlError(f"line {number}: can't read {text!r} as one string")
        return _double_quoted(text[1:-1], number)
    if text.startswith("'"):
        if _quoted_end(text, 0) != len(text):
            raise YamlError(f"line {number}: can't read {text!r} as one string")
        return text[1:-1].replace("''", "'")
    return text


def _split(text: str, number: int) -> list[str]:
    """A one-line flow collection's entries, split at each comma outside quotes."""
    parts = [""]
    i = 0
    while i < len(text):
        char = text[i]
        if char in "'\"" and _opens_quote(text, i, in_flow=True):
            end = _quoted_end(text, i)
            if end < 0:
                raise YamlError(f"line {number}: unterminated string")
            parts[-1] += text[i:end]
            i = end
            continue
        if char in "[]{}":
            raise YamlError(f"line {number}: can't read a nested flow collection")
        if char == ",":
            parts.append("")
        else:
            parts[-1] += char
        i += 1
    entries = [part.strip() for part in parts]
    # A trailing comma is allowed.
    if entries and not entries[-1]:
        entries.pop()
    if any(not entry for entry in entries):
        raise YamlError(f"line {number}: empty entry in a flow collection")
    return entries


def _flow(text: str, number: int) -> Node:
    """A flow sequence or flow mapping that's all on one line."""
    close = "]" if text.startswith("[") else "}"
    if not text.endswith(close):
        raise YamlError(f"line {number}: can't read a flow collection that isn't all on one line")
    entries = _split(text[1:-1], number)
    if close == "]":
        return [scalar(entry, number) for entry in entries]
    mapping: dict[str, Node] = {}
    for entry in entries:
        pair = _key_value(entry)
        if pair is None:
            raise YamlError(f"line {number}: can't read {entry!r} as a key and value")
        key = scalar(pair[0], number)
        if key in mapping:
            raise YamlError(f"line {number}: {key!r} is given twice")
        mapping[key] = None if pair[1] is None else scalar(pair[1], number)
    return mapping


class _Parser:
    def __init__(self, lines: list[_Line]) -> None:
        self.lines = lines
        self.i = 0

    def _next(self) -> _Line | None:
        return self.lines[self.i] if self.i < len(self.lines) else None

    def node(self, indent: int) -> Node:
        """The node whose first line is the next one, at indent."""
        line = self.lines[self.i]
        if _is_item(line.text):
            return self.sequence(indent)
        if _key_value(line.text) is not None:
            return self.mapping(indent)
        self.i += 1
        return self.value(line.text, line.number, indent)

    def value(self, text: str, number: int, indent: int) -> Node:
        """The value text gives on the line of its key or sequence entry, at indent."""
        if text.startswith(("[", "{")):
            return _flow(text, number)
        if text[:1] in "|>":
            # A block scalar: every following line indented more than its key.
            body: list[str] = []
            while (line := self._next()) is not None and line.indent > indent:
                body.append(line.text)
                self.i += 1
            return "\n".join(body)
        return scalar(text, number)

    def _deeper(self, indent: int) -> None:
        line = self._next()
        if line is not None and line.indent > indent:
            raise YamlError(f"line {line.number}: unexpected indent")

    def sequence(self, indent: int) -> list[Node]:
        items: list[Node] = []
        while (line := self._next()) is not None and line.indent == indent and _is_item(line.text):
            rest = line.text[1:].lstrip()
            if not rest:
                self.i += 1
                following = self._next()
                items.append(self.node(following.indent) if following and following.indent > indent else None)
                continue
            # The entry's own node starts after the dash, so its later lines line up with that column.
            column = indent + len(line.text) - len(rest)
            self.lines[self.i] = _Line(line.number, column, rest)
            items.append(self.node(column))
        self._deeper(indent)
        return items

    def mapping(self, indent: int) -> dict[str, Node]:
        result: dict[str, Node] = {}
        while (line := self._next()) is not None and line.indent == indent and not _is_item(line.text):
            pair = _key_value(line.text)
            if pair is None:
                raise YamlError(f"line {line.number}: can't read {line.text!r} as a key and value")
            key = scalar(pair[0], line.number)
            if key in result:
                raise YamlError(f"line {line.number}: {key!r} is given twice")
            self.i += 1
            text = pair[1]
            if text is not None:
                result[key] = self.value(text, line.number, indent)
                continue
            following = self._next()
            # A sequence may be a key's value at the key's own indent.
            if following is not None and (
                following.indent > indent or (following.indent == indent and _is_item(following.text))
            ):
                result[key] = self.node(following.indent)
            else:
                result[key] = None
        self._deeper(indent)
        return result


def parse(text: str) -> Node:
    """The YAML document text, as dicts, lists and strings (None for an empty value or document)."""
    lines: list[_Line] = []
    # Whether a ... has ended the document, after which only comments may follow.
    ended = False
    for number, raw in enumerate(text.splitlines(), 1):
        content = without_comment(raw).rstrip()
        if not content.strip():
            continue
        stripped = content.lstrip(" ")
        if ended or (stripped == "---" and lines):
            raise YamlError(f"line {number}: can't read more than one document")
        if stripped.startswith("\t"):
            raise YamlError(f"line {number}: a tab in the indent")
        if stripped == "...":
            ended = True
            continue
        if stripped == "---":
            continue
        lines.append(_Line(number, len(content) - len(stripped), stripped))
    if not lines:
        return None
    parser = _Parser(lines)
    node = parser.node(lines[0].indent)
    if parser.i < len(lines):
        line = lines[parser.i]
        raise YamlError(f"line {line.number}: can't read {line.text!r} here")
    return node
