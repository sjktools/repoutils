"""Commit a job's changes and bundle its new commits, for a push job to push.

Called by ``repoutils autofix bundle``, which the ``autofix-bundle``,
``autofix-relock`` and ``dependabot-fix`` actions run. It's the producing half of
``repoutils push-bundle``: the job that runs a branch's code holds no token that
can push, so it hands its commits over as a Git bundle artifact instead.

It stages the given paths (or, with none, every tracked file that changed),
commits them if anything is staged, and then, if the checkout's head has moved
on from the start commit, writes the commits from there to the head to a bundle.
A commit the job made before, such as the merge of a pull request's base, goes
into the bundle even when there's nothing more to commit.
"""

import subprocess
from collections.abc import Sequence
from pathlib import Path

from repoutils.checkout import git_env


class BundleError(RuntimeError):
    """Git failed, or the checkout isn't on top of the start commit."""


def _git(*args: str, ok: tuple[int, ...] = (0,)) -> tuple[int, str]:
    """Git's exit code, which must be one of `ok`, and its output, stripped."""
    result = subprocess.run(["git", *args], env=git_env(), stdout=subprocess.PIPE, text=True, check=False)
    if result.returncode not in ok:
        raise BundleError(f"`git {' '.join(args)}` exited with code {result.returncode}")
    return result.returncode, result.stdout.strip()


def _commit(ref: str) -> str:
    try:
        return _git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")[1]
    except BundleError:
        raise BundleError(f"{ref} isn't a commit in this checkout") from None


def bundle(output: Path, start: str, message: str, paths: Sequence[str] = ()) -> str | None:
    """Commit the changes to `paths` (every tracked file, if none) with
    `message`, and bundle the commits from `start` to the head in `output`.

    Returns the head it bundled, or None if the head is still `start`, when it
    writes no bundle."""
    start_commit = _commit(start)
    if paths:
        _git("add", "--", *paths)
    else:
        _git("add", "--update")
    if _git("diff", "--staged", "--quiet", ok=(0, 1))[0]:
        _git("commit", "--quiet", "--no-verify", "--message", message)
    head = _commit("HEAD")
    if head == start_commit:
        return None
    if _git("merge-base", "--is-ancestor", start_commit, head, ok=(0, 1))[0]:
        raise BundleError(f"the head, {head}, doesn't descend from {start}")
    output.parent.mkdir(parents=True, exist_ok=True)
    _git("bundle", "create", "--quiet", str(output), f"{start_commit}..HEAD")
    return head
