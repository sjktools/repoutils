"""Check for, or bump to, a newer GitHub release of a project whose release
assets this project pins by digest.

Dependabot doesn't track release assets, so nothing else says when such a
project has a new release. Each ``[tool.repoutils.github-releases.<name>]``
table in pyproject.toml names a repository, the glob patterns of the asset
names to pin, and the pins file to write them to. A release counts once it's
neither a draft nor a prerelease, and was published at least ``cooldown-days``
ago (default 7, as with Dependabot's cooldown), and the newest such release is
the one to pin. A table's ``rewrite`` setting lists other files that hold the
pinned assets' download URLs and digests, which ``bump`` rewrites too.
Stdlib-only, like every repoutils module."""

import argparse
import contextlib
import fnmatch
import os
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from repoutils import config, github, pull_request, release_pins, text_files
from repoutils.docstrings import summary

SECTION = "github-releases"
# `bump --pr` pushes its commit to BRANCH_PREFIX + <name>/<tag>.
BRANCH_PREFIX = f"{SECTION}/"
DEFAULT_COOLDOWN_DAYS = 7
PER_PAGE = 100
# A name `bump --pr` can put in a branch name, with no / so that the branch's tag can't be confused with it.
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class Upstream:
    """One ``[tool.repoutils.github-releases.<name>]`` table."""

    name: str
    repo: str
    file: Path
    assets: list[str]
    cooldown_days: int
    # Other files that hold the pinned assets' download URLs and digests, which bump rewrites.
    rewrite: list[Path] = field(default_factory=list[Path])


@dataclass(frozen=True)
class Release:
    tag: str
    published: datetime
    url: str
    assets: list[dict[str, Any]]


def upstreams(root: Path = Path()) -> list[Upstream]:
    """Every table under ``[tool.repoutils.github-releases]``, in order."""
    found: list[Upstream] = []
    for name, table in config.section(SECTION, root).items():
        where = f"[tool.repoutils.{SECTION}.{config.toml_key(name)}]"
        if not isinstance(table, dict):
            raise config.ConfigError(f"{where} must be a table")
        if not _NAME_RE.fullmatch(name):
            raise config.ConfigError(f"{where}: the name must be letters, digits, '_', '.' and '-' only")
        unknown = sorted(set(table) - {"repo", "file", "assets", "cooldown-days", "rewrite"})
        if unknown:
            raise config.ConfigError(f"{where} has unknown setting(s): {', '.join(unknown)}")
        repo, file = table.get("repo"), table.get("file")
        if not isinstance(repo, str) or not _REPO_RE.fullmatch(repo):
            raise config.ConfigError(f"{where} repo must be the repository's owner/name")
        if not isinstance(file, str) or not file:
            raise config.ConfigError(f"{where} file must be the path of the pins file")
        assets = config.string_list(table, "assets", [], where)
        if not assets:
            raise config.ConfigError(f"{where} assets must list at least one glob pattern")
        cooldown = config.integer(table, "cooldown-days", DEFAULT_COOLDOWN_DAYS, where)
        rewrite = config.string_list(table, "rewrite", [], where)
        for setting, path in [("file", file), *(("rewrite", path) for path in rewrite)]:
            if not path or not (root / path).resolve().is_relative_to(root.resolve()):
                raise config.ConfigError(f"{where} {setting} must be a path inside the project, not {path!r}")
        found.append(Upstream(name, repo, root / file, assets, cooldown, [root / path for path in rewrite]))
    files = [upstream.file.resolve() for upstream in found]
    if len(set(files)) < len(files):
        raise config.ConfigError(f"Two [tool.repoutils.{SECTION}] tables have the same file")
    return found


def _releases(repo: str, token: str) -> Iterator[dict[str, Any]]:
    """Every release of repo the token can see, fetching each page only when it's reached."""
    return github.paginate(f"{github.API_URL}/repos/{repo}/releases", token, per_page=PER_PAGE)


