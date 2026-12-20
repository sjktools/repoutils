"""Check that the root AGENTS.md is no larger than Codex reads.

Codex loads at most 32,768 bytes of a project's AGENTS.md files, root first
(its ``project_doc_max_bytes`` setting), and cuts off the rest, so an agent
works without the instructions at the end of a larger file. This fails if
AGENTS.md in the current directory is over that limit, giving its size, and
passes if the file is within it or absent. It never shortens the file: move
material that only some changes need into topic documents, and link to each
from AGENTS.md, saying when an agent should read it.

With ``--exit-zero``, it reports a file over the limit but exits 0. It still
exits 1 if it can't read the file.
"""

import argparse
import errno
import stat
from pathlib import Path

from repoutils.docstrings import summary

FILE = "AGENTS.md"
# Codex's default project_doc_max_bytes.
LIMIT = 32 * 1024


def main(exit_zero: bool = False, root: Path = Path()) -> int:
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
    if size <= LIMIT:
        print(f"{FILE} is {size:,} bytes, within the {LIMIT:,}-byte limit that Codex reads.")
        return 0
    print(
        f"{FILE} is {size:,} bytes, over the {LIMIT:,}-byte limit that Codex reads, "
        f"so Codex leaves out its last {size - LIMIT:,} bytes."
    )
    print(
        "Move material that only some changes need, such as descriptions of modules or of CI and releases, "
        f"into topic documents, and link to each from {FILE}, saying when an agent should read it."
    )
    return 0 if exit_zero else 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-agents-md", description=summary(__doc__))
    parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="report a file over the limit, but exit 0 (an unreadable file still fails)",
    )
    return main(parser.parse_args(argv).exit_zero)
