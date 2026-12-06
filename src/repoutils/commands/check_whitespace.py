"""Check Git-tracked text files for trailing whitespace and bad line endings.

Every file ``git ls-files`` lists, except ones Git calls binary and symlinks:
LF line endings only (no CRLF or other carriage return), no trailing whitespace
on any line, no leading blank line, and exactly one newline at the end of a
non-empty file (none in an empty one).
"""

import argparse
import os
import subprocess
from pathlib import Path

from repoutils.docstrings import summary

# Git's own test for binary contents (`gather_stats()` in its `convert.c`)
# counts these control bytes as printable, and CR and LF as neither.
_NONPRINTABLE = bytes(byte for byte in range(256) if byte == 0x7F or (byte < 0x20 and byte not in b"\b\t\n\x0c\r\x1b"))


def _is_binary_ignoring_cr(data: bytes) -> bool:
    # Git's test, without the rule that any lone CR makes a file binary.
    if b"\x00" in data or b"\r" not in data:
        return True
    nonprintable = len(data) - len(data.translate(None, _NONPRINTABLE))
    if data.endswith(b"\x1a"):
        # Git doesn't count a final Ctrl+Z, an old end-of-file marker.
        nonprintable -= 1
    printable = len(data.translate(None, _NONPRINTABLE + b"\r\n"))
    return (printable >> 7) < nonprintable


def _text_files() -> list[str]:
    # `--eol` prefixes each path with Git's own view of its contents, e.g.
    # `i/lf    w/lf    attr/                 \tpath`: `w/-text` means Git thinks
    # the working tree copy is binary, and a blank `w/` means there's no
    # regular file to look at (a symlink, a submodule, or a file deleted but
    # not yet staged). Git also marks any file with a lone CR as `w/-text`, so
    # for `w/-text` we re-check the bytes treating CR as printable.
    out = subprocess.run(
        ["git", "ls-files", "-z", "--eol"],
        check=True,
        capture_output=True,
    ).stdout
    paths = []
    for entry in out.split(b"\0"):
        if not entry:
            continue
        info, path = entry.split(b"\t", 1)
        worktree_eol = info.split()[1].decode().removeprefix("w/")
        if not worktree_eol:
            continue
        # A path needn't be UTF-8; fsdecode keeps its bytes, so it still opens.
        decoded = os.fsdecode(path)
        if worktree_eol != "-text" or not _is_binary_ignoring_cr(Path(decoded).read_bytes()):
            paths.append(decoded)
    return paths


def _problems(data: bytes) -> list[tuple[int | None, str]]:
    if not data:
        return []
    if not data.strip(b"\n"):
        return [(None, "has only newlines; an empty file should have none")]
    problems: list[tuple[int | None, str]] = []
    if data.startswith((b"\n", b"\r\n")):
        problems.append((1, "starts with a blank line"))
    has_final_lf = data.endswith(b"\n")
    lines = data.split(b"\n")
    # A final newline leaves an empty last element, which isn't a line.
    if has_final_lf:
        lines.pop()
    for number, line in enumerate(lines, 1):
        followed_by_lf = has_final_lf or number < len(lines)
        if followed_by_lf and line.endswith(b"\r"):
            problems.append((number, "CRLF line ending"))
            line = line[:-1]
        if b"\r" in line:
            problems.append((number, "carriage return"))
        without_cr = line.rstrip(b"\r")
        if without_cr != without_cr.rstrip():
            problems.append((number, "trailing whitespace"))
    if not has_final_lf:
        problems.append((None, "no newline at end of file"))
    elif data.endswith((b"\n\n", b"\n\r\n")):
        problems.append((None, "more than one newline at end of file"))
    return problems


def main() -> int:
    failures = []
    for path in _text_files():
        for line, message in _problems(Path(path).read_bytes()):
            failures.append(f"{path}:{line}: {message}" if line else f"{path}: {message}")
    if failures:
        print("Whitespace problems in Git-tracked text files:")
        for failure in failures:
            print(f"- {failure}")
        return 1
    print("All Git-tracked text files have clean whitespace.")
    return 0


def run(argv: list[str]) -> int:
    argparse.ArgumentParser(prog="repoutils check-whitespace", description=summary(__doc__)).parse_args(argv)
    return main()
