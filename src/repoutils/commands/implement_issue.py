"""Clone a GitHub issue's repository, implement the issue with Antigravity, Codex or Claude Code,
and open a draft pull request that closes it.

Requires ``gh`` (for cloning) on ``PATH``. With ``--isolate``, it runs the
selected CLI in a microsandbox microVM through ``uvx`` and ``microsandbox``,
with a copy of the repository's files mounted writable; with ``--on-host``, it
runs an authenticated agent CLI from ``PATH`` on this machine. One of the two is
required. Reads the issue and opens the pull request with ``$GITHUB_TOKEN``,
defaulting to ``gh auth token``, and pushes with Git's own credentials, all
on the host. With ``--isolate``, the agent gets that token only as a placeholder
that microsandbox swaps for it in requests to ``api.github.com``, unless given
``--no-github-token`` or ``--include-untrusted``, and Git can't push with it. With
``--on-host``, the agent runs with this process's environment and the host's
credentials, ``$GITHUB_TOKEN`` included.

Unless given ``--include-untrusted``, it refuses an issue opened by anyone other
than the repository's owner, members and collaborators, and leaves out comments
from anyone other than those people and the bots that ``[tool.repoutils.agy]
trusted-bots`` names (by default ``github-actions[bot]``). It refuses an issue that
an open pull request closes or mentions, unless given ``--force``. If a step fails
once the agent has started, it keeps the copy the agent worked on, and prints where.

With ``--review``, it then waits for the pull request's checks to finish, pass
or fail, and reviews it with ``review-pr`` and the same agent settings."""

import argparse
import re
import shlex
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from repoutils import (
    agent_changes,
    agent_harness,
    agent_output,
    agent_trust,
    checkout,
    github,
    implement_review,
    issue_agent,
    pull_request,
)
from repoutils.commands import agy_sandbox, plan_issue
from repoutils.docstrings import summary

PROG = "repoutils implement-issue"
PR_DESCRIPTION_START = "BEGIN-PR-DESCRIPTION"
PR_DESCRIPTION_END = "END-PR-DESCRIPTION"

