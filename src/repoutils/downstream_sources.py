"""`downstream bump`'s removal of a downstream's `[tool.uv.sources]` entry
for the upstream package, when a release replaces it, kept apart from the
command for length.

A downstream can take the package from a commit rather than from a release:

- a Git source of the upstream's repository at a `rev`, such as the one that
  `repoutils create` writes when run from a build of a commit;
- TestPyPI's index, which a dev version's bump, or `create` run from a dev
  build, adds.

A release's bump removes either source, and with the TestPyPI one, TestPyPI's
index if nothing else uses it, but only if the release's tag contains the
commit: the Git source's `rev`, or the commit in the dev build's
`build_info.json`. Then the release has everything the source was there for.
Any other source for the package fails, as before.
Stdlib-only, like every repoutils module."""

import copy
import hashlib
import io
import json
import re
import tomllib
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoutils import config, downstream_actions, downstream_pins, pypi_provenance, release_versions, text_files
from repoutils.commands.requirements_min_versions import normalize_package_name
from repoutils.locked_actions import BUILD_INFO
from repoutils.upstream_history import REV_RE, contains

_HASH_RE = re.compile(r"[0-9a-f]{40}")
# A table's header, and the headers of the tables that remove() changes, up to spacing and a comment.
_HEADER_RE = re.compile(r"[ \t]*\[.*")
_SOURCES_RE = re.compile(r"[ \t]*\[[ \t]*tool[ \t]*\.[ \t]*uv[ \t]*\.[ \t]*sources[ \t]*\][ \t]*(?:#.*)?")
_INDEX_RE = re.compile(r"[ \t]*\[\[[ \t]*tool[ \t]*\.[ \t]*uv[ \t]*\.[ \t]*index[ \t]*\]\][ \t]*(?:#.*)?")
_ENTRY_RE = re.compile(r"""[ \t]*(["']?)(?P<name>[A-Za-z0-9._-]+)\1[ \t]*=.*""")


@dataclass(frozen=True)
class Removal:
    """A source of the package that a release's bump removes."""

    # Its key in [tool.uv.sources].
    key: str
    # What it is, for the pull request's description.
    description: str
    # The name of TestPyPI's index, which goes too if nothing else uses it, or None for a Git source.
    index: str | None = None


def _upstream_url(url: str, upstream: str) -> bool:
    """Whether url is the upstream's repository on GitHub."""
    found = re.fullmatch(r"https://github\.com/([^/]+/[^/]+?)(?:\.git)?/?", url)
    # GitHub's names are case-insensitive.
    return found is not None and found[1].lower() == upstream.lower()


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as response:
        data: bytes = response.read()
    return data