def _release(data: dict[str, Any]) -> Release:
    published = datetime.fromisoformat(str(data["published_at"]))
    return Release(str(data["tag_name"]), published, str(data["html_url"]), list(data.get("assets", [])))


@dataclass(frozen=True)
class Status:
    """An upstream's pins, its newest release past its cooldown, if it has
    one, and whether that's newer than the release the pins file has in use."""

    pins: release_pins.Pins
    newest: Release | None
    newer: bool


def status(upstream: Upstream, token: str, now: datetime) -> Status:
    """Whether upstream has a newer release past its cooldown than the one its
    pins file has in use. Never counts an older release as newer, so a release
    pinned by hand during its cooldown stays."""
    pins = release_pins.read(upstream.file, upstream.repo)
    cutoff = now - timedelta(days=upstream.cooldown_days)
    newest: Release | None = None
    current: Release | None = None
    for data in _releases(upstream.repo, token):
        if data.get("draft") or not data.get("published_at"):
            continue
        if data.get("tag_name") == pins.current:
            current = _release(data)
        if data.get("prerelease"):
            continue
        # The listing is in order of creation, which a draft published later breaks, so this checks them all.
        release = _release(data)
        if release.published <= cutoff and (newest is None or release.published > newest.published):
            newest = release
    if pins.current is not None and current is None:
        raise RuntimeError(
            f"{upstream.file} has release {pins.current} in use, but {upstream.repo} has no published release "
            "with that tag"
        )
    newer = newest is not None and (current is None or newest.published > current.published)
    return Status(pins, newest, newer)


def assets(upstream: Upstream, release: Release) -> dict[str, str]:
    """The digest of each of release's assets that upstream's patterns match,
    by name. Raises RuntimeError if a pattern matches none, or an asset has no
    sha256 digest, which GitHub gives only for assets uploaded since June 2025."""
    found: dict[str, str] = {}
    for pattern in upstream.assets:
        matched = [asset for asset in release.assets if fnmatch.fnmatchcase(str(asset.get("name")), pattern)]
        if not matched:
            raise RuntimeError(
                f"Release {release.tag} of {upstream.repo} has no asset matching {pattern}: {release.url}"
            )
        for asset in matched:
            digest = asset.get("digest")
            if not isinstance(digest, str) or not release_pins.DIGEST_RE.fullmatch(digest):
                raise RuntimeError(
                    f"GitHub gives no sha256 digest for asset {asset['name']} of release {release.tag} "
                    f"of {upstream.repo}, so pin it by hand: {release.url}"
                )
            found[str(asset["name"])] = digest
    return found


def download_url(repo: str, tag: str, name: str) -> str:
    """The URL that asset name of release tag of repo downloads from, with
    the tag and name percent-encoded, so that a ``#`` or ``?`` in either stays
    in the path."""
    return f"https://github.com/{repo}/releases/download/{quote(tag, safe='')}/{quote(name, safe='')}"


def _holds_url(text: str, url: str) -> bool:
    """Whether text holds url other than as the start of a longer URL, such as
    one ending in ``.sig``, ``/more``, ``?query`` or ``#part``. A full stop
    after it, ending a sentence, is fine."""
    return re.search(re.escape(url) + r"(?![/?#]|\.?[\w%~-])", text) is not None


def _hex(digest: str) -> str:
    """digest, as the releases API gives it, without its ``sha256:`` prefix."""
    return digest.removeprefix("sha256:")


def _by_pattern(upstream: Upstream, names: list[str], where: str) -> dict[str, str]:
    """The one name of names that each of upstream's patterns matches, by
    pattern. Raises RuntimeError, naming where, if a pattern matches none or
    several, as a table with ``rewrite`` pairs old and new assets by pattern."""
    found: dict[str, str] = {}
    for pattern in upstream.assets:
        matched = [name for name in names if fnmatch.fnmatchcase(name, pattern)]
        if len(matched) != 1:
            raise RuntimeError(
                f"{where} has {len(matched)} assets matching {pattern}, but [tool.repoutils.{SECTION}."
                f"{config.toml_key(upstream.name)}] has rewrite, so each pattern must match exactly one"
            )
        found[pattern] = matched[0]
    return found


