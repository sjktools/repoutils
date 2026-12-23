"""Check for, or bump the project to, a newer minor release of just.

Nothing else bumps just: Dependabot doesn't track it, and ``check-pins`` only
checks that the justfile's ``minimum-version`` and every pin of just agree.
The release to use is the newest release of casey/just that is neither a
draft nor a prerelease, and was published at least ``--cooldown-days`` ago
(default 7), so that Homebrew and other package managers have it before the
pull request arrives. A patch release of the minor version in use isn't
worth a bump, so ``check`` and ``bump`` only count a release whose minor (or
major) version is newer. ``bump`` moves ``minimum-version`` and every pin
that ``check-pins`` checks, and never lowers them. Stdlib-only, like every
repoutils module."""

import argparse
import os
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from repoutils import action_refs, github, pull_request, text_files
from repoutils.commands import check_pins
from repoutils.docstrings import summary

JUST_REPO = "casey/just"
DEFAULT_COOLDOWN_DAYS = 7
MAX_COOLDOWN_DAYS = 36500
# `bump --pr` pushes its commit to BRANCH_PREFIX + the new version.
BRANCH_PREFIX = "just-"
PER_PAGE = 100
# just tags its releases X.Y.Z, without a v, but a v does no harm.
_TAG_RE = re.compile(r"v?(?P<version>\d+\.\d+\.\d+)")


def version_key(version: str) -> tuple[int, int, int]:
    """A just version (X.Y.Z) as numbers, for comparing."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"just {version} isn't a version of the form X.Y.Z")
    major, minor, patch = (int(part) for part in version.split("."))
    return major, minor, patch


@dataclass(frozen=True)
class Release:
    version: str
    published: datetime
    url: str


def newest_release(token: str, now: datetime, cooldown_days: int) -> Release | None:
    """The newest release of just, by version, that is neither a draft nor
    a prerelease and was published at least cooldown_days before now."""
    cutoff = now - timedelta(days=cooldown_days)
    newest: Release | None = None
    for data in github.paginate(f"{github.API_URL}/repos/{JUST_REPO}/releases", token, per_page=PER_PAGE):
        match = _TAG_RE.fullmatch(str(data.get("tag_name", "")))
        if data.get("draft") or data.get("prerelease") or not data.get("published_at") or match is None:
            continue
        release = Release(match["version"], datetime.fromisoformat(str(data["published_at"])), str(data["html_url"]))
        # The listing is in order of creation, not of version, so this checks them all.
        if release.published <= cutoff and (
            newest is None or version_key(release.version) > version_key(newest.version)
        ):
            newest = release
    return newest


def minimum(root: Path) -> str:
    """The justfile's minimum-version, raising RuntimeError unless it's X.Y.Z."""
    found = check_pins.just_minimum(root)
    if found is None:
        raise RuntimeError(f"{root / 'justfile'} has no `set minimum-version := '...'`")
    try:
        version_key(found)
    except ValueError:
        raise RuntimeError(
            f"The justfile's minimum-version, {found}, isn't of the form X.Y.Z, so bump it by hand"
        ) from None
    return found


def newer_minor(current: str, release: Release | None) -> bool:
    """Whether release has a newer minor (or major) version than just current."""
    return release is not None and version_key(release.version)[:2] > version_key(current)[:2]


def _describe(release: Release) -> str:
    return f"just {release.version}, published {release.published.date().isoformat()}: {release.url}"


def check(token: str, now: datetime, cooldown_days: int, *, root: Path = Path(), exit_zero: bool = False) -> int:
    """Fail if just has a release with a newer minor version than the justfile's minimum-version."""
    current = minimum(root)
    release = newest_release(token, now, cooldown_days)
    if not newer_minor(current, release) or release is None:
        print(f"The justfile's minimum-version is just {current}, and just has no newer minor release to bump to")
        return 0
    print(f"The justfile's minimum-version is just {current}, but just has {_describe(release)}", file=sys.stderr)
    return 0 if exit_zero else 1


def move(root: Path, old: str, new: str) -> list[Path]:
    """Move the justfile's minimum-version, and every pin of just that
    check-pins checks, from just old to just new, and return the paths it
    changed. It changes nothing unless check-pins' uv and just pins pass
    first, and puts every file back if they then fail."""
    found, _ = check_pins.problems(root)
    if found:
        raise RuntimeError("check-pins fails, so fix these first:\n" + "\n".join(found))
    justfile = root / "justfile"
    paths = [justfile, *action_refs.workflow_files(root)]
    # The bytes, to put each file back as it was, and the text, with its own
    # line endings, so a file written back keeps them.
    originals = {path: path.read_bytes() for path in paths}
    texts = {path: data.decode("utf-8") for path, data in originals.items()}
    workflows = {path: text for path, text in texts.items() if path != justfile}
    just_pins = check_pins.PINS[check_pins.JUST] + check_pins.local_inputs(root, workflows, check_pins.JUST)
    changed: dict[Path, str] = {}
    for path, text in texts.items():
        if path == justfile:
            new_text = check_pins.JUST_MIN_RE.sub(lambda m: m[0].replace(m["version"], new), text, count=1)
        else:
            new_text = text
            for action, key in just_pins:
                new_text, _ = check_pins.set_pins(new_text, action, key, old, new)
        if new_text != text:
            changed[path] = new_text
    try:
        for path, text in changed.items():
            text_files.write(path, text)
        problems, _ = check_pins.problems(root)
        after = check_pins.just_minimum(root)
        if problems or after != new:
            raise RuntimeError(
                f"After the bump, the justfile's minimum-version is {after}, and check-pins reports:\n"
                + "\n".join(problems or ["nothing"])
            )
    except BaseException:
        # Each is put back even if another can't be, and the first error is the one raised.
        for path in changed:
            try:
                path.write_bytes(originals[path])
            except OSError as e:
                print(f"{github.annotation('warning')}Couldn't put back {path}: {e}", file=sys.stderr)
        raise
    return sorted(changed)


