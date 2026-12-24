"""Run the PR Fixes workflow on a pull request, wait for its fixes to be
pushed, and say whether they were.

It does what a ``/autofix`` comment does, from the command line. It starts the
PR Fixes workflow (``fix.yml``) on the PR's branch, with the PR's head commit
and number, and waits for it. Then it waits for the PR Fixes Push workflow
(``fix-push.yml``) that pushes the fixes, found by its run name, which names
the fix run.

GitHub starts that push run itself, through its ``workflow_run`` trigger,
unless the fix run was started with a GITHUB_TOKEN. Then, or if no push run
appears within two minutes, this starts it on the default branch. It hands
every fix run to a push run, even a failed one, as the push run's report job
tells the PR how the fix run went. The push run, not this command, pushes the
fixes, and needs a token this command never sees.

The ``autofix-start`` action runs it for a ``/autofix`` comment, with
``--comment-id`` to react to the comment and ``--report`` to say on the PR
what went wrong when the push run couldn't. If GitHub refuses to start a run,
the report gives GitHub's reason. When the reason is an ``actions.lock`` that
doesn't list every action ``fix.yml`` uses, the report also says how to fix
it, as PR Fixes, which would relock it, can't start until it does.

In ``autofix-comment.yml``, ``--relock`` hands that refusal, or a fix run that
fails at ``Set up job`` on a missing lockfile pin, to a later job, which
relocks the branch with no write token (the ``autofix-relock`` action). The job
after that runs this again with ``--relocked``: it has the push workflow push
the relock's commit, then starts PR Fixes on the new head. If GitHub refuses or
fails again, the report says so, and nothing relocks a second time.

The flow itself is in ``repoutils.autofix_start``, which ``dependabot-merge``
also runs. ``autofix resolve`` and ``autofix check-branch`` are the checks the
two workflows make of the fix run and its PR (see ``repoutils.autofix_runs``),
and ``autofix merge`` merges the base branch while resolving conflicts in
lock files and pyproject.toml (see ``repoutils.autofix_merge``).
``autofix bundle`` commits a job's changes and bundles them for a push job (see
``repoutils.autofix_bundle``), and ``autofix report`` writes the comment that
the push workflow's report job posts (see ``repoutils.autofix_report``).
Stdlib-only, like every repoutils module."""

import argparse
import os
import re
import sys
from pathlib import Path

from repoutils import (
    autofix_bundle,
    autofix_merge,
    autofix_report,
    autofix_runs,
    autofix_start,
    github,
    workflow_summaries,
)
from repoutils.autofix_start import FIX_WORKFLOW, LOCKFILE_FIX, PUSH_WORKFLOW, Progress, lockfile_refused
from repoutils.docstrings import summary

SUBCOMMANDS = ("resolve", "check-branch", "merge", "bundle", "report")


