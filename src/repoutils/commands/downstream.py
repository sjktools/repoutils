"""List the downstream repositories a release is pushed to, or bump a
downstream's pins of this project's package to a release, and open a pull
request with the bump.

`list` checks the repositories that the DOWNSTREAM_REPOS Actions variable
names, and prints them as JSON for a job matrix. `plan` does too, and works
out the version a Bump downstream run bumps to from the event that started
it. `bump` runs in the
upstream's checkout, which gives the package's name, and changes the
downstream checkout that `--directory` names. It also moves the downstream's
references to the upstream's GitHub Actions to the release's tag, and
regenerates its `actions.lock`. A release's pull request closes the
downstream's open issues labelled `upgrade:<name>`, where name is the
upstream repository's. Before it changes anything, it
checks that PyPI's provenance for the release names the upstream's repository
as its trusted publisher.

Given a dev version, such as `0.4.1.dev123`, a test build on TestPyPI, `bump`
checks TestPyPI's provenance instead, makes the downstream take the package
from TestPyPI, and moves the actions to the commit the build came from.
`upgrade-issues` makes sure each downstream has an open `upgrade:<name>` issue,
creating the label and the issue where needed, and lists them.
`finish` waits for the checks on a bump's pull request, and re-runs failed
GitHub Actions jobs. It closes a test pull request without merging it if they
all pass, and leaves a release's open for review.
Stdlib-only, like every repoutils module."""

import argparse
import json
import os
import re
from pathlib import Path

from repoutils import (
    config,
    downstream_bump,
    downstream_finish,
    downstream_issues,
    downstream_plan,
    downstream_prs,
    github,
    pull_request,
    workflow_summaries,
)
from repoutils.autofix_runs import print_output
from repoutils.docstrings import summary

# An owner is letters, digits and single hyphens, and a repository's name is
# letters, digits, `.`, `_` and `-`.
_REPOSITORY_RE = re.compile(r"[A-Za-z0-9](?:-?[A-Za-z0-9])*/[A-Za-z0-9._-]+")
TRAILER = downstream_prs.TRAILER


def repositories(text: str) -> list[str]:
    """The whitespace-separated owner/name repositories in text, raising
    ValueError if there are none, or one is malformed or repeated."""
    found = text.split()
    if not found:
        raise ValueError("DOWNSTREAM_REPOS names no repositories: set it to owner/name repositories, space-separated")
    seen: set[str] = set()
    for repository in found:
        if not _REPOSITORY_RE.fullmatch(repository) or repository.split("/")[1] in (".", ".."):
            raise ValueError(f"DOWNSTREAM_REPOS has {repository!r}, which isn't of the form owner/name")
        # GitHub's names are case-insensitive.
        if repository.lower() in seen:
            raise ValueError(f"DOWNSTREAM_REPOS names {repository} more than once")
        seen.add(repository.lower())
    return found


def list_repositories(text: str) -> int:
    print(json.dumps(repositories(text)))
    return 0