def bump(
    token: str,
    now: datetime,
    cooldown_days: int,
    *,
    root: Path = Path(),
    repo: str = "",
    version: str | None = None,
    pr: bool = False,
) -> int:
    """Bump the project's just to its newest minor release past the
    cooldown, or to version if given, and with pr, commit that to a new
    branch, push it and open a pull request."""
    current = minimum(root)
    source = ""
    if version is None:
        release = newest_release(token, now, cooldown_days)
        if not newer_minor(current, release) or release is None:
            print(f"The justfile's minimum-version is just {current}, and just has no newer minor release to bump to")
            return 0
        version, source = release.version, f": {_describe(release)}"
    elif version_key(version) == version_key(current):
        print(f"The justfile's minimum-version is already just {version}, so there's nothing to bump")
        return 0
    elif version_key(version) < version_key(current):
        print(
            f"just {version} is older than the justfile's minimum-version, {current}, and bump never lowers it",
            file=sys.stderr,
        )
        return 1
    branch, base = BRANCH_PREFIX + version, ""
    if pr:
        if existing := pull_request.open_pr(repo, branch, token, pull_request.current_branch(root)):
            print(f"Pull request {existing} already bumps just to {version}")
            return 0
        base = pull_request.prepare(root, branch)

    names = [path.relative_to(root).as_posix() for path in move(root, current, version)]
    print(f"Bumped just from {current} to {version} in {', '.join(names)}")
    if not pr:
        return 0

    message = f"Bumps just from {current} to {version}{source}"
    url = pull_request.submit(
        root,
        repo,
        token,
        branch=branch,
        base=base,
        paths=names,
        title=f"Bump just to {version}",
        message=message,
        body=f"{message}\n\nChanges {', '.join(f'`{name}`' for name in names)}.\n\n"
        "After merging this, upgrade your local just (such as with `brew upgrade just`), "
        "as the justfile refuses an older one.\n\n"
        "Opened by `repoutils just-version bump --pr`.",
    )
    print(f"Opened {url}")
    return 0


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="repoutils just-version",
        description=summary(__doc__),
        epilog="Uses $GITHUB_TOKEN, defaulting to `gh auth token`, to read just's releases. "
        "bump --pr pushes with Git's own credentials, and its token also needs the Pull requests write permission.",
    )
    subparsers = parser.add_subparsers(dest="mode", required=True, metavar="{check,bump}")
    check_parser = subparsers.add_parser(
        "check",
        help="fail if just has a newer minor release past its cooldown than the justfile's minimum-version",
        description="Fail if just has a release past its cooldown whose minor (or major) version is newer than "
        "the justfile's minimum-version.",
    )
    bump_parser = subparsers.add_parser(
        "bump",
        help="bump the project's just to its newest minor release past its cooldown",
        description="Bump the project's just to the newest release of just past its cooldown, if its minor (or "
        "major) version is newer than the justfile's minimum-version: the minimum-version and every pin of just "
        "that check-pins checks. It does nothing if there's no such release, and fails if a version of uv or "
        "just that check-pins checks is wrong before the bump.",
    )
    bump_parser.add_argument(
        "--version",
        help="bump to this just version rather than the newest release, without asking GitHub for the releases; "
        "any newer version counts, a patch release too",
    )
    bump_parser.add_argument(
        "--pr",
        action="store_true",
        help=f"commit the bump to a new branch, {BRANCH_PREFIX}<version>, push it to {pull_request.REMOTE} and open a "
        "pull request into the current branch; if one from that branch into it is already open, change nothing",
    )
    bump_parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY"),
        help="with --pr, the owner/name of this project's repository, to open the pull request in "
        "(default: $GITHUB_REPOSITORY, else gh's current repo)",
    )
    for sub in (check_parser, bump_parser):
        sub.add_argument(
            "--cooldown-days",
            type=int,
            default=DEFAULT_COOLDOWN_DAYS,
            help=f"skip releases published fewer than this many days ago (default: {DEFAULT_COOLDOWN_DAYS})",
        )
    check_parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="exit 0 even if there's a newer minor release (still exit 1 on an error, unlike `|| true`)",
    )
    args = parser.parse_args(argv)
    # timedelta can't reach back past the year 1.
    if not 0 <= args.cooldown_days <= MAX_COOLDOWN_DAYS:
        parser.error(f"--cooldown-days must be from 0 to {MAX_COOLDOWN_DAYS}")

    def go() -> int:
        # Read the justfile first, so a bad one fails before anything asks GitHub.
        minimum(Path())
        now = datetime.now(UTC)
        # bump --version without --pr has nothing to ask GitHub.
        token = "" if args.mode == "bump" and args.version is not None and not args.pr else github.token()
        if args.mode == "check":
            return check(token, now, args.cooldown_days, exit_zero=args.exit_zero)
        repo = github.repo(args.repo) if args.pr else ""
        return bump(token, now, args.cooldown_days, repo=repo, version=args.version, pr=args.pr)

    return github.guarded("", go)