def _fenced(text: str) -> str:
    """text as a Markdown code block, whatever backticks it holds."""
    longest = max((len(run) for run in re.findall("`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{text}\n{fence}\n"


def _refusal(progress: Progress) -> str:
    """The end of the report's first sentence, and GitHub's reason for refusing a run, if it gave one."""
    if progress.refused is None:
        return ".\n"
    text = ", as GitHub refused:\n\n" + _fenced(progress.refused)
    if lockfile_refused(progress.refused):
        text += "\n" + LOCKFILE_FIX
    return text


def report(progress: Progress, run_url: str) -> str | None:
    """The Markdown to post on the PR for a run that failed, or None if the
    push run's report job already said how it went."""
    if progress.reported:
        return None
    if progress.relock_url is not None and progress.relock is None:
        # It failed while pushing the relock's commit.
        if progress.relock_push_url is None:
            return (
                f"/autofix [relocked `actions.lock`]({progress.relock_url}), "
                f"but [couldn't start pushing it]({run_url})" + _refusal(progress)
            )
        return (
            f"/autofix [relocked `actions.lock`]({progress.relock_url}), "
            f"but [PR Fixes Push]({progress.relock_push_url}) didn't report whether it pushed it.\n"
        )
    if progress.fix_url is None:
        text = f"/autofix [couldn't start PR Fixes]({run_url})" + _refusal(progress)
    elif progress.push_url is None:
        text = (
            f"/autofix started [PR Fixes]({progress.fix_url}), but [couldn't start pushing its fixes]({run_url})"
            + _refusal(progress)
        )
    else:
        text = (
            f"/autofix started [PR Fixes]({progress.fix_url}), "
            f"but [PR Fixes Push]({progress.push_url}) didn't report whether it pushed the fixes.\n"
        )
    return text if progress.relock is None else f"{text}\n{progress.relock}"


def _repo_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY"),
        help="owner/name (default: $GITHUB_REPOSITORY, else gh's current repo)",
    )


def _workflow_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--workflow", default=FIX_WORKFLOW, help=f"the fix workflow's file name (default: {FIX_WORKFLOW})"
    )
    parser.add_argument(
        "--push-workflow", default=PUSH_WORKFLOW, help=f"the push workflow's file name (default: {PUSH_WORKFLOW})"
    )


def _number(text: str) -> int:
    """A run or pull request number given as decimal digits only, as a run's name gives one."""
    if not text.isascii() or not text.isdigit():
        raise argparse.ArgumentTypeError(f"{text!r} isn't a number")
    return int(text)


def _optional_number(text: str) -> int | None:
    """A number, or None for an empty string, as a workflow passes an input it wasn't given."""
    return _number(text) if text else None


def _resolve_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repoutils autofix resolve",
        description="Check a finished PR Fixes run, or the relock job of a relock run, and find its pull request, "
        "for the PR Fixes Push workflow.",
        epilog="Prints kind (fix or relock), run_id, pr_number, branch, start_sha, conclusion, url, number, "
        "head_sha and base, "
        "then, if the run succeeded, fixes, already_pushed and artifact (the bundle's artifact, if any), "
        "as name=value lines for $GITHUB_OUTPUT. "
        "Each is printed once known, so a failed check keeps the lines before it. "
        "Fails if the run isn't a finished workflow_dispatch run of the fix workflow on a branch of this "
        "repository other than the default, if its pull request can't be found, "
        "or if the run succeeded but the branch has moved on and no other push run pushed its fixes. "
        "A relock run is an issue_comment run of the relock workflow on the default branch, "
        "named 'Comment on #<pull request>', whose relock job has finished. "
        "Its start_sha is the commit its artifact's name gives, fixes-<commit>, "
        "or without an artifact, the pull request's head. "
        "Run it on the default branch: it fails if $GITHUB_REF is another ref. "
        "Uses $GITHUB_TOKEN, defaulting to `gh auth token`, which needs Actions read and Pull requests read.",
    )
    parser.add_argument("--run-id", type=_number, required=True, help="the ID of the PR Fixes run or relock run")
    _repo_option(parser)
    _workflow_options(parser)
    parser.add_argument(
        "--relock-workflow",
        default=autofix_runs.RELOCK_WORKFLOW,
        help=f"the workflow file name of a relock run (default: {autofix_runs.RELOCK_WORKFLOW})",
    )
    return parser


def _check_branch_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repoutils autofix check-branch",
        description="Check a PR Fixes run is on a pull request's branch, and find that pull request.",
        epilog="Prints base_branch, the pull request's base, as a name=value line for $GITHUB_OUTPUT. "
        "Fails if $GITHUB_REF isn't a branch other than the default, "
        "if $GITHUB_SHA isn't --head-sha (when given), "
        "or if the branch has no open pull request from this repository: "
        "--pr-number, or without it, exactly one. "
        "Uses $GITHUB_TOKEN, defaulting to `gh auth token`, which needs Pull requests read.",
    )
    parser.add_argument("--head-sha", default="", help="the commit the branch must be at (optional)")
    parser.add_argument(
        "--pr-number",
        type=_optional_number,
        help="the pull request (optional): needed only when the branch has more than one open pull request",
    )
    _repo_option(parser)
    return parser


def _merge_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repoutils autofix merge",
        description="Merge a base ref into the current branch, resolving conflicts only in allowed paths.",
        epilog="By default, resolves conflicts only in pyproject.toml, uv.lock and .github/workflows/actions.lock. "
        "Pass --allow-conflict-path (repeatable) to override that list. "
        "Aborts the merge and fails if any other path conflicts.",
    )
    parser.add_argument("base_ref", metavar="base-ref", help="the base ref to merge, e.g. origin/main")
    parser.add_argument(
        "--allow-conflict-path",
        action="append",
        default=None,
        help="a path whose conflicts may be resolved (repeatable; overrides the default allowlist)",
    )
    return parser


