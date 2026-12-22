"""Merge a pull request's base ref into its branch, resolving conflicts in lock files and ``pyproject.toml``.

Called by ``repoutils autofix merge`` (and the ``autofix-merge`` composite action)
in ``fix.yml``. When ``git merge <base-ref> --no-edit`` conflicts, it checks that
every unmerged path is on the allowlist (by default ``pyproject.toml``,
``uv.lock`` and ``.github/workflows/actions.lock``) and is a regular file
present on both sides:

- ``pyproject.toml``: merges the three versions with ``toml_merge``, which
  allows adjacent edits and checks the result against a merge of the parsed
  files. It's resolved first, so ``uv lock`` re-locks against the merged file.
- ``.github/workflows/actions.lock``: takes the base's copy (``--theirs``), which
  preserves the commits the base already verified; ``just fix`` then regenerates
  it for the merged workflows.
- ``uv.lock``: starts from the base's copy and re-locks with ``uv lock``, passing
  ``--upgrade-package`` only for the packages the branch changed relative to the
  merge base (skipping any the base already moved to the same version), reusing
  ``dependabot_relock``'s lockfile diffing logic.

If any other path conflicts, if ``toml_merge`` can't merge ``pyproject.toml``,
if a file has a modify/delete or mode conflict, if both branches changed the
same package in ``uv.lock`` to different versions, if ``uv lock`` fails, or if
it doesn't keep a package at the versions a branch changed it to, the merge is
aborted cleanly and an error is raised.
"""

import posixpath
import subprocess
from collections.abc import Sequence

from repoutils import toml_merge
from repoutils.checkout import git_env
from repoutils.commands.dependabot_relock import LOCK_PATH, locked_versions, upgrade_args
from repoutils.locked_actions import ACTIONS_LOCK

PYPROJECT_STR = "pyproject.toml"
UV_LOCK_STR = str(LOCK_PATH)
ACTIONS_LOCK_STR = str(ACTIONS_LOCK)
DEFAULT_ALLOW_CONFLICT_PATHS: tuple[str, ...] = (PYPROJECT_STR, UV_LOCK_STR, ACTIONS_LOCK_STR)
_SUPPORTED_PATHS = frozenset(DEFAULT_ALLOW_CONFLICT_PATHS)
_REGULAR_MODES = frozenset({"100644", "100755"})


def _normalize(path: str) -> str:
    if not path:
        raise ValueError("a conflict path rule is empty")
    normalized = posixpath.normpath(path.strip("/") or ".")
    return "" if normalized == "." else normalized


def _git_bytes(*args: str) -> bytes:
    return subprocess.run(["git", *args], env=git_env(), capture_output=True, check=True).stdout


def _git_text(*args: str) -> str:
    return subprocess.run(["git", *args], env=git_env(), capture_output=True, text=True, check=True).stdout


def _merge_in_progress() -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "MERGE_HEAD"],
        env=git_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0


def _unmerged_stages() -> dict[str, dict[int, tuple[str, str]]]:
    """Map each unmerged path to ``{stage: (mode, oid)}`` from ``git ls-files --unmerged -z``."""
    raw = _git_bytes("ls-files", "--unmerged", "-z").decode("utf-8", "surrogateescape")
    stages: dict[str, dict[int, tuple[str, str]]] = {}
    for entry in raw.split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, oid, stage = meta.split(" ")
        stages.setdefault(path, {})[int(stage)] = (mode, oid)
    return stages


def _cat_blob(oid: str) -> str:
    return _git_bytes("cat-file", "blob", oid).decode("utf-8")


def _resolve_actions_lock() -> None:
    _git_text("checkout", "--theirs", "--", ACTIONS_LOCK_STR)
    _git_text("add", "--", ACTIONS_LOCK_STR)


def _resolve_pyproject(path_stages: dict[int, tuple[str, str]]) -> None:
    if 1 not in path_stages:
        raise RuntimeError(f"cannot resolve {PYPROJECT_STR} conflict: both branches added it")
    base, ours, theirs = (_cat_blob(path_stages[stage][1]) for stage in (1, 2, 3))
    try:
        merged = toml_merge.merge(base, ours, theirs)
    except toml_merge.TomlConflict as error:
        raise RuntimeError(f"cannot resolve {PYPROJECT_STR} conflict: {error}") from error
    with open(PYPROJECT_STR, "w", encoding="utf-8", newline="") as file:
        file.write(merged)
    _git_text("add", "--", PYPROJECT_STR)