def rewritten(upstream: Upstream, pins: release_pins.Pins) -> dict[Path, str]:
    """The text of each file in upstream's ``rewrite``, by path, once checked
    to hold the download URL and the hexadecimal digest of each asset of the
    release that pins has in use. Raises RuntimeError, naming the file and the
    string, if one doesn't."""
    texts = {path: text_files.read(path) for path in upstream.rewrite}
    if pins.current is None:
        return texts
    for name, digest in pins.releases[pins.current].items():
        url = download_url(upstream.repo, pins.current, name)
        for path, text in texts.items():
            for wanted, held in ((url, _holds_url(text, url)), (_hex(digest), _hex(digest) in text)):
                if not held:
                    raise RuntimeError(
                        f"{path} doesn't contain {wanted}, which {upstream.file} has in use for {name} "
                        f"of release {pins.current}, so {SECTION} bump can't rewrite it"
                    )
    return texts


def _replacements(upstream: Upstream, pins: release_pins.Pins, tag: str, digests: dict[str, str]) -> dict[str, str]:
    """The strings that bumping pins to release tag, with digests, replaces in
    upstream's ``rewrite`` files, as old to new: each asset's download URL and
    hexadecimal digest, with old and new assets paired by pattern. Raises
    RuntimeError if one old string would need two new ones, such as when two
    old assets have the same digest but their new ones don't."""
    if pins.current is None:
        raise RuntimeError(
            f"{upstream.file} has no release in use, so {SECTION} bump can't tell what to replace in "
            f"{', '.join(str(path) for path in upstream.rewrite)}; pin the release they hold by hand first"
        )
    old_assets = pins.releases[pins.current]
    old = _by_pattern(upstream, list(old_assets), f"Release {pins.current} in {upstream.file}")
    new = _by_pattern(upstream, list(digests), f"Release {tag} of {upstream.repo}")
    replacements: dict[str, str] = {}
    for pattern in upstream.assets:
        old_url = download_url(upstream.repo, pins.current, old[pattern])
        for before, after in (
            (old_url, download_url(upstream.repo, tag, new[pattern])),
            (_hex(old_assets[old[pattern]]), _hex(digests[new[pattern]])),
        ):
            if replacements.setdefault(before, after) != after:
                raise RuntimeError(
                    f"Moving {upstream.file} from release {pins.current} to {tag} would replace {before} with both "
                    f"{replacements[before]} and {after}, so {SECTION} bump can't tell which to write"
                )
    return replacements


def _replace(text: str, replacements: dict[str, str]) -> str:
    """text, with every old string in replacements replaced by its new one in
    one pass, so a new string that equals another old one isn't replaced again."""
    pattern = "|".join(re.escape(old) for old in sorted(replacements, key=len, reverse=True))
    return re.sub(pattern, lambda match: replacements[match.group()], text)


def _describe(upstream: Upstream, release: Release) -> str:
    return f"{upstream.repo} {release.tag}, released on {release.published.date()}: {release.url}"


def check(upstream: Upstream, token: str, now: datetime) -> bool:
    """Report whether upstream has a newer release past its cooldown, and
    return whether it's up to date. Raises RuntimeError if a file in its
    ``rewrite`` doesn't hold the release in use, as with bump."""
    found = status(upstream, token, now)
    rewritten(upstream, found.pins)
    in_use = (
        f"{upstream.file} has {found.pins.current} in use"
        if found.pins.current
        else f"{upstream.file} pins no release yet"
    )
    if found.newer and found.newest is not None:
        print(
            f"{upstream.name}: {in_use}, but there's a newer release: {_describe(upstream, found.newest)}",
            file=sys.stderr,
        )
        return False
    if found.newest is None:
        print(
            f"{upstream.name}: {in_use}, and {upstream.repo} has no release "
            f"past its {upstream.cooldown_days}-day cooldown"
        )
    else:
        print(f"{upstream.name}: {in_use}, which is up to date")
    return True


