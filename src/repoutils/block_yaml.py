"""Reading a small YAML file, such as ``.github/dependabot.yml``, without a YAML parser.

It reads block mappings and block sequences, with flow sequences and flow
mappings of scalars on one line, and block scalars (``|`` and ``>``), whose
text it keeps only roughly. Every scalar is a string, quoted or not, as the
commands that use it compare names and never need a number or a boolean.
It refuses anchors, aliases, tags, multi-line plain or flow scalars, and more
than one document, with a YamlError that names the line, rather than read
them wrongly. Stdlib-only, like every repoutils module.
"""

import json
import re
from dataclasses import dataclass

from repoutils.workflows import without_comment

# A mapping's key, plain or quoted, and the value on the same line, if any.
_KEY_RE = re.compile(
    r"""(?P<key>"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s'"#\[\]{},-][^:]*?|-[^\s:][^:]*?)"""
    r"\s*:(?:\s+(?P<value>.*))?"
)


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


def scalar(text: str, number: int = 0) -> str:
    """A scalar's value: a quoted one without its quotes, and a plain one as it is."""
    text = text.strip()
    if text[:1] in "&*!|>[{@`%":
        raise YamlError(f"line {number}: can't read {text!r} (anchors, aliases, tags and flow values aren't supported)")
    if text.startswith('"'):
        if len(text) < 2 or not text.endswith('"'):
            raise YamlError(f"line {number}: unterminated string {text!r}")
        try:
            value = json.loads(text)
        except ValueError:
            value = text[1:-1]
        return value if isinstance(value, str) else text[1:-1]
    if text.startswith("'"):
        if len(text) < 2 or not text.endswith("'"):
            raise YamlError(f"line {number}: unterminated string {text!r}")
        return text[1:-1].replace("''", "'")
    return text


def _split(text: str, number: int) -> list[str]:
    """A one-line flow collection's entries, split at each comma outside quotes."""
    parts = [""]
    quote = ""
    escaped = False
    for char in text:
        if escaped:
            escaped = False
        elif quote == '"' and char == "\\":
            escaped = True
        elif quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char in "[]{}":
            raise YamlError(f"line {number}: can't read a nested flow collection")
        elif char == ",":
            parts.append("")
            continue
        parts[-1] += char
    if quote:
        raise YamlError(f"line {number}: unterminated string")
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
        match = _KEY_RE.fullmatch(entry)
        if not match:
            raise YamlError(f"line {number}: can't read {entry!r} as a key and value")
        value = match.group("value")
        mapping[scalar(match.group("key"), number)] = None if value is None else scalar(value, number)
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
        if _KEY_RE.fullmatch(line.text):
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
            match = _KEY_RE.fullmatch(line.text)
            if not match:
                raise YamlError(f"line {line.number}: can't read {line.text!r} as a key and value")
            key = scalar(match.group("key"), line.number)
            if key in result:
                raise YamlError(f"line {line.number}: {key!r} is given twice")
            self.i += 1
            text = match.group("value")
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
    for number, raw in enumerate(text.splitlines(), 1):
        content = without_comment(raw).rstrip()
        if not content.strip():
            continue
        stripped = content.lstrip(" ")
        if stripped.startswith("\t"):
            raise YamlError(f"line {number}: a tab in the indent")
        if stripped in ("---", "..."):
            if lines:
                raise YamlError(f"line {number}: can't read more than one document")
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
