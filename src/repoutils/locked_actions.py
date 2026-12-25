"""check-pins' check that a project runs a package and that package's GitHub
Actions from the same commit, and that pinned action references in Markdown
files match ``uv.lock``.

For each package in ``uv.lock`` whose ``Repository`` project URL names a
GitHub repository that ``.github/workflows/actions.lock`` has actions from, it
compares the commit that ``actions.lock`` records for each of those actions
with the commit in the installed wheel's ``build_info.json``, which
``build_info_hook`` writes. A package without that file only has its actions'
refs checked against ``v<version>``, with a warning. It also checks pinned
``owner/repo/.github/actions/<action>@v<version>`` references in Markdown files
against ``v<version>`` (only for a release, X.Y.Z), and ``fix_markdown`` updates
outdated ones. It reads only local files.
"""

import csv
import io
import json
import re
import sys
import tomllib
from collections import defaultdict
from dataclasses import dataclass, field
from importlib.metadata import Distribution
from pathlib import Path, PurePosixPath

from repoutils import markdown_actions, release_versions

ACTIONS_LOCK = Path(".github/workflows/actions.lock")
UV_LOCK = Path("uv.lock")
BUILD_INFO = "build_info.json"

# actions.lock is YAML that `gh actions-lock` writes in a fixed layout, so,
# with no YAML parser in the standard library, it's read line by line.
_SECTION_RE = re.compile(r"^(?P<name>[a-z_]+):\s*(?P<empty>\{\}|\[\])?\s*$")
_VERSION_RE = re.compile(r"^version:\s*'[^']*'\s*$")
SECTIONS = ("workflows", "dependencies")
# A workflow that uses no actions is written with an empty flow-style list.
_ENTRY_RE = re.compile(r"^ {4}'(?P<key>[^']+)':\s*(?P<empty>\[\])?\s*$")
_LIST_ITEM_RE = re.compile(r"^ {8}- '(?P<key>[^']+)'\s*$")
_FIELD_RE = re.compile(r"^ {8}(?P<name>[a-z_]+):\s*'(?P<value>[^']*)'\s*$")
# An action's key: owner/name, an optional path in the repository, and the ref.
_ACTION_RE = re.compile(r"^(?P<repo>[^/@\s]+/[^/@\s]+)(?:/[^@\s]+)?@(?P<ref>[^@\s]+)$")
_GITHUB_URL_RE = re.compile(r"^https?://(?:www\.)?github\.com/(?P<repo>[^/\s]+/[^/\s]+?)(?:\.git)?/?$", re.IGNORECASE)


class LockError(ValueError):
    """A lock file or build info this check can't read, so it can't tell
    whether the pins match."""


@dataclass(frozen=True)
class LockedAction:
    key: str
    repo: str
    ref: str
    commit: str


@dataclass(frozen=True)
class LockedPackage:
    name: str
    versions: list[str]
    distribution: Distribution
    repo: str
    # Whether uv.lock has it from an editable or virtual source: the project
    # itself, or a member of its workspace.
    own: bool = False
    # Whether uv.lock has it from a local directory or file (see local_packages).
    local: bool = False


@dataclass
class Result:
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # A line for each package whose actions match it.
    matched: list[str] = field(default_factory=list)


