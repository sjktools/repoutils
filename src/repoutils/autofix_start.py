"""Starting the PR Fixes workflow (``fix.yml``) on a pull request, and
following it until the PR Fixes Push workflow (``fix-push.yml``) has pushed
its fixes: the flow that ``repoutils autofix`` runs, and that
``dependabot-merge`` runs on a conflicting pull request. Kept apart from the
command so that both can use it. Stdlib-only, like every repoutils module."""

import json
import re
import sys
import urllib.error
from dataclasses import dataclass
from time import monotonic, sleep
from typing import Any

from repoutils import autofix_runs, github, workflow_summaries

FIX_WORKFLOW = autofix_runs.FIX_WORKFLOW
PUSH_WORKFLOW = autofix_runs.PUSH_WORKFLOW
push_run_name = autofix_runs.push_run_name
# How long to wait for GitHub to start the push run before starting it here.
PUSH_GRACE = 120.0
# GitHub starts no workflow_run workflow for a run this account started.
GITHUB_ACTIONS_BOT = "github-actions[bot]"
# fix-push.yml's job that comments on the PR.
REPORT_JOB = "report"


def fix_inputs(head_sha: str, pr: int) -> dict[str, str]:
    """The inputs to start fix.yml with on pr's branch at head_sha: the head
    commit makes the run fail if the branch moves on before it starts, and the
    number goes into its name, where fix-push.yml reads it."""
    return {"head-sha": head_sha, "pr-number": str(pr)}


def push_inputs(run_id: int) -> dict[str, str]:
    """The inputs to start fix-push.yml with, to push the fixes of fix run (or relock run) run_id."""
    return {"run-id": str(run_id)}


@dataclass
class Progress:
    """How far autofix() got, for the report a workflow posts when it fails,
    and where it left the branch."""

    fix_url: str | None = None
    push_url: str | None = None
    # Whether the push run's report job commented on the PR.
    reported: bool = False
    # Why GitHub refused to start a run, as its API said.
    refused: str | None = None
    # With --relocked: the relock job's page, the push run for its commit,
    # and, once that's done, a note on how it went for the end of the report.
    relock_url: str | None = None
    relock_push_url: str | None = None
    relock: str | None = None
    # The branch's new head, if the fixes or a relock moved it.
    new_head: str | None = None


def _run_page(repo: str, run_id: int) -> str:
    return f"https://github.com/{repo}/actions/runs/{run_id}"


def check_pr(repo: str, pr: int, token: str) -> tuple[str, str]:
    """The PR's branch and head commit. Raises ValueError if PR Fixes can't
    push to it: it's closed, from a fork, or from the default branch."""
    data = github.request("GET", f"{github.API_URL}/repos/{repo}/pulls/{pr}", token)
    autofix_runs.check_pr_data(data, pr)
    return str(data["head"]["ref"]), str(data["head"]["sha"])


def report_succeeded(repo: str, run_id: int, token: str) -> bool:
    """Whether the push run's report job succeeded, and so commented on the PR."""
    jobs = autofix_runs.run_jobs(repo, run_id, token)
    return any(job.get("name") == REPORT_JOB and job.get("conclusion") == "success" for job in jobs)


def _api_message(detail: str) -> str:
    """The message in an API error's body, or else the whole body."""
    try:
        message = json.loads(detail).get("message")
    except (ValueError, AttributeError):
        message = None
    return message if isinstance(message, str) and message else detail.strip()


def lockfile_refused(reason: str) -> bool:
    """Whether GitHub refused to start a workflow because actions.lock
    doesn't list every action it uses."""
    return "Invalid dependency lockfile" in reason or "not present in the lockfile" in reason


SETUP_JOB_STEP = "Set up job"
# GitHub's runner logs this when a composite action references an action not
# pinned in .github/workflows/actions.lock.
_LOCKFILE_MISSING_PIN = re.compile(r"##\[error\](lockfile missing pin[^\r\n]*)")