def _shared_strings(upstream: Upstream, others: list[Upstream], replacements: dict[str, str]) -> None:
    """Raise RuntimeError if another of others rewrites one of upstream's
    ``rewrite`` files and has an asset in use whose download URL or digest
    holds a string that bumping upstream replaces, such as the same digest, or
    a URL that upstream's URL starts, as bump would then change it too."""
    mine = {path.resolve(): path for path in upstream.rewrite}
    for other in others:
        shared = [mine[path] for path in (p.resolve() for p in other.rewrite) if path in mine]
        if other.name == upstream.name or not shared:
            continue
        pins = release_pins.read(other.file, other.repo)
        for name, digest in pins.releases[pins.current].items() if pins.current else ():
            for theirs in (download_url(other.repo, str(pins.current), name), _hex(digest)):
                if clash := next((old for old in replacements if old in theirs), None):
                    raise RuntimeError(
                        f"[tool.repoutils.{SECTION}.{config.toml_key(other.name)}] also rewrites {shared[0]}, and "
                        f"has {theirs} in use, which holds {clash}, so {SECTION} bump of {upstream.name} would "
                        "change it too"
                    )


def _write_all(writes: dict[Path, str]) -> None:
    """Write each file's text, and if a write fails, or is interrupted, try
    to put back every file as it was, so that the pins file and the files in
    ``rewrite`` don't disagree. A file that can't be put back doesn't stop
    the others from being put back."""
    before = {path: path.read_bytes() if path.exists() else None for path in writes}
    try:
        for path, text in writes.items():
            text_files.write(path, text)
    except BaseException:
        for path, data in before.items():
            with contextlib.suppress(OSError):
                if data is None:
                    # A dangling symlink stays, and only the file the write created through it goes.
                    path.resolve().unlink(missing_ok=True)
                else:
                    path.write_bytes(data)
        raise


def bump(
    upstream: Upstream,
    token: str,
    now: datetime,
    *,
    root: Path,
    repo: str,
    pr: bool,
    others: list[Upstream] | None = None,
) -> None:
    """Pin upstream's newest release past its cooldown and make it current,
    if it's newer than the one in use, and with pr, commit that to a new
    branch, push it and open a pull request. others are the other tables,
    which mustn't share a digest that bump replaces in a file they rewrite."""
    found = status(upstream, token, now)
    if not found.newer or found.newest is None:
        print(f"{upstream.name}: {upstream.file} is up to date, so there's nothing to bump")
        return
    release, previous = found.newest, found.pins.current
    digests = assets(upstream, release)
    # Checked before changing anything, so a file that can't be rewritten leaves the pins file as it is too.
    texts = rewritten(upstream, found.pins)
    replacements = _replacements(upstream, found.pins, release.tag, digests) if texts else {}
    _shared_strings(upstream, others or [], replacements)
    branch, base = f"{BRANCH_PREFIX}{upstream.name}/{release.tag}", ""
    if pr:
        if existing := pull_request.open_pr(repo, branch, token, pull_request.current_branch(root)):
            print(f"{upstream.name}: pull request {existing} already bumps it to {release.tag}")
            return
        base = pull_request.prepare(root, branch)
    release_pins.add(found.pins, release.tag, digests)
    upstream.file.parent.mkdir(parents=True, exist_ok=True)
    _write_all(
        {
            upstream.file: release_pins.render(found.pins),
            **{path: _replace(text, replacements) for path, text in texts.items()},
        }
    )
    change = f"from {previous} to {release.tag}" if previous else f"to {release.tag}"
    print(f"{upstream.name}: bumped {upstream.file} {change}")
    for rewritten_file in texts:
        print(f"{upstream.name}: rewrote {rewritten_file}")
    if not pr:
        return
    source = f"Bumps {upstream.name} {change}: {_describe(upstream, release)}"
    path, *rewrites = (file.resolve().relative_to(root.resolve()).as_posix() for file in [upstream.file, *texts])
    rewrote = f", and rewrites their URLs and digests in {', '.join(f'`{r}`' for r in rewrites)}" if rewrites else ""
    url = pull_request.submit(
        root,
        repo,
        token,
        branch=branch,
        base=base,
        paths=[path, *rewrites],
        title=f"Bump {upstream.name} to {release.tag}",
        message=source,
        body=f"{source}\n\nPins {len(digests)} asset(s) in `{path}`{rewrote}.\n\n"
        "Opened by `repoutils github-releases bump --pr`.",
    )
    print(f"{upstream.name}: opened {url}")