def dev_commit(package: str, version: str) -> str:
    """The commit that TestPyPI's dev build version of package came from,
    from the build_info.json in its wheel, raising RuntimeError if it has
    none, or was built with uncommitted changes."""
    url = f"{pypi_provenance.TESTPYPI_URL}/pypi/{package}/{version}/json"
    try:
        release = pypi_provenance.get_json(url)
        wheels = [file for file in release.get("urls", []) if file.get("packagetype") == "bdist_wheel"]
        if not wheels:
            raise RuntimeError(f"TestPyPI has no wheel of {package} {version}, so bump it by hand")
        wheel = wheels[0]
        data = _download(str(wheel["url"]))
    except urllib.error.HTTPError as e:
        e.close()
        raise RuntimeError(f"TestPyPI answered HTTP {e.code} for {package} {version}'s wheel") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Reading {package} {version}'s wheel from TestPyPI failed: {e.reason}") from e
    name = str(wheel["filename"])
    if hashlib.sha256(data).hexdigest() != wheel.get("digests", {}).get("sha256"):
        raise RuntimeError(f"TestPyPI's {name} doesn't match the SHA-256 digest TestPyPI gives for it")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            found = [entry for entry in archive.namelist() if entry.rsplit("/", 1)[-1] == BUILD_INFO]
            info = json.loads(archive.read(found[0])) if len(found) == 1 else None
    except (zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise RuntimeError(f"TestPyPI's {name} can't be read: {e}") from e
    commit = info.get("commit") if isinstance(info, dict) else None
    dirty = info.get("dirty") if isinstance(info, dict) else None
    if not isinstance(commit, str) or not _HASH_RE.fullmatch(commit) or dirty is not False:
        raise RuntimeError(
            f"TestPyPI's {name} has no {BUILD_INFO} that names the commit it was built from, without uncommitted "
            "changes, so bump it by hand"
        )
    return commit


def _dev_versions(root: Path, pyproject: dict[str, Any], package: str) -> list[str]:
    """The dev versions of package that root's pins and uv.lock name."""
    found = {pin.version for pin in downstream_pins.pins(pyproject, package)}
    lockfile = root / "uv.lock"
    if lockfile.is_file():
        try:
            found |= downstream_pins.locked_versions(lockfile.read_text(encoding="utf-8"), package)
        except (tomllib.TOMLDecodeError, ValueError) as e:
            raise RuntimeError(f"{lockfile} isn't a valid lock file: {e}") from e
    return sorted((v for v in found if release_versions.is_dev(v)), key=release_versions.release_key)


def release_removal(root: Path, package: str, version: str, upstream: str, upstream_root: Path) -> Removal | None:
    """The source of package in root/pyproject.toml that the release
    version's bump removes, or None if there's none. Raises RuntimeError if
    there's a source it can't remove, or the tag of the release, in the
    upstream's checkout at upstream_root, doesn't contain its commit."""
    path = root / config.PYPROJECT
    pyproject = config.read_pyproject(path)
    uv = downstream_pins.uv_table(pyproject, path)
    normalized = normalize_package_name(package)
    found = [
        (key, source)
        for key, source in downstream_pins.sources(uv, path).items()
        if normalize_package_name(key) == normalized
    ]
    if not found:
        return None
    if len(found) > 1:
        raise RuntimeError(f"{path} [tool.uv.sources] has more than one source for {package}, so bump it by hand")
    key, source = found[0]
    tag = downstream_actions.tag(version)
    what = f"{path} [tool.uv.sources] takes {package} from {source!r}"
    if (
        isinstance(source, dict)
        and source.keys() == {"git", "rev"}
        and _upstream_url(str(source["git"]), upstream)
        and REV_RE.fullmatch(str(source["rev"]))
    ):
        rev = str(source["rev"])
        contains(upstream_root, rev, tag, what)
        return Removal(key, f"`{package}`'s Git source at `{rev}`")
    index = downstream_pins.test_index(uv, path)
    if index is not None and source == {"index": index}:
        dev = _dev_versions(root, pyproject, package)
        if not dev:
            raise RuntimeError(f"{what}, but pins no dev version of it, so bump it by hand")
        for each in dev:
            commit = dev_commit(package, each)
            contains(upstream_root, commit, tag, f"{what}, for {each}, built from {commit}")
        return Removal(key, f"`{package}`'s TestPyPI source, for {', '.join(dev)}", index)
    raise RuntimeError(
        f"{what}, and a release's bump removes only a Git source of {upstream} at a commit (`rev`), "
        "or TestPyPI's index, so bump it by hand"
    )


def _pruned(value: Any) -> Any:
    """value, without its empty tables, which uv reads as missing."""
    if not isinstance(value, dict):
        return value
    pruned = {key: _pruned(item) for key, item in value.items()}
    return {key: item for key, item in pruned.items() if item != {}}


def _uses_index(sources: dict[str, Any], index: str) -> bool:
    return any(
        isinstance(entry, dict) and entry.get("index") == index
        for source in sources.values()
        for entry in (source if isinstance(source, list) else [source])
    )


def _block(lines: list[str], header: int) -> range:
    """The lines of the table whose header is at header: the header, its
    keys, and the blank lines after them, but not comments before the next."""
    end = next((i for i in range(header + 1, len(lines)) if _HEADER_RE.fullmatch(lines[i].rstrip("\r\n"))), len(lines))
    last = header
    for i in range(header + 1, end):
        content = lines[i].strip()
        if content and not content.startswith("#"):
            last = i
    stop = last + 1
    while stop < end and not lines[stop].strip():
        stop += 1
    return range(header, stop)


def remove(root: Path, package: str, removal: Removal) -> None:
    """Remove removal's source from root/pyproject.toml, and TestPyPI's
    index if nothing else uses it, changing nothing else, and raising
    RuntimeError, with the file unchanged, if it can't."""
    path = root / config.PYPROJECT
    text = text_files.read(path)
    before = tomllib.loads(text)
    expected = copy.deepcopy(before)
    uv = expected["tool"]["uv"]
    del uv["sources"][removal.key]
    lines = text.splitlines(keepends=True)
    dropping: set[int] = set()
    by_hand = f"Removing {package}'s source from {path} would change more than that, so bump it by hand"
    headers = [i for i, line in enumerate(lines) if _SOURCES_RE.fullmatch(line.rstrip("\r\n"))]
    if len(headers) != 1:
        raise RuntimeError(by_hand)
    block = _block(lines, headers[0])
    normalized = normalize_package_name(package)
    entries = [
        i
        for i in block
        if (match := _ENTRY_RE.fullmatch(lines[i].rstrip("\r\n")))
        and normalize_package_name(match["name"]) == normalized
    ]
    if len(entries) != 1:
        raise RuntimeError(by_hand)
    dropping.add(entries[0])
    if all(i in dropping or i == block.start or not lines[i].strip() for i in block):
        dropping.update(block)
    if removal.index is not None and "index" in uv and not _uses_index(uv["sources"], removal.index):
        uv["index"] = [entry for entry in uv["index"] if entry.get("name") != removal.index]
        if not uv["index"]:
            del uv["index"]
        for header in (i for i, line in enumerate(lines) if _INDEX_RE.fullmatch(line.rstrip("\r\n"))):
            block = _block(lines, header)
            try:
                table = tomllib.loads("".join(lines[i] for i in block if i != header))
            except tomllib.TOMLDecodeError:
                continue
            if table.get("name") == removal.index:
                dropping.update(block)
    kept = [line for i, line in enumerate(lines) if i not in dropping]
    # A table removed from the end of the file leaves the blank line before it.
    while dropping and max(dropping) == len(lines) - 1 and kept and not kept[-1].strip():
        kept.pop()
    after = "".join(kept)
    try:
        same = _pruned(tomllib.loads(after)) == _pruned(expected)
    except tomllib.TOMLDecodeError:
        same = False
    if not same:
        raise RuntimeError(by_hand)
    text_files.write(path, after)
