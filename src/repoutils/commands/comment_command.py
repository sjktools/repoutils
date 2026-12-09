"""Decides whether a GitHub comment is a given command, such as ``/autofix``.

Reads the comment's body from stdin and prints ``true`` if its first non-blank
line, with whitespace stripped, is the command, and the next non-blank line, if
there is one, is ``---``. Everything after that line is ignored, so a footer
that a client appends, such as the one Claude Code on the web adds, doesn't stop
the command. Otherwise it prints ``false``.

The ``autofix-start`` and ``testpypi-dispatch`` actions run it with the
runner's own ``python3``, before anything is installed. It prints only
``true`` or ``false``, so nothing from the comment reaches the command it
starts.
"""

import argparse
import sys

from repoutils.docstrings import summary


def is_command(body: str, command: str) -> bool:
    """Whether a comment's body is ``command``, allowing surrounding blank
    lines and whitespace, and a ``---`` line followed by anything."""
    non_blank = (stripped for line in body.splitlines() if (stripped := line.strip()))
    if next(non_blank, None) != command:
        return False
    return next(non_blank, None) in (None, "---")


def main(command: str) -> int:
    print("true" if is_command(sys.stdin.read(), command) else "false")
    return 0


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils comment-command", description=summary(__doc__))
    parser.add_argument("command", help="the command the comment must be, such as /autofix")
    args = parser.parse_args(argv)
    return main(args.command)
