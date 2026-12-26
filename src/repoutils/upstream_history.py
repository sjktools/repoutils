"""Whether a release of the upstream contains a commit, for `downstream bump`.

A downstream can pin the upstream at a commit rather than at a release: a
`uses:` of its actions at a full commit hash, a `[tool.uv.sources]` Git
source at a `rev`, or a TestPyPI dev build of a commit. `downstream bump`
moves such a pin to a release only if the commit is an ancestor of the
release's tag, as the release then has everything the pin was there for.

`contains` checks that with `git merge-base --is-ancestor` in the upstream's
checkout, which `downstream bump` runs in, so it needs no request to GitHub,
but it needs the checkout's full history and its tags. A shallow checkout, a
missing tag or a commit that the checkout lacks fail with their own message,
rather than read as a commit the release doesn't contain.
Stdlib-only, like every repoutils module."""

import re
import subprocess
from pathlib import Path

from repoutils.checkout import git_env

# A commit hash, which may be abbreviated, as a `rev` of a Git source can be.
REV_RE = re.compile(r"[0-9a-f]{7,40}")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=root, env=git_env(), capture_output=True, text=True, check=False)


def contains(root: Path, rev: str, tag: str, what: str) -> str:
    """The full hash of rev, a commit hash, which may be abbreviated, in the
    checkout at root, after checking that the tag contains it. Raises
    RuntimeError, starting with what, the pin that names rev, if it doesn't,
    or if the checkout can't tell: it's shallow, or lacks the tag or rev."""
    shown = root.resolve()
    shallow = _git(root, "rev-parse", "--is-shallow-repository")
    if shallow.returncode:
        raise RuntimeError(
            f"{what}, and bump can't tell whether {tag} contains that commit, as {shown} isn't a Git checkout: "
            f"{shallow.stderr.strip()}"
        )
    if shallow.stdout.strip() == "true":
        raise RuntimeError(
            f"{what}, and bump can't tell whether {tag} contains that commit, as {shown} is a shallow checkout: "
            "check out the upstream with its full history (fetch-depth: 0)"
        )
    if _git(root, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}").returncode:
        raise RuntimeError(
            f"{what}, and bump can't tell whether {tag} contains that commit, as {shown} has no tag {tag}: "
            "fetch the upstream's tags"
        )
    found = _git(root, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    commit = found.stdout.strip()
    # A ref named like a commit hash would win over the commit.
    if found.returncode or not commit.startswith(rev):
        raise RuntimeError(
            f"{what}, and {shown} has no commit {rev}, so it may be on a fork or a branch that the checkout lacks: "
            "bump it by hand"
        )
    ancestor = _git(root, "merge-base", "--is-ancestor", commit, f"refs/tags/{tag}")
    if ancestor.returncode == 1:
        raise RuntimeError(f"{what}, which {tag} doesn't contain, so bump it by hand")
    if ancestor.returncode:
        raise RuntimeError(f"{what}, and checking whether {tag} contains it failed: {ancestor.stderr.strip()}")
    return commit