def main(
    mode: str,
    names: list[str],
    *,
    root: Path = Path(),
    repo: str | None = None,
    pr: bool = False,
    exit_zero: bool = False,
    now: datetime | None = None,
) -> int:
    configured = upstreams(root)
    if not configured:
        print(f"pyproject.toml has no [tool.repoutils.{SECTION}.<name>] tables", file=sys.stderr)
        return 1
    unknown = sorted(set(names) - {upstream.name for upstream in configured})
    if unknown:
        print(f"pyproject.toml has no [tool.repoutils.{SECTION}] table for: {', '.join(unknown)}", file=sys.stderr)
        return 1
    chosen = [upstream for upstream in configured if not names or upstream.name in names]
    now = now or datetime.now(UTC)
    token = github.token()
    if mode == "check":
        up_to_date = [check(upstream, token, now) for upstream in chosen]
        return 0 if all(up_to_date) or exit_zero else 1
    if pr:
        repo = github.repo(repo)
    for upstream in chosen:
        bump(upstream, token, now, root=root, repo=repo or "", pr=pr, others=configured)
    return 0


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog=f"repoutils {SECTION}",
        description=summary(__doc__),
        epilog="Uses $GITHUB_TOKEN, defaulting to `gh auth token`, which needs to read the releases. "
        "bump --pr pushes with Git's own credentials, and its token also needs the Pull requests write permission.",
    )
    subparsers = parser.add_subparsers(dest="mode", required=True, metavar="{check,bump}")
    check_parser = subparsers.add_parser(
        "check",
        help="fail if a project has a newer release past its cooldown than its pins file has in use",
        description="Fail if a project has a newer release past its cooldown than the one its pins file has in use.",
    )
    bump_parser = subparsers.add_parser(
        "bump",
        help="pin a project's newest release past its cooldown, if it's newer than the one in use",
        description="Pin a project's newest release past its cooldown in its pins file, and make it the release "
        "in use, if it's newer than the one in use. It keeps the earlier releases in the file. It fails if an "
        "asset pattern matches no asset of the release, or GitHub gives no sha256 digest for a matching asset, "
        "as it never downloads an asset to find its digest. It also rewrites the assets' download URLs and digests "
        "in the files that the table's rewrite setting lists, and fails, changing nothing, if one doesn't hold "
        "those of the release in use.",
    )
    for sub in (check_parser, bump_parser):
        sub.add_argument(
            "names",
            nargs="*",
            metavar="NAME",
            help=f"the [tool.repoutils.{SECTION}.<name>] tables to use (default: all of them)",
        )
    bump_parser.add_argument(
        "--pr",
        action="store_true",
        help=f"for each project, commit the bump to a new branch, {BRANCH_PREFIX}<name>/<tag>, "
        f"push it to {pull_request.REMOTE} and open a pull request into the current branch; "
        "if one from that branch into it is already open, change nothing",
    )
    bump_parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY"),
        help="with --pr, the owner/name of this project's repository, to open the pull request in "
        "(default: $GITHUB_REPOSITORY, else gh's current repo)",
    )
    check_parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="exit 0 even if there's a newer release (still exit 1 on an error, unlike `|| true`)",
    )
    args = parser.parse_args(argv)

    def go() -> int:
        if args.mode == "bump":
            return main("bump", args.names, repo=args.repo, pr=args.pr)
        return main("check", args.names, exit_zero=args.exit_zero)

    return github.guarded("", go)