def read_actions_lock(text: str, path: Path = ACTIONS_LOCK) -> list[LockedAction]:
    """The actions that a workflow (or local action) in actions.lock uses
    directly. The actions those use in turn are left out, as they can pin
    their own repository's actions at another commit."""
    direct: set[str] = set()
    fields: dict[str, dict[str, str]] = {}
    sections: set[str] = set()
    section = entry = None
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if match := _SECTION_RE.match(line):
            section, entry = match["name"], None
            sections.add(section)
        elif _VERSION_RE.match(line):
            section = entry = None
        elif (match := _ENTRY_RE.match(line)) and (section == "workflows" or not match["empty"]):
            # A workflow with no actions has no list items to follow it.
            entry = None if match["empty"] else match["key"]
            if section == "dependencies":
                fields[match["key"]] = {}
        elif section == "workflows" and entry is not None and (match := _LIST_ITEM_RE.match(line)):
            direct.add(match["key"])
        elif section == "dependencies" and entry is not None and (match := _FIELD_RE.match(line)):
            fields[entry][match["name"]] = match["value"]
        elif section == "dependencies" and entry is not None and line.startswith(" " * 8):
            continue  # The actions this one uses, which aren't checked.
        else:
            raise LockError(f"{path}:{number}: unexpected line {line.strip()!r}")
    if missing := [name for name in SECTIONS if name not in sections]:
        raise LockError(f"{path}: no {' or '.join(missing)} section")
    actions: list[LockedAction] = []
    for key in sorted(direct):
        action = _ACTION_RE.match(key)
        if action is None:
            raise LockError(f"{path}: {key!r} isn't of the form owner/name[/path]@ref")
        if key not in fields:
            raise LockError(f"{path}: {key} has no entry under dependencies")
        entry_fields = fields[key]
        if "ref" not in entry_fields or "commit" not in entry_fields:
            raise LockError(f"{path}: {key} has no ref or no commit")
        # A commit is recorded as e.g. sha1-<hex>.
        commit = entry_fields["commit"].rpartition("-")[2]
        actions.append(LockedAction(key, action["repo"].lower(), entry_fields["ref"], commit))
    return actions


def read_uv_lock(text: str, path: Path = UV_LOCK) -> dict[str, list[str]]:
    """Each package's versions in uv.lock, by name. A package can have more
    than one, for different markers. A package with no version (the project
    itself, when it's virtual) is left out."""
    try:
        lock = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise LockError(f"{path}: {e}") from e
    packages = lock.get("package", [])
    if not isinstance(packages, list):
        raise LockError(f"{path}: package isn't a list of tables")
    versions: dict[str, list[str]] = {}
    for package in packages:
        if not isinstance(package, dict) or not isinstance(package.get("name"), str):
            raise LockError(f"{path}: a package has no name")
        if "version" not in package:
            continue
        if not isinstance(version := package["version"], str):
            raise LockError(f"{path}: {package['name']}'s version isn't a string")
        versions.setdefault(package["name"], []).append(version)
    return versions


def own_packages(text: str) -> set[str]:
    """The packages in uv.lock that come from an editable or virtual source,
    which are the project itself and the members of its workspace. Call it
    only on text that read_uv_lock has read, as it doesn't check it."""
    return {
        package["name"]
        for package in tomllib.loads(text).get("package", [])
        if isinstance(package, dict)
        and isinstance(source := package.get("source"), dict)
        and ("editable" in source or "virtual" in source)
    }


def local_packages(text: str) -> set[str]:
    """The packages in uv.lock that come from a local directory or file that
    isn't editable, such as the checkout of a package that ``repoutils create``
    makes a project depend on. A package that uv.lock also has from another
    source, as under other markers, isn't one, as the installed copy may be
    that one. Call it only on text that read_uv_lock has read."""
    local: set[str] = set()
    other: set[str] = set()
    for package in tomllib.loads(text).get("package", []):
        if isinstance(package, dict) and isinstance(source := package.get("source"), dict):
            (local if "directory" in source or "path" in source else other).add(package["name"])
    return local - other


def repository(distribution: Distribution) -> str | None:
    """The owner/name of the GitHub repository that a distribution's
    ``Repository`` project URL names, in lower case, or None."""
    for entry in distribution.metadata.get_all("Project-URL") or []:
        label, _, url = entry.partition(",")
        # Labels compare as PEP 753 normalizes them.
        if re.sub(r"[^a-z0-9]", "", label.lower()) == "repository":
            match = _GITHUB_URL_RE.match(url.strip())
            return match["repo"].lower() if match else None
    return None


