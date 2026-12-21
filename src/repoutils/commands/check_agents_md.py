"""Check that the root AGENTS.md is no larger than Codex reads.

Codex loads at most 32,768 bytes of a project's AGENTS.md files, root first
(its ``project_doc_max_bytes`` setting), and cuts off the rest, so an agent
works without the instructions at the end of a larger file. This fails if
AGENTS.md in the current directory is over that limit, giving its size, and
passes if the file is within it or absent. ``[tool.repoutils.agents-md]
max-bytes`` changes the limit, for a project that raises Codex's, and
``--max-bytes`` overrides that. It never shortens the file: move
material that only some changes need into topic documents, and link to each
from AGENTS.md, saying when an agent should read it.

With ``--exit-zero``, it reports a file over the limit but exits 0. It still
exits 1 if it can't read the file.
"""

import argparse
import errno
import stat
from pathlib import Path

from repoutils import config
from repoutils.docstrings import summary

FILE = "AGENTS.md"
# Codex's default project_doc_max_bytes.
LIMIT = 32 * 1024
WHERE = "[tool.repoutils.agents-md]"


def max_bytes(root: Path = Path()) -> int:
    """The limit, from ``[tool.repoutils.agents-md] max-bytes``, else Codex's default."""
    return config.integer(config.section("agents-md", root), "max-bytes", LIMIT, WHERE)


def codex_overrides(root: Path = Path()) -> list[str]:
    """The ``codex`` options that pass a ``max-bytes`` other than the default on as ``project_doc_max_bytes``,
    so Codex reads as much of ``AGENTS.md`` as this check allows. Empty with the default, which Codex shares."""
    limit = max_bytes(root)
    return [] if limit == LIMIT else ["-c", f"project_doc_max_bytes={limit}"]


def main(exit_zero: bool = False, root: Path = Path(), limit: int | None = None) -> int:
    if limit is None:
        limit = max_bytes(root)
    path = root / FILE
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise IsADirectoryError(errno.EISDIR, "not a regular file", str(path))
        # Open it too, so a file that Codex couldn't read fails rather than passes.
        path.open("rb").close()
    except FileNotFoundError:
        print(f"No {FILE}, so nothing to check.")
        return 0
    except OSError as e:
        print(f"Can't read {FILE}: {e}")
        return 1
    size = info.st_size
    which = f"the {limit:,}-byte limit" + (" that Codex reads by default" if limit == LIMIT else "")
    if size <= limit:
        print(f"{FILE} is {size:,} bytes, within {which}.")
        return 0
    print(f"{FILE} is {size:,} bytes, {size - limit:,} over {which}.")
    print(
        "Move material that only some changes need, such as descriptions of modules or of CI and releases, "
        f"into topic documents, and link to each from {FILE}, saying when an agent should read it. "
        f"Or raise {WHERE} max-bytes, with Codex's project_doc_max_bytes to match."
    )
    return 0 if exit_zero else 1


def _byte_count(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-agents-md", description=summary(__doc__))
    parser.add_argument(
        "--max-bytes",
        type=_byte_count,
        help=f"the most bytes AGENTS.md may have (default: {WHERE} max-bytes, else {LIMIT})",
    )
    parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="report a file over the limit, but exit 0 (an unreadable file still fails)",
    )
    args = parser.parse_args(argv)
    return main(args.exit_zero, limit=args.max_bytes)
