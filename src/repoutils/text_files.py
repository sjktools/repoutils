"""Reading and writing of the text files that commands edit in a project.

Both read and write UTF-8, whatever the locale's encoding, and use
``newline=""``, so a file written back keeps its own line endings, CRLF
included. It imports nothing from repoutils, so any module can use it without
making an import cycle."""

from pathlib import Path


def read(path: Path) -> str:
    """The file's text, as UTF-8, with its line endings as they are."""
    with path.open(encoding="utf-8", newline="") as f:
        return f.read()


def write(path: Path, text: str) -> None:
    """Write text to the file as UTF-8, with its line endings as they are."""
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write(text)