def build_info(distribution: Distribution, name: str) -> tuple[str, bool] | None:
    """The commit in a distribution's build_info.json, and whether the build
    was dirty, or None if the distribution has none or its commit is null.
    The file is found through the distribution's RECORD, wherever the build
    hook's ``file`` put it. RECORD is read itself, as Distribution.files leaves
    out the files that are missing, and a missing build_info.json is an error."""
    text = distribution.read_text("RECORD")
    if text is None:
        raise LockError(f"{name} has no readable RECORD, so its {BUILD_INFO} can't be found")
    record = csv.reader(io.StringIO(text))
    found = [row[0] for row in record if row and PurePosixPath(row[0]).name == BUILD_INFO]
    if not found:
        return None
    if len(found) > 1:
        raise LockError(f"{name} has more than one {BUILD_INFO}: {', '.join(sorted(found))}")
    path = Path(str(distribution.locate_file(found[0])))
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise LockError(f"{name}'s {path} can't be read: {e}") from e
    commit = info.get("commit") if isinstance(info, dict) else None
    dirty = info.get("dirty") if isinstance(info, dict) else None
    # The hook writes both as null, or a commit and a boolean.
    if isinstance(commit, str) and isinstance(dirty, bool):
        return commit, dirty
    if isinstance(info, dict) and {"commit", "dirty"} <= info.keys() and commit is None and dirty is None:
        return None
    raise LockError(f'{name}\'s {path} isn\'t of the form {{"commit": ..., "dirty": ...}}')


def check_package(
    name: str, versions: list[str], distribution: Distribution, actions: list[LockedAction], local: bool = False
) -> Result:
    """Compare one installed package, at one of uv.lock's versions of it,
    with the actions from its repository. A local package (see
    local_packages) built with uncommitted changes gets a warning rather than
    a problem, as a local checkout is expected to have them."""
    result = Result()
    locked = distribution.version
    if locked not in versions:
        raise LockError(
            f"{name} {locked} is installed, but uv.lock pins {' or '.join(versions)}, so its actions can't be checked "
            "(run uv sync)"
        )
    info = build_info(distribution, name)
    if info is None:
        tag = f"v{locked}"
        result.warnings.extend(
            f"warning: {name} {locked} has no {BUILD_INFO}, so only {action.key}'s ref was checked "
            f"against {tag}, not its commit"
            for action in actions
        )
        result.problems.extend(
            f"actions.lock: {action.key} is at {action.ref}, but uv.lock pins {name} {locked}, so it should be {tag}"
            for action in actions
            if action.ref != tag
        )
        if not result.problems:
            result.matched.append(f"{name} {locked}'s actions are at {tag}")
        return result
    commit, dirty = info
    if dirty and local:
        result.warnings.append(
            f"warning: {name} {locked} comes from a local path with uncommitted changes to {commit[:12]},"
            " which its actions at that commit don't have"
        )
    elif dirty:
        result.problems.append(f"{name} {locked} was built with uncommitted changes to {commit[:12]}")
    result.problems.extend(
        f"actions.lock: {action.key} is at commit {action.commit[:12]}, but uv.lock's {name} {locked} "
        f"was built from {commit[:12]}"
        for action in actions
        if action.commit.lower() != commit.lower()
    )
    if not result.problems:
        result.matched.append(f"{name} {locked}'s actions are at its commit {commit[:12]}")
    return result


def locked_packages(root: Path, path: list[str] | None = None) -> dict[str, list[LockedPackage]]:
    """Installed packages in root's uv.lock that have a GitHub Repository
    project URL, grouped by lowercased owner/name. Packages are looked up in
    path, or else sys.path. Returns {} if root has no uv.lock."""
    uv_lock = root / UV_LOCK
    if not uv_lock.is_file():
        return {}
    try:
        uv_text = uv_lock.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise LockError(str(e)) from e
    by_repo: dict[str, list[LockedPackage]] = defaultdict(list)
    locked = read_uv_lock(uv_text, UV_LOCK)
    own = own_packages(uv_text)
    local = local_packages(uv_text)
    for name, versions in sorted(locked.items()):
        distribution = _find(name, path)
        repo = repository(distribution) if distribution is not None else None
        if distribution is None or repo is None:
            continue
        by_repo[repo].append(LockedPackage(name, versions, distribution, repo, name in own, name in local))
    return dict(by_repo)