# The issue's open pull requests: those that close it (by a closing keyword
# or a Development link), and the timeline events that link or mention it.
_LINKED_PULLS = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      closedByPullRequestsReferences(first: 100, includeClosedPrs: false) {
        nodes { url state }
      }
      timelineItems(
        first: 100, after: $cursor, itemTypes: [CROSS_REFERENCED_EVENT, CONNECTED_EVENT, DISCONNECTED_EVENT]
      ) {
        pageInfo { hasNextPage endCursor }
        nodes {
          __typename
          ... on CrossReferencedEvent { source { ... on PullRequest { url state } } }
          ... on ConnectedEvent { subject { ... on PullRequest { url state } } }
          ... on DisconnectedEvent { subject { ... on PullRequest { url state } } }
        }
      }
    }
  }
}
"""


def linked_pulls(repo: str, number: int, token: str) -> tuple[list[str], list[str]]:
    """The URLs of the open pull requests that close the issue, and of those
    that only mention it, each sorted."""
    owner, name = repo.split("/", 1)
    closing: set[str] = set()
    mentioning: set[str] = set()
    # A Development link the timeline shows, until a later event removes it.
    connected: dict[str, bool] = {}
    cursor: str | None = None
    while True:
        variables: dict[str, Any] = {"owner": owner, "name": name, "number": number, "cursor": cursor}
        issue = github.graphql(_LINKED_PULLS, variables, token)["repository"]["issue"]
        if cursor is None:
            nodes = issue["closedByPullRequestsReferences"]["nodes"]
            closing |= {node["url"] for node in nodes if node and node.get("state") == "OPEN"}
        timeline = issue["timelineItems"]
        for event in timeline["nodes"]:
            if not event:
                continue
            kind = event.get("__typename")
            pull = event.get("source" if kind == "CrossReferencedEvent" else "subject")
            # An empty object for an issue, which the fragments leave out.
            if not pull or pull.get("state") != "OPEN":
                continue
            if kind == "CrossReferencedEvent":
                mentioning.add(pull["url"])
            else:
                connected[pull["url"]] = kind == "ConnectedEvent"
        if not timeline["pageInfo"]["hasNextPage"]:
            break
        cursor = timeline["pageInfo"]["endCursor"]
    closing |= {url for url, linked in connected.items() if linked}
    return sorted(closing), sorted(mentioning - closing)


def build_prompt(
    issue_context: str,
    *,
    dev_env_installed: bool = False,
    harness: str = agent_harness.DEFAULT_HARNESS,
    isolate: bool = False,
    github_token: bool = False,
) -> str:
    """Build the headless agent prompt, with ``harness``'s sandbox note, if it has one,
    and the note on reading references, which says whether an isolated agent has ``github_token``."""
    github_note = agent_harness.github_note(
        isolate=isolate, github_token=github_token, report_in="the pull request description"
    )
    check_step = (
        "The project's locked environment is installed and on `PATH`; run the checks and tests "
        "as `AGENTS.md` says (for a repoutils project, `just check` and `just test`) rather "
        "than with `uv run --no-project --with`."
        if dev_env_installed
        else "Run the tests and checks if you can."
    )
    check_step += agent_harness.sandbox_note(harness, read_only=False, isolate=isolate)
    return (
        "You are tasked with implementing the GitHub issue below in the repository in the "
        "current working directory.\n"
        "\n"
        "Instructions:\n"
        "1. Follow the repository's root `AGENTS.md` (loaded automatically) and any `AGENTS.md` "
        "files in subdirectories you work in.\n"
        f"2. Study the issue description, all comments, and the relevant parts of the codebase.{github_note}\n"
        "3. Implement the issue by editing the files in the current working directory, adding or "
        f"updating tests and documentation as `AGENTS.md` asks. {check_step}\n"
        "4. Use Git to inspect history and your changes. Do not commit or push: "
        "the changes are committed for you once you finish.\n"
        f"5. End with a Markdown summary of the change, written to be the body of the pull request, "
        f"preceded by a line containing only `{PR_DESCRIPTION_START}` and followed by a line containing "
        f"only `{PR_DESCRIPTION_END}` (not wrapped in a code fence). Everything outside those marker lines "
        "is discarded, so put only the pull request description between them. "
        "Say what changed and why, and how it was tested. "
        "Refer to files by their repository-relative path in inline code formatting "
        "(for example, `src/example.py`), rather than as links or `file://` URLs. "
        "Do not add a `Closes` line; the command prepends one to the pull request body.\n"
        "\n"
        f"{issue_context}\n"
    )


def extract_pr_description(text: str) -> str:
    """Return the section between the last ``PR_DESCRIPTION_START`` line and the first
    ``PR_DESCRIPTION_END`` line after it, or ``text`` unchanged, with a warning, if no start marker appears."""
    return agent_output.extract_delimited_section(
        text, PR_DESCRIPTION_START, PR_DESCRIPTION_END, target_label="pull request body"
    )


def format_pr_body(summary_text: str, *, repo: str, number: int, work_dirs: Sequence[Path]) -> str:
    """Build the pull request body from the agent's summary, extracting the delimited description,
    rewriting working-copy links and dropping a duplicate close."""
    rewritten = agent_output.rewrite_file_links(extract_pr_description(summary_text), work_dirs).strip()
    closing_re = re.compile(
        rf"^(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+(?:{re.escape(repo)})?#{number}[.:]?\s*$",
        re.IGNORECASE,
    )
    lines = rewritten.splitlines()
    if lines and closing_re.match(lines[0]):
        lines = lines[1:]
        while lines and not lines[0].strip():
            lines = lines[1:]
        rewritten = "\n".join(lines)
    if not rewritten:
        return f"Closes #{number}.\n"
    return f"Closes #{number}.\n\n{rewritten}\n"


def _check_linked(repo: str, number: int, branch: str, token: str, *, force: bool) -> None:
    """Raise RuntimeError if the command's own branch has an open pull request,
    or, unless force, if an open pull request closes or mentions the issue."""
    if existing := pull_request.open_pr(repo, branch, token):
        raise RuntimeError(f"Pull request {existing} from {branch} is already open for {repo}#{number}.")
    closing, mentioning = linked_pulls(repo, number, token)
    found = [f"{url} closes it" for url in closing] + [f"{url} mentions it" for url in mentioning]
    if not found:
        return
    if not force:
        raise RuntimeError(
            f"{repo}#{number} has open pull requests: {'; '.join(found)} (pass --force to implement it anyway)."
        )
    print(f"Implementing {repo}#{number} even though {'; '.join(found)}.", file=sys.stderr)


def _run(args: argparse.Namespace) -> int:
    agent_harness.validate_harness(args)
    agent = agent_harness.agent_name(args.harness)
    repo, number = issue_agent.parse_issue_url(args.issue_url)
    if (args.replan or args.reuse_plan) and not args.plan:
        raise ValueError("--replan and --reuse-plan require --plan.")
    if args.author is not None and not args.plan:
        raise ValueError("--author requires --plan.")
    if args.isolate and args.agy_cmd is not None:
        raise ValueError("--isolate cannot be combined with --agy-cmd.")
    agy_cmd = shlex.split(args.agy_cmd if args.agy_cmd is not None else "agy")
    if not agy_cmd:
        raise ValueError("--agy-cmd must not be empty.")
    agy_sandbox.validate_setup_args(args)
    agy_sandbox.validate_memory_args(args)
    agent_harness.validate_github_token_args(args)
    agy_sandbox.validate_microsandbox_version(args.microsandbox_version, isolate=args.isolate)
    msb_cmd = agy_sandbox.microsandbox_command(args.microsandbox_version)
    for option, value in (("--max-files", args.max_files), ("--max-lines", args.max_lines)):
        if value < 1:
            raise ValueError(f"{option} must be at least 1.")
    implement_review.validate(args)
    branch = f"{args.branch_prefix}{number}"
    token = github.token()

    print(f"Checking issue {repo}#{number}...", file=sys.stderr)
    issue, comments = issue_agent.fetch_open_issue(repo, number, token)
    trusted_bots = agent_trust.repo_trusted_bots(repo, token)
    prompt_comments = agent_trust.prompt_comments(
        repo,
        number,
        issue,
        comments,
        include_untrusted=args.include_untrusted,
        verb="implement",
        trusted_bots=trusted_bots,
    )
    _check_linked(repo, number, branch, token, force=args.force)

    if args.isolate:
        agent_harness.prepare_isolated(args.harness, msb_cmd=msb_cmd)

    if args.plan:
        issue, issue_context = plan_issue.ensure_plan(
            repo,
            number,
            issue,
            comments,
            prompt_comments,
            args=args,
            agy_cmd=agy_cmd,
            msb_cmd=msb_cmd,
            token=token,
            trusted_bots=trusted_bots,
        )
    else:
        # Unlike plan-issue, it keeps a plan-issue plan in the prompt.
        issue_context = issue_agent.format_issue_context(issue, prompt_comments)

    # Cleaned up by hand, so that it can be kept if a step fails once agy has started on it.
    tmp_dir = tempfile.TemporaryDirectory(prefix="issue-implement-", delete=False)
    checkout_dir = Path(tmp_dir.name) / "repo"
    work = Path(tmp_dir.name) / "work"
    has_work = False
    try:
        print(f"Cloning {repo} into {checkout_dir}...", file=sys.stderr)
        issue_agent.run_cmd(
            ["gh", "repo", "clone", f"github.com/{repo}", str(checkout_dir)],
            env=checkout.git_env(),
        )
        base = pull_request.prepare(checkout_dir, branch)
        agent_changes.export_worktree(checkout_dir, work)
        issue_agent.check_git_config(work)

        setup = agy_sandbox.setup_steps(args, work)
        memory = agy_sandbox.memory(args.memory, work) if args.isolate else agy_sandbox.DEFAULT_MEMORY
        github_token = agent_harness.vm_github_token(args, token)
        prompt = build_prompt(
            issue_context,
            dev_env_installed=args.isolate and agy_sandbox.has_synced_env(setup),
            isolate=args.isolate,
            harness=args.harness,
            github_token=github_token is not None,
        )

        agent_harness.log_run(args)
        has_work = True
        change_summary = issue_agent.run_agent(
            work,
            prompt,
            model=args.model,
            effort=args.effort,
            agy_cmd=agy_cmd,
            harness=args.harness,
            sandbox=args.sandbox,
            # Headless agy can't edit files without it, which the microVM makes safe.
            dangerously_skip_permissions=args.isolate or args.dangerously_skip_permissions,
            isolate=args.isolate,
            name_prefix="implement-issue",
            read_only=False,
            setup=setup,
            memory=memory,
            msb_cmd=msb_cmd,
            github_token=github_token,
        )

        removed = [path for path in agent_changes.remove_git_entries(work) if path != ".git"]
        if removed:
            print(f"Ignoring the Git files {agent} made: {', '.join(removed)}", file=sys.stderr)
        git_dir = checkout_dir / ".git"
        changes = agent_changes.stage(git_dir, work)
        if not changes:
            has_work = False
            raise RuntimeError(f"{agent} changed nothing, so there's no pull request to open for {repo}#{number}.")
        agent_changes.check(
            changes,
            max_files=args.max_files,
            max_lines=args.max_lines,
        )
        title = str(issue["title"])
        work_dirs = (Path(agy_sandbox.GUEST_REPO_DIR),) if args.isolate else (work, work.resolve())
        body = format_pr_body(change_summary, repo=repo, number=number, work_dirs=work_dirs)
        if args.dry_run:
            # As bytes, so a file that isn't UTF-8 shows as it is.
            sys.stdout.flush()
            sys.stdout.buffer.write(agent_changes.diff(git_dir, work))
            sys.stdout.buffer.flush()
            print(f"\n{title}\n\n{body}", end="")
        else:
            message = f"{title}\n\nCloses #{number}, implemented by `{PROG}` with {agent}."
            print(f"Pushing {branch} to {repo}...", file=sys.stderr)
            agent_changes.commit_and_push(git_dir, work, branch=branch, message=message)
    except BaseException:
        if has_work:
            print(
                f"Kept the copy {agent} worked on in {work}, and the clone it came from in {checkout_dir}. "
                f"`{shlex.join(['git', f'--git-dir={checkout_dir / ".git"}', f'--work-tree={work}', 'status'])}` "
                f"shows the changes. Delete {tmp_dir.name} when you're done with it.",
                file=sys.stderr,
            )
        else:
            tmp_dir.cleanup()
        raise
    tmp_dir.cleanup()

    if args.dry_run:
        if args.review:
            print("Not reviewing, as --dry-run opened no pull request.", file=sys.stderr)
        return 0
    url = pull_request.create(repo, token, branch=branch, base=base, title=title, body=body, draft=not args.ready)
    print(f"Opened {url} for {repo}#{number}.")
    if not args.review:
        return 0
    _, pr_number = issue_agent.parse_pr_url(url)
    return implement_review.review(args, repo, token, number=pr_number, url=url)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=summary(__doc__),
        epilog="Reads the issue and opens the pull request with $GITHUB_TOKEN, defaulting to `gh auth token`.",
    )
    agent_harness.add_harness_argument(parser)
    parser.add_argument("issue_url", help="URL to the GitHub issue")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument(
        "--isolate",
        action="store_true",
        help="Run the selected CLI in microsandbox using its own login volume, with a copy of the "
        "repository's files mounted writable",
    )
    where.add_argument("--on-host", action="store_true", help="Run the selected CLI on this machine")
    parser.add_argument(
        "--model",
        default=None,
        help="Model to request (default: selected CLI default; for Claude Code, "
        "[tool.repoutils.claude] model, else opus)",
    )
    parser.add_argument(
        "--effort",
        choices=agent_harness.EFFORT_CHOICES,
        help="Reasoning effort (agy defaults to medium, Codex and Claude Code use their own defaults, Codex lacks max)",
    )
    parser.add_argument(
        "--agy-cmd",
        default=None,
        help="Command prefix used to invoke Antigravity (default: agy; not allowed with --isolate)",
    )
    agy_sandbox.add_setup_arguments(parser)
    agy_sandbox.add_memory_argument(parser)
    agent_harness.add_github_token_argument(parser)
    agy_sandbox.add_microsandbox_version_argument(parser)
    parser.add_argument(
        "--plan",
        action="store_true",
        help="Plan the issue first (as plan-issue does) unless a current plan comment already exists",
    )
    parser.add_argument(
        "--author",
        help="With --plan, the login the token comments as, e.g. github-actions[bot], to find its earlier plan "
        "to replace (default: looked up, which only works for a user token)",
    )
    plan_mode = parser.add_mutually_exclusive_group()
    plan_mode.add_argument(
        "--replan",
        action="store_true",
        help="With --plan, always generate a new plan even if a current one exists",
    )
    plan_mode.add_argument(
        "--reuse-plan",
        action="store_true",
        help="With --plan, reuse any existing trusted plan comment regardless of its age, and plan only if none exists",
    )
    parser.add_argument(
        "--sandbox",
        action="store_true",
        help="Pass agy's own --sandbox for host terminal sandboxing (default: off; use --isolate for a microVM)",
    )
    parser.add_argument(
        "--dangerously-skip-permissions",
        action="store_true",
        help="Pass --dangerously-skip-permissions to agy with --on-host (automatic for isolated agy)",
    )
    parser.add_argument(
        "--include-untrusted",
        action="store_true",
        help="Implement an issue opened by someone who isn't an owner, member or collaborator, "
        "and include comments from untrusted authors and bots (consider pairing with --isolate)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Implement the issue even if an open pull request closes or mentions it",
    )
    parser.add_argument(
        "--max-files", type=int, default=100, help="Most files the change can touch (default: %(default)s)"
    )
    parser.add_argument(
        "--max-lines",
        type=int,
        default=5000,
        help="Most lines the change can add and delete in all (default: %(default)s)",
    )
    parser.add_argument(
        "--branch-prefix",
        default="repoutils/issue-",
        help="Prefix of the branch, which ends with the issue's number (default: %(default)s)",
    )
    parser.add_argument("--ready", action="store_true", help="Open the pull request ready for review, not as a draft")
    implement_review.add_arguments(parser)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the diff, title and body to stdout instead of pushing and opening the pull request",
    )
    return agent_harness.parse_agent_args(parser, argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    return github.guarded(f"{github.annotation('error')}{PROG}: ", lambda: _run(args))


run = main