def package_name(root: Path) -> str:
    """The [project] name in root/pyproject.toml."""
    path = root / config.PYPROJECT
    project = config.read_pyproject(path).get("project", {})
    name = project.get("name") if isinstance(project, dict) else None
    if not isinstance(name, str) or not name:
        raise config.ConfigError(f"{path}: [project] name is missing, so pass --package")
    return name


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils downstream", description=summary(__doc__))
    subparsers = parser.add_subparsers(dest="mode", required=True, metavar="{list,plan,bump,finish,upgrade-issues}")
    list_parser = subparsers.add_parser(
        "list",
        help="check the downstream repositories, and print them as JSON for a job matrix",
        description="Check that each entry of the space-separated list is an owner/name repository, named once, "
        "and print them as a JSON list, for a job matrix. Fails if the list is empty.",
    )
    list_parser.add_argument(
        "--repositories",
        default=os.environ.get("DOWNSTREAM_REPOS", ""),
        help="the space-separated list (default: $DOWNSTREAM_REPOS)",
    )
    plan_parser = subparsers.add_parser(
        "plan",
        help="work out what a Bump downstream run bumps to, and print it as name=value lines for $GITHUB_OUTPUT",
        description="Check the downstream repositories, as `list` does, and work out from the event that started "
        "the run the version to bump to, the commit for a dev version, and whether it's a test run. For a "
        "workflow_run event of a Publish run on the tag v<version>, the version is <version>. For one of a Publish "
        "run that someone started by hand, it's the dev version of the next patch release of the run's commit, "
        "numbered by the run's ID, as `bump-version patch --dev <run ID>` gives, read from the commit's "
        "pyproject.toml with git show, and the commit is the run's. For a workflow_dispatch event, the version and "
        "commit are the run's version and commit inputs. Prints repositories (as a JSON list), version, commit "
        "(empty for a release) and test (true for a dev version, else false), one name=value line each. Fails if "
        "the commit isn't in the history of the current directory's checkout, which must be of the default branch.",
    )
    plan_parser.add_argument(
        "--repositories",
        default=os.environ.get("DOWNSTREAM_REPOS", ""),
        help="the space-separated list (default: $DOWNSTREAM_REPOS)",
    )
    plan_parser.add_argument(
        "--event-name",
        default=os.environ.get("GITHUB_EVENT_NAME", ""),
        help="the event that started the run (default: $GITHUB_EVENT_NAME)",
    )
    plan_parser.add_argument(
        "--event-path",
        default=os.environ.get("GITHUB_EVENT_PATH", ""),
        help="the event's JSON file (default: $GITHUB_EVENT_PATH)",
    )
    bump_parser = subparsers.add_parser(
        "bump",
        help="move a downstream's pins of the package to a release, and re-lock it",
        description="Run in the upstream's checkout. In the downstream checkout that --directory names, move "
        "the package's == pins in [build-system] requires and >= minimums in dependencies and dependency groups "
        "to the version, then re-lock uv.lock, upgrading only the package, with the uv the downstream's "
        "[tool.uv] required-version names. It retries the re-lock for a while, in case PyPI's index lags. "
        "It also moves each uses: of an action from the upstream's repository, in the workflows and local "
        "actions, to the tag v<version>, updates pinned references to those actions in Markdown files, and "
        "regenerates .github/workflows/actions.lock with gh actions-lock, if there is one. "
        "When bumping repoutils itself, it also updates the downstream's justfile to match the standard where safe. "
        "First it checks that PyPI's provenance names the upstream's repository as the "
        "trusted publisher of each of the release's files. It does nothing if every pin and uses: is already at "
        "the version, and fails if one is newer, or a uses: of the upstream's actions is at a ref that isn't a "
        "release tag. For a release, a pin at an upstream commit moves if the release's tag contains that commit, "
        "as the upstream's checkout, which needs its full history, tells: a uses: at a full commit hash moves to "
        "the tag, and a [tool.uv.sources] entry that takes the package from the upstream's repository at a rev, "
        "or from TestPyPI, as a dev version's bump left it, goes. Given a dev version, X.Y.Z.devN, a test build "
        "on TestPyPI, it checks TestPyPI's provenance instead, adds an explicit [[tool.uv.index]] for TestPyPI "
        "and a [tool.uv.sources] entry that takes the package from it, and moves the uses: to --commit. "
        "With --pr, a release's pull request closes the "
        "downstream's open issues labelled upgrade:<name>, where name is the upstream repository's.",
        epilog="--pr uses $GITHUB_TOKEN, defaulting to `gh auth token`, which needs the Pull requests write "
        "and Contents read permissions on the downstream, and Issues read on a private one, and pushes with "
        "Git's own credentials, which also need Workflows write if the bump changes a workflow. Regenerating or "
        "verifying actions.lock needs gh, with the github/gh-actions-lock extension, and a token that can read "
        "the actions' repositories.",
    )
    bump_parser.add_argument(
        "--version", required=True, help="the release to bump to, such as 0.4.0, or a dev version on TestPyPI"
    )
    bump_parser.add_argument(
        "--commit",
        help="for a dev version, which has no tag, the full hash of the commit its build came from, which the "
        "uses: of the upstream's actions move to (needed only if there are any)",
    )
    bump_parser.add_argument(
        "--directory", type=Path, required=True, help="the downstream's checkout, on its default branch"
    )
    bump_parser.add_argument(
        "--package", help="the package to bump (default: [project] name in the current directory's pyproject.toml)"
    )
    bump_parser.add_argument(
        "--upstream",
        default=os.environ.get("GITHUB_REPOSITORY"),
        help="owner/name of the repository PyPI's provenance must name (default: $GITHUB_REPOSITORY, "
        "else gh's current repo)",
    )
    bump_parser.add_argument(
        "--lock-file",
        type=Path,
        help="copy this file over uv.lock rather than re-lock it, so that bump runs no uv: for a job that holds "
        "a token that can push, given a uv.lock that a job without one re-locked by running bump",
    )
    bump_parser.add_argument(
        "--actions-lock-file",
        type=Path,
        help="if the bump moves a uses:, copy this file over .github/workflows/actions.lock rather than "
        "regenerate it, then check it with gh actions-lock --verify, and that it locks no action whose ref the bump "
        "doesn't change at another commit: for a job that holds a token that can push, "
        "given an actions.lock that a job without one regenerated by running bump",
    )
    bump_parser.add_argument(
        "--lock-commit",
        help="with --pr, the commit of the checkout's branch that --lock-file and --actions-lock-file were made "
        "at; if the branch has moved on from it, do nothing if the branch already has the bump, or if a pull "
        "request for this version is open, leaving it as it is even if it is behind its base, and otherwise open "
        "the pull request from that commit, behind its base, for a later bump to rebuild",
    )
    bump_parser.add_argument(
        "--pr",
        action="store_true",
        help="commit the bump to a new branch, downstream/<package>-<version>, push it to the downstream "
        f"checkout's {pull_request.REMOTE} and open a pull request into its current branch; "
        "for a dev version, the branch is downstream-test/<package>-<version>, and the pull request is a draft, "
        f"titled {downstream_bump.TEST_TITLE!r}, "
        "and only the pull requests of other dev versions count as earlier bumps; "
        "if an open pull request from an earlier bump is for a newer version, change nothing; "
        "close one for an older version that has only the commits bump made, and delete its branch, "
        "or comment on one that has other commits and link it from the new pull request; "
        "if one for this version is open, open none, but rebuild it if it is behind its base and has only the "
        "commits bump made, or comment on it if it is behind and has other commits; either way, handle the older "
        "ones, and link the ones it leaves open from that pull request",
    )
    bump_parser.add_argument("--repo", help="the downstream's owner/name, which --pr needs")
    bump_parser.add_argument("--just", default="just", help="the just to run (default: just, from the PATH)")
    finish_parser = subparsers.add_parser(
        "finish",
        help="wait for the checks on a bump's pull request, re-running failed jobs, and close a test one if they pass",
        description="Run in the upstream's checkout. Find the open pull request that `bump --pr` opened "
        "for the version, and wait for the checks that the downstream's rulesets require on its base branch "
        "to appear, and for at least one check, then for every check run and commit status on its head to "
        "finish. If only GitHub Actions jobs failed, re-run them up to --retries times, and wait again. If any "
        "still fails, exit 1. If they all pass, close a dev version's test pull request without merging it, and "
        "delete its branch, but leave a release's pull request open for review. For a release, it does nothing "
        "if there's no such pull request, and stops waiting if the pull request closes or merges. Fails if a dev "
        "version has no such pull request, if its pull request closes, or if the checks take over --timeout "
        "seconds.",
        epilog="It uses $GITHUB_TOKEN, defaulting to `gh auth token`, which needs Contents and Pull requests write "
        "on the downstream to close a test pull request, and Actions write to re-run failed jobs, without which "
        "it warns, and fails if a job failed. It reads the rules and checks with the same token, which any token "
        "can read on a public downstream; on a private one, it also needs Commit statuses read, and read access "
        "to its checks.",
    )
    finish_parser.add_argument("--repo", required=True, help="the downstream's owner/name")
    finish_parser.add_argument(
        "--version", required=True, help="the version that the bump was to, a release or a dev version"
    )
    finish_parser.add_argument(
        "--package", help="the package (default: [project] name in the current directory's pyproject.toml)"
    )
    finish_parser.add_argument(
        "--timeout",
        type=workflow_summaries.positive,
        default=3600,
        help="seconds to wait for the checks (default: %(default)s)",
    )
    finish_parser.add_argument(
        "--interval",
        type=workflow_summaries.positive,
        default=30,
        help="seconds between reads of the checks (default: %(default)s)",
    )
    finish_parser.add_argument(
        "--retries",
        type=int,
        choices=range(10),
        default=1,
        metavar="N",
        help="times to re-run the failed jobs if only GitHub Actions jobs failed, from 0 to 9 (default: %(default)s)",
    )
    issues_parser = subparsers.add_parser(
        "upgrade-issues",
        help="make sure each downstream repository has an open upgrade issue (unless --list), and list them",
        description="Run in the upstream's checkout. For each repository that the upstream's DOWNSTREAM_REPOS "
        "Actions variable names, create the label upgrade:<name>, where name is the upstream repository's, if "
        "the repository lacks it, and an issue with that label, titled 'Tracking issue for next upgrade of "
        "<name>', if none is open. Then print the URL of each open upgrade issue, and whether it was found or "
        "created. With --list, it creates nothing, and prints the URL of each open upgrade issue, or that the "
        "repository has none, adding that it lacks the label if it does. It goes on to the next repository if "
        "one fails, and then exits 1.",
        epilog="It uses $GITHUB_TOKEN, defaulting to `gh auth token`, which needs the Variables read permission "
        "on the upstream to read DOWNSTREAM_REPOS, unless --repositories is given, and the Issues write "
        "permission on each downstream (with --list, the Issues read permission).",
    )
    issues_parser.add_argument(
        "--list",
        action="store_true",
        help="create nothing, and only list each downstream repository's open upgrade issues",
    )
    issues_parser.add_argument(
        "--repositories",
        help="the space-separated list of downstream repositories "
        "(default: the upstream's DOWNSTREAM_REPOS Actions variable)",
    )
    issues_parser.add_argument(
        "--upstream",
        default=os.environ.get("GITHUB_REPOSITORY"),
        help="owner/name of the upstream repository (default: $GITHUB_REPOSITORY, else gh's current repo)",
    )
    args = parser.parse_args(argv)

    def go() -> int:
        if args.mode == "list":
            return list_repositories(args.repositories)
        if args.mode == "plan":
            listed = repositories(args.repositories)
            event = downstream_plan.read_event(args.event_path)
            for name, value in downstream_plan.plan(Path(), args.event_name, event, listed).items():
                print_output(name, value)
            return 0
        if args.mode == "upgrade-issues":
            upstream = github.repo(args.upstream)
            token = github.token()
            text = args.repositories
            if text is None:
                text = downstream_issues.variable(upstream, token)
            return downstream_issues.upgrade_issues(repositories(text), token, upstream, list_only=args.list)
        if args.mode == "finish":
            package = args.package or package_name(Path())
            marker = config.marker(downstream_prs.marker_name(package, args.version))
            token = github.token()
            found = downstream_finish.find(args.repo, token, package, args.version, marker)
            if found is None:
                print(
                    f"{args.repo} has no open pull request that bumps {package} to {args.version}, so there's "
                    "nothing to wait for"
                )
                return 0
            return downstream_finish.finish(
                args.repo, token, found, interval=args.interval, timeout=args.timeout, retries=args.retries
            )
        if args.pr and not args.repo:
            parser.error("bump --pr needs --repo")
        if args.lock_commit and not args.pr:
            parser.error("bump --lock-commit needs --pr")
        # Read pyproject.toml first, so a bad setting fails before anything asks GitHub.
        package = args.package or package_name(Path())
        marker = config.marker(downstream_prs.marker_name(package, args.version)) if args.pr else ""
        upstream = github.repo(args.upstream)
        token = github.token() if args.pr else ""
        return downstream_bump.bump(
            args.directory,
            package,
            args.version,
            upstream,
            pr=args.pr,
            repo=args.repo or "",
            token=token,
            lock_file=args.lock_file,
            actions_lock_file=args.actions_lock_file,
            marker=marker,
            commit=args.commit,
            just=args.just,
            lock_commit=args.lock_commit,
        )

    return github.guarded("", go)


run = main