def _failed_at_setup(job: dict[str, Any]) -> bool:
    """Whether job failed at its Set up job step, before any step from the
    branch ran."""
    if job.get("conclusion") != "failure":
        return False
    return any(
        step.get("name") == SETUP_JOB_STEP and step.get("conclusion") == "failure" for step in (job.get("steps") or ())
    )


def setup_lockfile_error(repo: str, run_id: int, token: str) -> str | None:
    """The lockfile error from a job in run_id that failed at Set up job
    because actions.lock is missing a pin, or None if no job failed that way.
    A failure to read the run's jobs or logs only warns and returns None, so
    the caller still reports the failed run."""
    try:
        jobs = autofix_runs.run_jobs(repo, run_id, token)
    except (OSError, RuntimeError) as e:
        github.close_error(e)
        print(
            f"{github.annotation('warning')}Couldn't read jobs for run {run_id}: {e}",
            file=sys.stderr,
        )
        return None
    for job in jobs:
        if not _failed_at_setup(job):
            continue
        job_id = job["id"]
        try:
            # The API redirects to blob storage, which request_bytes() sends no token to.
            log = github.request_bytes("GET", f"{github.API_URL}/repos/{repo}/actions/jobs/{job_id}/logs", token)
        except (OSError, RuntimeError) as e:
            github.close_error(e)
            print(
                f"{github.annotation('warning')}Couldn't read log for job {job_id} of run {run_id}: {e}",
                file=sys.stderr,
            )
            continue
        match = _LOCKFILE_MISSING_PIN.search(log.decode(errors="replace"))
        if match is not None:
            return match.group(1).strip()
    return None


LOCKFILE_FIX = (
    "GitHub won't start a workflow until `.github/workflows/actions.lock` lists every action it uses. "
    "Run `gh actions-lock` (the github/gh-actions-lock extension) on the branch, "
    "wherever `gh` is logged in to GitHub, then commit and push `actions.lock`.\n"
)
# A plain `gh actions-lock` can't add a pin missing from an action's existing
# lock entry, but `repoutils actions-lock` relocks when it has to.
SETUP_LOCKFILE_FIX = (
    "Run `repoutils actions-lock` on the branch, wherever `gh` is logged in to GitHub "
    "with the github/gh-actions-lock extension, then commit and push `actions.lock`.\n"
)


class LockfileRefused(RuntimeError):
    """GitHub refused to start a workflow because actions.lock doesn't list every action it uses."""


def dispatch(repo: str, workflow: str, ref: str, token: str, inputs: dict[str, str], progress: Progress) -> int:
    """workflow_summaries.dispatch, recording why in progress and raising
    RuntimeError if GitHub refuses to start the run (LockfileRefused for
    an incomplete actions.lock)."""
    try:
        return workflow_summaries.dispatch(repo, workflow, ref, token, inputs)
    except urllib.error.HTTPError as e:
        with e:
            detail = e.read().decode(errors="replace")
        reason = f"HTTP {e.code}: {_api_message(detail)}"
        progress.refused = reason
        message = f"GitHub refused to start {workflow} on {ref}: {reason}"
        if lockfile_refused(reason):
            raise LockfileRefused(f"{message}\n{LOCKFILE_FIX}") from None
        raise RuntimeError(message) from None


def find_push_run(
    repo: str, push_workflow: str, fix_run_id: int, token: str, created: str | None = None
) -> dict[str, Any] | None:
    """The newest run of push_workflow for fix run fix_run_id, if there is one
    yet, looking only at runs created at or after created (a timestamp) if given."""
    return next(autofix_runs.push_runs(repo, push_workflow, fix_run_id, token, created), None)


