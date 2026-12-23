"""Regenerate ``.github/workflows/actions.lock`` with ``gh actions-lock``, relocking if verification fails.

Runs ``gh actions-lock`` and checks the result with ``gh actions-lock --verify``.
When a workflow starts using a composite action whose own ``uses:`` are already
locked for other workflows, a plain ``gh actions-lock`` can leave those edges out
of the new entry, which ``--verify`` rejects and a plain run can't repair. If
``--verify`` fails, or the plain run fails and says to relock, the command runs
``gh actions-lock --relock`` and verifies again.

Because ``--relock`` can also advance an action at a floating ref (such as ``v4``
or ``main``) to a newer commit, the command refuses the relocked file and
restores the previous ``actions.lock`` if any already-locked action moved to a
different commit, unless ``--allow-moved`` is passed. Any other failure restores
the previous ``actions.lock`` (or removes a newly created one) as well.
"""

import argparse
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from repoutils.docstrings import summary
from repoutils.github import guarded
from repoutils.locked_actions import ACTIONS_LOCK

# actions.lock's sections, its dependencies' entries, and their commits, in
# the fixed layout `gh actions-lock` writes.
_SECTION_RE = re.compile(r"^(?P<name>\S[^:]*):")
_ENTRY_RE = re.compile(r"^ {4}'(?P<key>[^']+)':\s*$")
_COMMIT_RE = re.compile(r"^ {8}commit:\s*'(?P<commit>[^']*)'\s*$")


def locked_commits(text: str) -> dict[str, str]:
    """The commit an actions.lock's text records for each action under dependencies."""
    commits: dict[str, str] = {}
    section = key = None
    for line in text.splitlines():
        if match := _SECTION_RE.match(line):
            section, key = match["name"], None
        elif section == "dependencies" and (match := _ENTRY_RE.match(line)):
            key = match["key"]
        elif key is not None and (match := _COMMIT_RE.match(line)):
            commits[key] = match["commit"]
    return commits


def moved_commits(old: bytes, new: bytes, where: str) -> list[str]:
    """The sorted action keys that both old and new lock, at different commits.

    Raises RuntimeError if either old or new isn't valid UTF-8.
    """
    try:
        before, after = locked_commits(old.decode()), locked_commits(new.decode())
    except UnicodeDecodeError as error:
        raise RuntimeError(f"{where} isn't valid UTF-8") from error
    return sorted(key for key in before.keys() & after.keys() if before[key] != after[key])


# What gh actions-lock says to run when an entry misses an action its
# action.yml uses (the incomplete-lockfile error).
_RELOCK_HINT = "gh actions-lock --relock"


def _gh_actions_lock(root: Path, *args: str) -> None:
    subprocess.run(["gh", "actions-lock", *args], cwd=root, check=True, capture_output=True, text=True)


def verify(root: Path) -> None:
    """Check, with ``gh actions-lock --verify``, that root's actions.lock locks
    every action its workflows use, at a commit that its ref still resolves
    to, raising CalledProcessError if not."""
    _gh_actions_lock(root, "--verify")


def _default_moved_error(moved: list[str], where: str) -> str:
    return (
        f"{where} locked {', '.join(moved)} at another commit than {ACTIONS_LOCK} did, "
        "so actions.lock was restored; pass --allow-moved if advancing those pins is intended"
    )


def lock(
    root: Path,
    *,
    create: bool = True,
    allow_moved: bool = False,
    moved_error: Callable[[list[str], str], str] | None = None,
) -> bool:
    """Regenerate root's actions.lock with ``gh actions-lock``, check it with
    ``gh actions-lock --verify``, and say whether it changed.

    If ``actions.lock`` does not exist and ``create`` is False, returns False
    without running ``gh``. Otherwise, if ``--verify`` fails after the plain
    run, or the plain run fails saying to relock, it runs ``gh actions-lock --relock``, checks that no already-locked
    action moved to another commit (unless ``allow_moved`` is True or no prior
    lock existed), and verifies again. On any failure, restores the previous
    ``actions.lock`` (or removes a newly created one) before re-raising.
    """
    path = root / ACTIONS_LOCK
    if not path.is_file():
        if not create:
            return False
        before: bytes | None = None
    else:
        before = path.read_bytes()
    try:
        try:
            _gh_actions_lock(root)
            verify(root)
        except subprocess.CalledProcessError as error:
            # A plain run can fail on an incomplete lock too, and then says
            # to relock, as --verify does; any other failure stops here.
            if error.cmd[2:] != ["--verify"] and _RELOCK_HINT not in (error.stderr or ""):
                raise
            _gh_actions_lock(root, "--relock")
            if (
                before is not None
                and not allow_moved
                and (moved := moved_commits(before, path.read_bytes(), "gh actions-lock --relock"))
            ):
                message = (moved_error or _default_moved_error)(moved, "gh actions-lock --relock")
                raise RuntimeError(message) from None
            verify(root)
    except BaseException:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(before)
        raise
    after = path.read_bytes() if path.is_file() else None
    return after != before


def main(directory: Path = Path(), *, allow_moved: bool = False) -> int:
    def regenerate() -> None:
        lock(directory, allow_moved=allow_moved)

    return guarded("repoutils actions-lock: ", regenerate)


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils actions-lock", description=summary(__doc__))
    parser.add_argument(
        "--directory",
        type=Path,
        default=Path(),
        help="the repository directory to run in (default: current directory)",
    )
    parser.add_argument(
        "--allow-moved",
        action="store_true",
        help="accept a --relock that moves an already-locked action to another commit",
    )
    args = parser.parse_args(argv)
    return main(args.directory, allow_moved=args.allow_moved)
