"""Check the code for copy-pasted blocks with pylint's duplicate-code checker.

It runs pylint's duplicate-code checker (R0801) alone, and fails if pylint finds
a block of at least ``min-similarity-lines`` lines that's in two places. Pylint
leaves comments, docstrings, imports and function signatures out of the
comparison by default.

The check is a ratchet: each project starts ``[tool.repoutils.duplicate-code]
min-similarity-lines`` (default 20) at a value that passes there, and lowers it as
it removes the duplicates. ``paths`` (default ``["src"]``) names the files and
directories that pylint reads. ``--min-similarity-lines`` and paths on the command
line override the settings.

The command runs the ``pylint`` on ``PATH``, such as the one in the project's dev
group under ``uv run``, so pylint is never a runtime dependency of repoutils. It
passes ``--persistent=n``, so pylint writes no statistics file, and ``--score=n``.
Pylint also reads the project's own ``[tool.pylint]`` settings, such as
``ignore-paths``, but the command line sets the checker and the threshold.

A copy that should stay can be left out with ``# pylint: disable=duplicate-code``
in one of its files, rather than by raising the threshold, which would let other
copies in too.

With ``--exit-zero``, it reports duplicates but exits 0. It still exits non-zero
if pylint can't run, or fails for any other reason, such as a file it can't parse
(pylint reports ``syntax-error`` even with every other message disabled).
"""

import argparse
import subprocess
import sys
from pathlib import Path

from repoutils import config
from repoutils.docstrings import summary

WHERE = "[tool.repoutils.duplicate-code]"
DEFAULT_MIN_LINES = 20
DEFAULT_PATHS = ["src"]
# The bit in pylint's exit code for a refactor message, the category of duplicate-code (R0801).
REFACTOR = 8


def settings(root: Path = Path()) -> tuple[int, list[str]]:
    """``min-similarity-lines`` and ``paths`` from ``[tool.repoutils.duplicate-code]``, else the defaults."""
    table = config.section("duplicate-code", root)
    lines = table.get("min-similarity-lines", DEFAULT_MIN_LINES)
    if isinstance(lines, bool) or not isinstance(lines, int) or lines < 1:
        raise config.ConfigError(f"{WHERE} min-similarity-lines must be a whole number, 1 or more")
    paths = config.string_list(table, "paths", DEFAULT_PATHS, WHERE)
    if not paths:
        raise config.ConfigError(f"{WHERE} paths must name at least one file or directory")
    return lines, paths


def command(min_lines: int, paths: list[str]) -> list[str]:
    """The pylint command line that runs the duplicate-code checker alone. A path that starts with ``-`` gets
    ``./`` in front, so pylint doesn't read it as an option (older pylint has no ``--`` separator)."""
    return [
        "pylint",
        "--persistent=n",
        "--score=n",
        "--disable=all",
        "--enable=duplicate-code",
        f"--min-similarity-lines={min_lines}",
        *(f"./{path}" if path.startswith("-") else path for path in paths),
    ]


def main(
    min_lines: int | None = None, paths: list[str] | None = None, exit_zero: bool = False, root: Path = Path()
) -> int:
    configured_lines, configured_paths = settings(root)
    min_lines = configured_lines if min_lines is None else min_lines
    paths = paths or configured_paths
    try:
        result = subprocess.run(command(min_lines, paths), cwd=root, check=False)
    except FileNotFoundError as error:
        print(f"repoutils check-duplicate-code: can't run pylint: {error}", file=sys.stderr)
        return 1
    if result.returncode == 0:
        print(f"No duplicate blocks of {min_lines} or more lines in {', '.join(paths)}.")
        return 0
    if result.returncode != REFACTOR:
        print(f"repoutils check-duplicate-code: pylint failed (exit code {result.returncode})", file=sys.stderr)
        return result.returncode
    print(
        f"pylint found blocks of {min_lines} or more lines in two places (see above). "
        "Move the shared code into one function. If the copies should stay apart, "
        "put `# pylint: disable=duplicate-code` in one of the files, rather than raise "
        f"{WHERE} min-similarity-lines, which would let other copies in too.",
        file=sys.stderr,
    )
    return 0 if exit_zero else 1


def _line_count(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-duplicate-code", description=summary(__doc__))
    parser.add_argument(
        "paths",
        nargs="*",
        metavar="PATH",
        help=f"the files and directories to check (default: {WHERE} paths, else {' '.join(DEFAULT_PATHS)})",
    )
    parser.add_argument(
        "--min-similarity-lines",
        type=_line_count,
        help=f"the fewest lines a duplicate block may have (default: {WHERE} min-similarity-lines,"
        f" else {DEFAULT_MIN_LINES})",
    )
    parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="report duplicates, but exit 0 (pylint failing for another reason still fails)",
    )
    args = parser.parse_args(argv)
    return main(args.min_similarity_lines, args.paths, args.exit_zero)