def start_push(
    repo: str,
    push_workflow: str,
    fix_run: dict[str, Any],
    token: str,
    *,
    interval: float,
    deadline: float,
    progress: Progress,
) -> int:
    """The ID of the push run for fix_run: the one GitHub started, or else one this starts."""
    fix_run_id = int(fix_run["id"])
    if (fix_run.get("triggering_actor") or {}).get("login") != GITHUB_ACTIONS_BOT:
        give_up = min(monotonic() + PUSH_GRACE, deadline)
        while True:
            run = find_push_run(repo, push_workflow, fix_run_id, token, fix_run.get("created_at"))
            if run is not None:
                return int(run["id"])
            left = give_up - monotonic()
            if left <= 0:
                break
            sleep(min(interval, left))
        print(f"GitHub didn't start {push_workflow} for run {fix_run_id}, so starting it here", file=sys.stderr)
    # Rather than start a push nobody waits for, which could push after the command gave up.
    if monotonic() >= deadline:
        raise TimeoutError(f"Gave up before starting {push_workflow} for run {fix_run_id}")
    default_branch = workflow_summaries.default_branch(repo, token)
    if monotonic() >= deadline:
        raise TimeoutError(f"Gave up before starting {push_workflow} for run {fix_run_id}")
    return dispatch(repo, push_workflow, default_branch, token, push_inputs(fix_run_id), progress)


def wait_for_push(
    repo: str, push_run_id: int, token: str, *, interval: float, deadline: float, progress: Progress
) -> dict[str, Any]:
    """The push run, once it finishes. If waiting fails, records in progress
    whether its report job commented on the PR."""
    try:
        return workflow_summaries.wait(
            repo, push_run_id, token, interval=interval, timeout=max(deadline - monotonic(), 0.0), just_started=True
        )
    except OSError:
        # A failed poll or a timeout says nothing about the report job, which
        # may have commented already. If this fails too, the wait's error is
        # still the one to show.
        try:
            progress.reported = report_succeeded(repo, push_run_id, token)
        except OSError as e:
            github.close_error(e)
        raise


def push_relock(
    repo: str, relock_run: int, token: str, *, push_workflow: str, interval: float, deadline: float, progress: Progress
) -> None:
    """Have the push workflow push the commit that relock_run's relock job
    made, if it made one, and wait for it. Raises RuntimeError if it isn't
    pushed. If the relock job failed or changed nothing, it only says so in
    progress, as starting the fix workflow then fails as before, or succeeds
    if the branch was relocked since."""
    job = autofix_runs.relock_job(repo, relock_run, token)
    progress.relock_url = str(job.get("html_url"))
    if job.get("conclusion") != "success":
        print(f"Relocking actions.lock didn't succeed: {progress.relock_url}", file=sys.stderr)
        progress.relock = f"/autofix tried to relock `actions.lock` first, but [that failed]({progress.relock_url}).\n"
        return
    if autofix_runs.relock_artifact(repo, relock_run, token) is None:
        print(f"Relocking actions.lock changed nothing: {progress.relock_url}", file=sys.stderr)
        progress.relock = (
            f"/autofix tried to relock `actions.lock` first, but [that changed nothing]({progress.relock_url}).\n"
        )
        return
    default_branch = workflow_summaries.default_branch(repo, token)
    push_run_id = dispatch(repo, push_workflow, default_branch, token, push_inputs(relock_run), progress)
    progress.relock_push_url = _run_page(repo, push_run_id)
    print(f"Waiting for {push_workflow} to push the relocked actions.lock: {progress.relock_push_url}", file=sys.stderr)
    push_run = wait_for_push(repo, push_run_id, token, interval=interval, deadline=deadline, progress=progress)
    if push_run.get("conclusion") != "success":
        progress.reported = report_succeeded(repo, push_run_id, token)
        raise RuntimeError(
            f"{push_workflow} run {push_run_id} finished with conclusion {push_run.get('conclusion')}, "
            f"so the relocked actions.lock may not have been pushed: {push_run.get('html_url')}"
        )
    progress.relock = f"/autofix relocked `actions.lock` first, and [pushed it]({progress.relock_push_url}).\n"


