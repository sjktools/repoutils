"""Decides whether a GitHub comment body is an exact command, allowing
surrounding whitespace and an optional ``---`` footer.

Reads the comment body from standard input and prints ``true`` if its first
non-blank line (with whitespace stripped) is the given command and the next
non-blank line, if any, is ``---``, ignoring everything after that line.
Otherwise prints ``false``.

The ``autofix-start`` and ``testpypi-dispatch`` composite actions run this
module with the runner's own ``python3``, installing nothing, so that comments
posted from clients that append a ``---`` footer (such as Claude Code on the
web) still run ``/autofix`` and ``/testpypi``.
Stdlib-only, like every repoutils module.
"""

import argparse
import sys

from repoutils.docstrings import summary


def is_command(body: str, command: str) -> bool:
    """Whether a GitHub comment body is ``command``, allowing surrounding
    whitespace and an optional ``---`` footer."""
    non_blank = (stripped for line in body.splitlines() if (stripped := line.strip()))
    first = next(non_blank, None)
    if first != command:
        return False
    second = next(non_blank, None)
    return second is None or second == "---"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m repoutils.comment_command", description=summary(__doc__))
    parser.add_argument("command", help="the exact command line to match (for example, /autofix)")
    args = parser.parse_args(argv)
    print("true" if is_command(sys.stdin.read(), args.command) else "false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