def _bundle_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repoutils autofix bundle",
        description="Commit the checkout's changes, and bundle its commits since a start commit for a push job.",
        epilog="Stages each --path (or, with none, every tracked file that changed), "
        "commits it with --message if anything is staged, "
        "and then, if the head has moved on from --start, writes the commits from --start to the head to BUNDLE "
        "and prints head=<the head commit> as a name=value line for $GITHUB_OUTPUT. "
        "If the head is still --start, it writes no bundle and prints nothing. "
        "Commits with Git's configured identity, and runs no hooks. "
        "Fails if --start isn't a commit, or the head doesn't descend from it.",
    )
    parser.add_argument("bundle", type=Path, help="the bundle file to write")
    parser.add_argument("--start", required=True, help="the commit the bundle builds on")
    parser.add_argument(
        "--message", default="chore: apply automated fixes", help="the commit message (default: %(default)s)"
    )
    parser.add_argument(
        "--path",
        action="append",
        default=[],
        help="a path to stage (repeatable; default: every tracked file that changed)",
    )
    return parser


def _report_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repoutils autofix report",
        description="Print the comment that the PR Fixes Push workflow's report job posts on the pull request.",
        epilog="Takes the outputs of the push workflow's resolve job and the results of its jobs. "
        "Fails if --number is empty, as then the resolve job couldn't tell which pull request to report to.",
    )
    parser.add_argument("--kind", required=True, choices=autofix_report.KINDS, help="the resolve job's kind")
    parser.add_argument("--number", required=True, type=_optional_number, help="the pull request's number")
    parser.add_argument("--branch", default="", help="the fix run's branch, for the error when --number is empty")
    parser.add_argument("--start-sha", required=True, help="the commit the fix run started from")
    parser.add_argument("--fix-conclusion", required=True, help="the fix run's (or relock job's) conclusion")
    parser.add_argument("--fix-url", required=True, help="the fix run's (or relock job's) page")
    parser.add_argument("--resolve-result", required=True, help="the resolve job's result, such as success")
    parser.add_argument("--push-result", required=True, help="the push job's result, such as skipped")
    parser.add_argument("--run-url", required=True, help="the push run's page")
    return parser


def _autofix_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repoutils autofix",
        usage="%(prog)s [-h] [options] pr\n       %(prog)s {resolve,check-branch,merge,bundle,report} ...",
        description=summary(__doc__),
        epilog="Prints the branch's new head commit on standard output if fixes, or with --relocked a relock, "
        "were pushed. "
        "Fails if either run fails. "
        "In GitHub Actions, its errors and warnings are annotations. "
        "Uses $GITHUB_TOKEN, defaulting to `gh auth token`, which needs the Actions write permission, "
        "and Pull requests read, or write with --comment-id. "
        "The workflows must be repoutils' own, or work as they do: "
        "the push workflow's run-name must be 'PR Fixes Push for run <fix run ID>'. "
        "With --relock, it exits 0 if GitHub refuses to start the fix workflow for actions.lock, "
        "or the fix run fails at Set up job on a missing lockfile pin, "
        "and a later job's --relocked pushes the relock: "
        "the relock job must be named relock, and upload its commit as fixes.bundle in the artifact "
        "fixes-<the commit it relocked>. "
        "`repoutils autofix resolve`, `repoutils autofix check-branch`, `repoutils autofix merge`, "
        "`repoutils autofix bundle` and `repoutils autofix report` "
        "are the subcommands the two workflows run (see their --help).",
    )
    parser.add_argument("pr", type=int, help="the number of the pull request to fix")
    _repo_option(parser)
    _workflow_options(parser)
    parser.add_argument(
        "--timeout",
        type=workflow_summaries.positive,
        default=45,
        metavar="MINUTES",
        help="give up if the fixes haven't been pushed after this long (default: 45)",
    )
    parser.add_argument(
        "--interval",
        type=workflow_summaries.positive,
        default=10,
        metavar="SECONDS",
        help="how often to check on the runs (default: 10)",
    )
    parser.add_argument(
        "--comment-id",
        type=_number,
        help="the ID of the /autofix comment to react to with a rocket once the fix run starts",
    )
    parser.add_argument(
        "--report",
        type=Path,
        metavar="FILE",
        help="if this fails and the push workflow didn't comment on the pull request, "
        "write the Markdown to post there to FILE, linking to this run, "
        "with GitHub's reason if it refused to start a run (for a GitHub Actions job)",
    )
    relock = parser.add_mutually_exclusive_group()
    relock.add_argument(
        "--relock",
        type=Path,
        metavar="FILE",
        help="if GitHub refuses to start the fix workflow because actions.lock doesn't list every action it uses, "
        "or the fix run fails at Set up job on a missing lockfile pin, "
        "append relock=true and head_sha=<the pull request's head commit> to FILE, such as $GITHUB_OUTPUT, "
        "and exit 0, for a later job to relock the branch (for a GitHub Actions job)",
    )
    relock.add_argument(
        "--relocked",
        type=_number,
        metavar="RUN_ID",
        help="the run whose relock job relocked actions.lock after --relock: "
        "have the push workflow push its commit, if it made one, then start the fix workflow",
    )
    return parser