def _resolve_uv_lock(path_stages: dict[int, tuple[str, str]]) -> None:
    ancestor_versions = locked_versions(_cat_blob(path_stages[1][1])) if 1 in path_stages else {}
    ours_versions = locked_versions(_cat_blob(path_stages[2][1]))
    theirs_lock = _cat_blob(path_stages[3][1])
    theirs_versions = locked_versions(theirs_lock)

    divergent = [
        name
        for name in sorted(ours_versions.keys() | theirs_versions.keys() | ancestor_versions.keys())
        if ours_versions.get(name) != ancestor_versions.get(name)
        and theirs_versions.get(name) != ancestor_versions.get(name)
        and ours_versions.get(name) != theirs_versions.get(name)
    ]
    if divergent:
        raise RuntimeError(f"cannot resolve {UV_LOCK_STR} conflict: both branches changed " + ", ".join(divergent))

    # Skip packages that the base already has at the branch's version.
    branch_upgrades = {
        name: versions for name, versions in ours_versions.items() if theirs_versions.get(name) != versions
    }
    uv_args = upgrade_args(ancestor_versions, branch_upgrades)

    LOCK_PATH.write_text(theirs_lock, encoding="utf-8")
    subprocess.run(["uv", "lock", *uv_args], check=True, capture_output=True, text=True)

    # --upgrade-package only prefers a version, so uv can settle on another one.
    # Each package either side changed must keep that side's versions.
    relocked = locked_versions(LOCK_PATH.read_text(encoding="utf-8"))
    moved = [
        name
        for name in sorted(ours_versions.keys() | theirs_versions.keys() | ancestor_versions.keys())
        if (wanted := _wanted(name, ancestor_versions, ours_versions, theirs_versions)) is not None
        and relocked.get(name) != wanted
    ]
    if moved:
        raise RuntimeError(
            f"re-locking {UV_LOCK_STR} didn't keep the versions the branches chose for " + ", ".join(moved)
        )
    _git_text("add", "--", UV_LOCK_STR)


def _wanted(
    name: str,
    ancestor: dict[str, tuple[str, ...]],
    ours: dict[str, tuple[str, ...]],
    theirs: dict[str, tuple[str, ...]],
) -> tuple[str, ...] | None:
    """The versions a side changed name to, or None if neither changed it.

    A package a side dropped needs no check: re-locking drops it if nothing
    needs it any more."""
    for side in (ours, theirs):
        if name in side and side[name] != ancestor.get(name):
            return side[name]
    return None


def merge(base_ref: str, *, allow_conflict_paths: Sequence[str] = DEFAULT_ALLOW_CONFLICT_PATHS) -> None:
    """Merge ``base_ref`` into HEAD, resolving conflicts only in ``allow_conflict_paths``."""
    allowed = {_normalize(path) for path in allow_conflict_paths}
    unsupported = sorted(allowed - _SUPPORTED_PATHS)
    if unsupported:
        raise ValueError(
            "cannot resolve conflicts in unsupported path(s): "
            + ", ".join(unsupported)
            + f" (supported: {', '.join(DEFAULT_ALLOW_CONFLICT_PATHS)})"
        )

    result = subprocess.run(
        ["git", "merge", base_ref, "--no-edit"],
        env=git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return
    if not _merge_in_progress():
        detail = result.stderr.strip() or result.stdout.strip()
        suffix = f": {detail}" if detail else ""
        raise RuntimeError(f"git merge {base_ref} failed (exit code {result.returncode}){suffix}")

    try:
        stages = _unmerged_stages()
        if not stages:
            raise RuntimeError(f"merge of {base_ref} stopped with no unmerged paths")

        disallowed = [path for path in sorted(stages) if path not in allowed]
        if disallowed:
            raise RuntimeError(f"merge conflicts with {base_ref} outside the allowed paths: " + ", ".join(disallowed))

        for path, path_stages in sorted(stages.items()):
            if 2 not in path_stages or 3 not in path_stages:
                raise RuntimeError(f"cannot resolve modify/delete conflict in {path}")
            ours_mode, _ = path_stages[2]
            theirs_mode, _ = path_stages[3]
            if ours_mode not in _REGULAR_MODES or theirs_mode not in _REGULAR_MODES:
                raise RuntimeError(
                    f"cannot resolve non-regular-file conflict in {path} (modes {ours_mode}, {theirs_mode})"
                )

        if PYPROJECT_STR in stages:
            _resolve_pyproject(stages[PYPROJECT_STR])
        if ACTIONS_LOCK_STR in stages:
            _resolve_actions_lock()
        if UV_LOCK_STR in stages:
            _resolve_uv_lock(stages[UV_LOCK_STR])

        _git_text("commit", "--no-edit")
    except BaseException:
        subprocess.run(
            ["git", "merge", "--abort"],
            env=git_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        raise