def autofix(
    repo: str,
    pr: int,
    token: str,
    *,
    workflow: str = FIX_WORKFLOW,
    push_workflow: str = PUSH_WORKFLOW,
    interval: float,
    timeout: float,
    comment_id: int | None = None,
    progress: Progress | None = None,
    relock: autofix_runs.Output | None = None,
    relocked_run: int | None = None,
) -> int:
    """Run PR Fixes on pr and wait for its fixes to be pushed. Returns 0 if
    they were, or there was nothing to fix. Reacts to comment_id if given,
    and records in progress, if given, how far it got and the branch's new
    head.

    If GitHub refuses to start PR Fixes because actions.lock is incomplete,
    or PR Fixes fails at Set up job on a missing lockfile pin, and relock is
    given, gives relock=true and head_sha (the commit to relock) to relock
    and returns 0, for a later job to relock the branch. With relocked_run,
    the run whose relock job did that, it pushes the relock's commit first."""
    progress = progress or Progress()
    deadline = monotonic() + timeout
    branch, head_sha = check_pr(repo, pr, token)
    first_head = head_sha
    if relocked_run is not None:
        push_relock(
            repo,
            relocked_run,
            token,
            push_workflow=push_workflow,
            interval=interval,
            deadline=deadline,
            progress=progress,
        )
        if progress.relock_push_url is not None:
            branch, head_sha = check_pr(repo, pr, token)
    inputs = fix_inputs(head_sha, pr)
    try:
        fix_run_id = dispatch(repo, workflow, branch, token, inputs, progress)
    except LockfileRefused:
        if relock is None:
            raise
        # Not the error's advice to relock by hand, as a later job relocks it.
        print(
            f"GitHub refused to start {workflow} on {branch}: {progress.refused}\n"
            f"Relocking actions.lock on {branch} at {head_sha} first.",
            file=sys.stderr,
        )
        relock("relock", "true")
        relock("head_sha", head_sha)
        return 0
    progress.fix_url = _run_page(repo, fix_run_id)
    print(f"Started {workflow} on {branch}: {progress.fix_url}", file=sys.stderr)
    if comment_id is not None:
        github.react(repo, comment_id, token)
    fix_run = workflow_summaries.wait(
        repo, fix_run_id, token, interval=interval, timeout=deadline - monotonic(), just_started=True
    )
    fixed = fix_run.get("conclusion") == "success"
    if not fixed:
        reason = setup_lockfile_error(repo, fix_run_id, token) if fix_run.get("conclusion") == "failure" else None
        if reason is not None:
            print(f"{workflow} run {fix_run_id} failed at {SETUP_JOB_STEP}: {reason}", file=sys.stderr)
            if relock is not None:
                print(f"Relocking actions.lock on {branch} at {head_sha} first.", file=sys.stderr)
                relock("relock", "true")
                relock("head_sha", head_sha)
                return 0
            # Without --relock, or on --relocked's retry, nothing relocks it.
            print(SETUP_LOCKFILE_FIX, end="", file=sys.stderr)
        print(
            f"{workflow} run {fix_run_id} finished with conclusion {fix_run.get('conclusion')}, "
            f"so it has nothing to push: {fix_run.get('html_url')}",
            file=sys.stderr,
        )
    # Even a failed fix run, as the push run reports it on the PR.
    push_run_id = start_push(
        repo, push_workflow, fix_run, token, interval=interval, deadline=deadline, progress=progress
    )
    progress.push_url = _run_page(repo, push_run_id)
    print(f"Waiting for {push_workflow}: {progress.push_url}", file=sys.stderr)
    push_run = wait_for_push(repo, push_run_id, token, interval=interval, deadline=deadline, progress=progress)
    pushed = push_run.get("conclusion") == "success"
    if not fixed or not pushed:
        progress.reported = report_succeeded(repo, push_run_id, token)
    if not fixed:
        return 1
    if not pushed:
        print(
            f"{push_workflow} run {push_run_id} finished with conclusion {push_run.get('conclusion')}, "
            f"so the fixes may not have been pushed: {push_run.get('html_url')}",
            file=sys.stderr,
        )
        return 1
    new_head = github.pr_head(repo, pr, token)
    if new_head == head_sha:
        print(f"PR Fixes found nothing to fix on {branch} at {head_sha}", file=sys.stderr)
    else:
        print(f"PR Fixes pushed its fixes to {branch}, which is now at {new_head}", file=sys.stderr)
    if new_head != first_head:
        progress.new_head = new_head
    return 0
