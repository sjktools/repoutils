"""Bringing an agent's changes back from the directory it worked in, for
``implement-issue``, kept apart from the command for length.

The agent gets a copy of the checkout's files without its ``.git``, and this
module runs Git on the host with the checkout's own Git directory and that
copy as the work tree. So the host never runs Git against a ``.git`` the agent
could write, where a planted hook, ``core.fsmonitor`` or ``core.hooksPath``
would run on the host. Every Git command here also turns hooks and fsmonitor
off, and ``remove_git_entries`` deletes any ``.git`` the agent made before
Git reads the copy.

Git still reads the copy's ``.gitattributes`` and ``.gitignore``, so a filter
driver configured on the host, such as Git LFS, runs on a file the agent
marked for it."""

import os
import shlex
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

from repoutils import checkout, pull_request

# Turn off whatever in the host's own Git configuration would run a program.
SAFE_CONFIG = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")


@dataclass(frozen=True)
class Change:
    """A file the agent changed, with its lines added and deleted (None for a binary file)."""

    path: str
    added: int | None
    deleted: int | None


def export_worktree(checkout_dir: Path, work: Path) -> None:
    """Copy checkout_dir's files to work (which mustn't exist yet), without
    any ``.git``, keeping symbolic links as links."""
    shutil.copytree(checkout_dir, work, symlinks=True, ignore=shutil.ignore_patterns(".git"))


def remove_git_entries(work: Path) -> list[str]:
    """Delete every file, directory or link under work named ``.git`` in any
    case (as macOS's file system ignores case), and return their paths
    relative to work. Never follows a link."""
    removed: list[str] = []

    # A surviving guest could rename a parent after enumeration. Only use the
    # path for reporting. Both deletion operations stay relative to the open parent.
    def fail(error: OSError) -> None:
        raise error

    for dirpath, dirnames, filenames, parent in os.fwalk(work, onerror=fail, follow_symlinks=False):
        base = Path(dirpath)
        for name in [*dirnames, *filenames]:
            if name.lower() != ".git":
                continue
            if stat.S_ISDIR(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
                shutil.rmtree(name, dir_fd=parent)
            else:
                os.unlink(name, dir_fd=parent)
            removed.append((base / name).relative_to(work).as_posix())
        # Don't walk into a directory just deleted.
        dirnames[:] = [name for name in dirnames if name.lower() != ".git"]
    return removed


def git_bytes(git_dir: Path, work: Path, *args: str) -> bytes:
    """The output of a Git command on git_dir with work as its work tree,
    with SAFE_CONFIG, as Git gave it, raising RuntimeError if it fails."""
    cmd = ["git", f"--git-dir={git_dir}", f"--work-tree={work}", *SAFE_CONFIG, *args]
    try:
        return subprocess.run(cmd, cwd=work, env=checkout.git_env(), check=True, capture_output=True).stdout
    except FileNotFoundError as exc:
        raise RuntimeError("Required executable not found: git") from exc
    except subprocess.CalledProcessError as exc:
        details = exc.stderr.decode(errors="replace").strip() or f"exit code {exc.returncode}"
        raise RuntimeError(f"Command failed: {shlex.join(cmd)}\n{details}") from exc


def git(git_dir: Path, work: Path, *args: str) -> str:
    """git_bytes' output as text. Bytes that aren't UTF-8, such as in a
    Latin-1 file name, decode as surrogate escapes, and line endings stay as
    Git gave them."""
    return git_bytes(git_dir, work, *args).decode(errors="surrogateescape")


def stage(git_dir: Path, work: Path) -> list[Change]:
    """Stage everything that differs in work from git_dir's HEAD, and return the changes."""
    git(git_dir, work, "add", "--all")
    # -z, so a path that isn't plain ASCII comes unquoted, and --no-renames, so each entry names one path.
    output = git(git_dir, work, "diff", "--cached", "--numstat", "--no-renames", "-z")
    changes: list[Change] = []
    for entry in output.split("\0"):
        if not entry:
            continue
        added, deleted, path = entry.split("\t", 2)
        changes.append(Change(path, None if added == "-" else int(added), None if deleted == "-" else int(deleted)))
    return changes


def diff(git_dir: Path, work: Path) -> bytes:
    """The staged diff's bytes as Git gave them, without running an external
    diff or textconv program."""
    return git_bytes(git_dir, work, "diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary")


def check(changes: list[Change], *, max_files: int, max_lines: int) -> None:
    """Raise RuntimeError if changes touch more than max_files files, or add
    and delete more than max_lines lines in all."""
    if len(changes) > max_files:
        raise RuntimeError(f"The change touches {len(changes)} files, more than --max-files {max_files}.")
    lines = sum((change.added or 0) + (change.deleted or 0) for change in changes)
    if lines > max_lines:
        raise RuntimeError(f"The change adds and deletes {lines} lines, more than --max-lines {max_lines}.")


def commit_and_push(git_dir: Path, work: Path, *, branch: str, message: str) -> None:
    """Commit what stage() staged with message, and push it to a new branch on
    the checkout's ``pull_request.REMOTE``, with Git's own credentials."""
    git(git_dir, work, "commit", "--quiet", "--message", message)
    git(git_dir, work, "push", "--quiet", pull_request.REMOTE, f"HEAD:refs/heads/{branch}")