def _markdown_check(
    root: Path, by_repo: dict[str, list[LockedPackage]]
) -> tuple[list[tuple[markdown_actions.Reference, str]], list[str], list[str]]:
    """Inspect Markdown action references for repositories in by_repo,
    leaving out the project's own repository, whose documents can name a
    version it hasn't released yet. Returns (updates, problems, matched)."""
    by_repo = {repo: pkgs for repo, pkgs in by_repo.items() if not any(pkg.own for pkg in pkgs)}
    if not by_repo:
        return [], [], []
    try:
        refs = markdown_actions.references(root, set(by_repo))
    except (OSError, ValueError) as e:
        raise LockError(str(e)) from e
    by_ref_repo: dict[str, list[markdown_actions.Reference]] = defaultdict(list)
    for ref in refs:
        by_ref_repo[ref.repo].append(ref)
    updates: list[tuple[markdown_actions.Reference, str]] = []
    problems: list[str] = []
    matched: list[str] = []
    for repo in sorted(by_ref_repo):
        pkgs = by_repo[repo]
        for pkg in pkgs:
            locked = pkg.distribution.version
            if locked not in pkg.versions:
                raise LockError(
                    f"{pkg.name} {locked} is installed, but uv.lock pins {' or '.join(pkg.versions)}, "
                    "so its actions can't be checked (run uv sync)"
                )
        distinct = {pkg.distribution.version for pkg in pkgs}
        if len(distinct) > 1:
            detail = ", ".join(f"{pkg.name} {pkg.distribution.version}" for pkg in pkgs)
            raise LockError(
                f"uv.lock has multiple packages from {repo} at different versions ({detail}), "
                "so its Markdown action references can't be checked"
            )
        pkg = pkgs[0]
        locked = pkg.distribution.version
        # A Markdown reference can only name a release's tag.
        if not release_versions.is_release(locked):
            continue
        tag = f"v{locked}"
        repo_problems: list[str] = []
        for ref in by_ref_repo[repo]:
            if ref.ref != tag:
                updates.append((ref, tag))
                repo_problems.append(
                    f"{ref.file}:{ref.line} references {ref.action}@{ref.ref}, "
                    f"but uv.lock pins {pkg.name} {locked}, so it should be {tag}"
                )
        if repo_problems:
            problems.extend(repo_problems)
        else:
            matched.append(f"{pkg.name} {locked}'s Markdown action references are at {tag}")
    return updates, problems, matched


def fix_markdown(root: Path, path: list[str] | None = None) -> tuple[list[str], int]:
    """Update outdated Markdown action references in root to match uv.lock.
    Returns (modified relative paths, number of references updated). Raises
    LockError if it can't read a file or determine the expected version."""
    by_repo = locked_packages(root, path)
    updates, _, _ = _markdown_check(root, by_repo)
    if not updates:
        return [], 0
    try:
        files = markdown_actions.replace(root, updates)
    except (OSError, RuntimeError, ValueError) as e:
        raise LockError(str(e)) from e
    return files, len(updates)


def check(root: Path, path: list[str] | None = None) -> Result:
    """Check every package in root's uv.lock whose repository has actions in
    its actions.lock or pinned action references in its Markdown files.
    Packages are looked up in path, or else sys.path. A package that isn't
    installed is skipped, as only its installed metadata names its repository.
    Raises LockError if it can't tell whether they match."""
    result = Result()
    if not (root / UV_LOCK).is_file():
        return result
    by_repo = locked_packages(root, path)
    actions_lock = root / ACTIONS_LOCK
    if actions_lock.is_file():
        try:
            actions_text = actions_lock.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise LockError(str(e)) from e
        actions = read_actions_lock(actions_text, ACTIONS_LOCK)
        repos = {action.repo for action in actions}
        for pkg in sorted((p for pkgs in by_repo.values() for p in pkgs), key=lambda p: p.name):
            if pkg.repo not in repos:
                continue
            found = check_package(
                pkg.name,
                pkg.versions,
                pkg.distribution,
                [action for action in actions if action.repo == pkg.repo],
                pkg.local,
            )
            result.problems += found.problems
            result.warnings += found.warnings
            result.matched += found.matched
    _, md_problems, md_matched = _markdown_check(root, by_repo)
    result.problems += md_problems
    result.matched += md_matched
    return result


def _find(name: str, path: list[str] | None) -> Distribution | None:
    """The first distribution of that name in path, as importlib.metadata
    would find it."""
    return next(iter(Distribution.discover(name=name, path=sys.path if path is None else path)), None)