def _actions_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"${name} isn't set: run this in a GitHub Actions job.")
    return value


def _run_command(command: str, args: argparse.Namespace, progress: Progress) -> int:
    if command == "merge":
        allow = (
            autofix_merge.DEFAULT_ALLOW_CONFLICT_PATHS if args.allow_conflict_path is None else args.allow_conflict_path
        )
        autofix_merge.merge(args.base_ref, allow_conflict_paths=allow)
        return 0
    if command == "bundle":
        head = autofix_bundle.bundle(args.bundle, args.start, args.message, args.path)
        if head is None:
            print(f"The head is still {args.start}, so there's nothing to bundle.", file=sys.stderr)
        else:
            print(f"head={head}")
        return 0
    if command == "report":
        if args.number is None:
            raise ValueError(f"Couldn't tell which pull request to report to on branch {args.branch}.")
        print(
            autofix_report.push_report(
                kind=args.kind,
                start_sha=args.start_sha,
                fix_conclusion=args.fix_conclusion,
                fix_url=args.fix_url,
                resolve_result=args.resolve_result,
                push_result=args.push_result,
                run_url=args.run_url,
            ),
            end="",
        )
        return 0
    token = github.token()
    repo = github.repo(args.repo)
    if command == "resolve":
        autofix_runs.resolve(
            repo,
            args.run_id,
            token,
            ref=os.environ.get("GITHUB_REF"),
            this_run=os.environ.get("GITHUB_RUN_ID"),
            workflow=args.workflow,
            push_workflow=args.push_workflow,
            relock_workflow=args.relock_workflow,
        )
        return 0
    if command == "check-branch":
        autofix_runs.check_branch(
            repo,
            token,
            ref=_actions_env("GITHUB_REF"),
            sha=_actions_env("GITHUB_SHA"),
            head_sha=args.head_sha,
            pr_number=args.pr_number,
        )
        return 0
    code = autofix_start.autofix(
        repo,
        args.pr,
        token,
        workflow=args.workflow,
        push_workflow=args.push_workflow,
        interval=args.interval,
        timeout=args.timeout * 60,
        comment_id=args.comment_id,
        progress=progress,
        relock=None if args.relock is None else _file_output(args.relock),
        relocked_run=args.relocked,
    )
    # The new head on its own, for a script to read, if the fixes or a relock moved the branch.
    if progress.new_head is not None:
        print(progress.new_head)
    return code


def _file_output(path: Path) -> autofix_runs.Output:
    """An Output that appends name=value lines to path, as to $GITHUB_OUTPUT."""

    def write(name: str, value: str) -> None:
        if "\n" in value or "\r" in value:
            raise ValueError(f"{name}'s value has a line break in it")
        with path.open("a", encoding="utf-8") as file:
            file.write(f"{name}={value}\n")

    return write


def _write_report(path: Path, progress: Progress) -> None:
    run_url = (
        f"{_actions_env('GITHUB_SERVER_URL')}/{_actions_env('GITHUB_REPOSITORY')}"
        f"/actions/runs/{_actions_env('GITHUB_RUN_ID')}"
    )
    body = report(progress, run_url)
    if body is None:
        print("The push run reported on the pull request, so there's nothing more to report.", file=sys.stderr)
    else:
        path.write_text(body, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    command = argv[0] if argv and argv[0] in SUBCOMMANDS else ""
    if command == "resolve":
        args = _resolve_parser().parse_args(argv[1:])
    elif command == "check-branch":
        args = _check_branch_parser().parse_args(argv[1:])
    elif command == "merge":
        args = _merge_parser().parse_args(argv[1:])
    elif command == "bundle":
        args = _bundle_parser().parse_args(argv[1:])
    elif command == "report":
        args = _report_parser().parse_args(argv[1:])
    else:
        args = _autofix_parser().parse_args(argv)
    # The subcommands run in a workflow, where an ::error:: line is shown as an annotation.
    error = "::error::" if command else github.annotation("error")
    progress = Progress()
    code = github.guarded(error, lambda: _run_command(command, args, progress))
    if code and not command and args.report:
        github.guarded(error, lambda: _write_report(args.report, progress))
    return code


run = main
