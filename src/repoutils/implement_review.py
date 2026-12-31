"""`implement-issue --review`: wait for the checks on the pull request that
`implement-issue` opened to finish, whether they pass or fail, then review
it with `review-pr`, using the same agent settings. Kept apart from the
command for length. Stdlib-only, like every repoutils module."""

import argparse
import sys
import urllib.error
from time import monotonic, sleep

from repoutils import dependabot_merge, github, pr_checks
from repoutils.commands import review_pr
from repoutils.workflow_summaries import positive

# Seconds between reads of the checks.
POLL = 20
DEFAULT_TIMEOUT = 3600
DEFAULT_QUIET_PERIOD = 60


def review_argv(args: argparse.Namespace, pr_url: str) -> list[str]:
    """The `review-pr` arguments that review pr_url with the agent settings,
    and the `--include-untrusted`, that implement-issue's args give."""
    argv = ["--harness", args.harness, pr_url, "--isolate" if args.isolate else "--on-host"]
    for option, value in (
        ("--model", args.model),
        ("--effort", args.effort),
        ("--agy-cmd", args.agy_cmd),
        ("--memory", args.memory),
        ("--microsandbox-version", args.microsandbox_version),
    ):
        if value is not None:
            argv += [option, value]
    for command in args.setup or []:
        argv += ["--setup", command]
    for flag in ("no_setup", "no_github_token", "sandbox", "dangerously_skip_permissions", "include_untrusted"):
        if getattr(args, flag):
            argv.append(f"--{flag.replace('_', '-')}")
    return argv


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add --review and the options that set how long it waits for the checks."""
    parser.add_argument(
        "--review",
        action="store_true",
        help="Once the pull request's checks finish, pass or fail, review it with review-pr and the same agent "
        "settings (not with --dry-run)",
    )
    parser.add_argument(
        "--review-timeout",
        type=positive,
        metavar="SECONDS",
        help=f"With --review, seconds to wait for the checks before failing (default: {DEFAULT_TIMEOUT})",
    )
    parser.add_argument(
        "--review-quiet-period",
        type=positive,
        metavar="SECONDS",
        help="With --review, seconds in which no check may appear or finish before the checks count as done, "
        f"which is also how long it waits on a repository with no checks (default: {DEFAULT_QUIET_PERIOD})",
    )


def validate(args: argparse.Namespace) -> None:
    """Reject the review options without --review, and arguments that
    `review-pr` would refuse, before any network or clone work."""
    if not args.review:
        for option in ("review_timeout", "review_quiet_period"):
            if getattr(args, option) is not None:
                raise ValueError(f"--{option.replace('_', '-')} needs --review.")
        return
    # Any pull request URL will do, as only the arguments are checked.
    review_args = review_pr.parse_args(review_argv(args, "https://github.com/o/r/pull/1"))
    try:
        review_pr.validate_untrusted(review_args)
    except ValueError as e:
        raise ValueError(f"With --review, {e}") from None


def _pull(repo: str, token: str, number: int) -> tuple[str, str]:
    """The head commit and base branch of pull request number, raising RuntimeError if it's no longer open."""
    pull = github.request("GET", f"{github.API_URL}/repos/{repo}/pulls/{number}", token)
    if pull["state"] != "open":
        raise RuntimeError(f"{pull['html_url']} is no longer open, so there's nothing to review.")
    return str(pull["head"]["sha"]), str(pull["base"]["ref"])


def _new_pull(repo: str, token: str, number: int, deadline: float) -> tuple[str, str]:
    """GitHub may return 404 briefly after we open the pull request."""
    for delay in github.RETRY_DELAYS:
        try:
            return _pull(repo, token, number)
        except urllib.error.HTTPError as e:
            if e.code != 404 or monotonic() + delay >= deadline:
                raise
            github.close_error(e)
            print(f"Reading {repo}#{number} returned 404, retrying in {delay:g} seconds.", file=sys.stderr)
            sleep(delay)
    return _pull(repo, token, number)


def wait(
    repo: str,
    token: str,
    number: int,
    *,
    deadline: float,
    quiet: float,
    interval: float = POLL,
    initial: tuple[str, str] | None = None,
) -> pr_checks.Outcome:
    """The checks on pull request number once they've all finished, whether
    they passed, failed or were skipped, or what it was still waiting for at
    deadline (from monotonic()). It waits for the checks that the base
    branch's rulesets require, and allows a pull request that gets no checks.
    If the head or the base branch changes, it waits for the new head, or the
    new base branch's checks, instead, unless the deadline has passed."""
    sha, base = initial or _pull(repo, token, number)

    def head() -> str:
        now, now_base = _pull(repo, token, number)
        if now_base != base:
            raise pr_checks.HeadChanged(f"the base branch changed from {base} to {now_base}")
        return now

    while True:
        print(f"Waiting for the checks on {repo}#{number} at {sha}...", file=sys.stderr)
        try:
            return pr_checks.settle(
                repo,
                token,
                sha,
                head,
                required=pr_checks.required_checks(repo, token, base),
                expected=set(),
                interval=interval,
                quiet=quiet,
                deadline=deadline,
                stop_on_failure=False,
                allow_none=True,
            )
        except pr_checks.HeadChanged as e:
            print(f"{repo}#{number} moved: {e}", file=sys.stderr)
            sha, base = _pull(repo, token, number)
            # settle() raises before it checks the deadline, so a head that keeps moving would never time out.
            if monotonic() >= deadline:
                return pr_checks.Outcome(sha, [], [], ["the head to stop moving"])


def review(args: argparse.Namespace, repo: str, token: str, *, number: int, url: str) -> int:
    """Wait for the checks on the pull request at url, then run `review-pr`
    on it, and return its exit code, or 1 if the checks don't finish in time."""
    timeout = args.review_timeout or DEFAULT_TIMEOUT
    quiet = args.review_quiet_period or DEFAULT_QUIET_PERIOD
    deadline = monotonic() + timeout
    try:
        initial: tuple[str, str] | None = _new_pull(repo, token, number, deadline)
    except urllib.error.HTTPError:
        print(
            f"Couldn't read {url}, so didn't review it. The pull request is still open; run `{review_pr.PROG}` on it "
            "later.",
            file=sys.stderr,
        )
        raise
    while True:
        outcome = wait(repo, token, number, deadline=deadline, quiet=quiet, initial=initial)
        initial = None
        if outcome.timed_out:
            print(
                f"Gave up after {timeout:g} seconds waiting for {', '.join(outcome.waiting)} on {url} at "
                f"{outcome.sha}, so didn't review it. The pull request is still open; run `{review_pr.PROG}` on it "
                "later.",
                file=sys.stderr,
            )
            return 1
        if outcome.failed:
            print(f"Reviewing {url} although these checks failed:", file=sys.stderr)
            dependabot_merge.print_checks(outcome.failed)
        elif outcome.checks:
            print(f"All {len(outcome.checks)} checks passed on {url}.", file=sys.stderr)
        else:
            print(f"No checks ran on {url}.", file=sys.stderr)
        # So that it reviews only the commit whose checks it waited for.
        code = review_pr.main([*review_argv(args, url), "--expect-head", outcome.sha])
        if not code:
            return 0
        # If the head moved before review-pr read it, wait for the new head's checks, while time is left.
        if monotonic() < deadline and (now := _pull(repo, token, number)[0]) != outcome.sha:
            print(f"{url} moved from {outcome.sha} to {now} before the review, so waiting again.", file=sys.stderr)
            continue
        print(f"Reviewing {url} failed. The pull request is still open.", file=sys.stderr)
        return code
