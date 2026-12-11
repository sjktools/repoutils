"""Clone a GitHub issue's repository, implement the issue with the Antigravity
CLI (``agy``), and open a draft pull request that closes it.

Requires ``gh`` (for cloning) on ``PATH``. With ``--isolate``, it runs the
image's ``agy`` in a microsandbox microVM through ``uvx`` and ``microsandbox``,
with a copy of the repository's files mounted writable; with ``--on-host``, it
runs an authenticated ``agy`` from ``PATH`` on this machine. One of the two is
required. Reads the issue and opens the pull request with ``$GITHUB_TOKEN``,
defaulting to ``gh auth token``, and pushes with Git's own credentials, all
on the host, so with ``--isolate`` ``agy`` never gets a token. With
``--on-host``, ``agy`` runs with this process's environment and the host's
credentials, ``$GITHUB_TOKEN`` included.

Only text from the repository's owner, members and collaborators goes into the
prompt: it refuses an issue anyone else opened, and leaves out their comments,
unless given ``--include-untrusted``. It refuses an issue that an open pull
request closes or mentions, unless given ``--force``. If a step fails once
``agy`` has started, it keeps the copy ``agy`` worked on, and prints where."""

import argparse
import itertools
import os
import posixpath
import re
import shlex
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from repoutils import agent_changes, checkout, github, issue_agent, markdown, pull_request
from repoutils.commands import agy_sandbox, plan_issue
from repoutils.docstrings import summary

PROG = "repoutils implement-issue"
PR_DESCRIPTION_START = "BEGIN-PR-DESCRIPTION"
PR_DESCRIPTION_END = "END-PR-DESCRIPTION"

# The file:// URLs that rewrite_file_links rewrites: a link's, an autolink's and a bare one's.
# Code spans (which may wrap over a paragraph's lines), link reference definitions and images come first,
# so the URLs in them are left as they are.
_FILE_LINK_RE = re.compile(
    rf"{markdown.WRAPPED_CODE_RE.pattern}"
    r"|^ {0,3}\[[^\]]+\]:[^\n]*"
    r"|!\[[^\]]*\]\([^)]*\)"
    r"|\[(?P<label>[^\]]*)\]\((?P<url>(?i:file)://(?:[^()\s]|\([^()\s]*\))+)\)"
    r"|<(?P<autolink>(?i:file)://[^>\s]+)>"
    r"|(?<![\w<])(?P<bare>(?i:file)://[^\s<>()`]+)",
    re.DOTALL | re.MULTILINE,
)
# Punctuation that ends a sentence after a bare URL, rather than ending the URL.
_TRAILING_PUNCTUATION = ".,:;!?'\"*_~"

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


def build_prompt(issue_context: str, *, dev_env_installed: bool = False) -> str:
    """Build the headless Antigravity prompt."""
    check_step = (
        "The project's locked environment is installed and on `PATH`; run the checks and tests "
        "as `AGENTS.md` says (for a repoutils project, `just check` and `just test`) rather "
        "than with `uv run --no-project --with`."
        if dev_env_installed
        else "Run the tests and checks if you can."
    )
    return (
        "You are tasked with implementing the GitHub issue below in the repository in the "
        "current working directory.\n"
        "\n"
        "Instructions:\n"
        "1. Follow the repository's root `AGENTS.md` (loaded automatically) and any `AGENTS.md` "
        "files in subdirectories you work in.\n"
        "2. Study the issue description, all comments, and the relevant parts of the codebase.\n"
        "3. Implement the issue by editing the files in the current working directory, adding or "
        f"updating tests and documentation as `AGENTS.md` asks. {check_step}\n"
        "4. The directory is not a Git checkout. Do not create one, and do not commit or push: "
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


def _code_span(text: str) -> str:
    """``text`` as an inline code span, fenced by more backticks than any run of them in it."""
    longest = max((len(run) for run in re.findall("`+", text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _repo_path(url: str, work_dirs: Sequence[Path]) -> str | None:
    """The repository-relative path (with its fragment) that a ``file://`` URL inside ``work_dirs`` names."""
    parsed = urlparse(url)
    if parsed.netloc.lower() not in {"", "localhost"}:
        return None
    # Normalized, so a path that climbs out of the working copy with ".." isn't inside it.
    path = Path(posixpath.normpath(unquote(parsed.path)))
    for base in work_dirs:
        try:
            rel = path.relative_to(base)
        except ValueError:
            continue
        return f"{rel.as_posix()}#{parsed.fragment}" if parsed.fragment else rel.as_posix()
    return None


def _rewrite_link_match(match: re.Match[str], work_dirs: Sequence[Path]) -> str:
    if (url := match.group("url")) is not None:
        target = _repo_path(url, work_dirs)
        if target is None:
            return match.group(0)
        label = match.group("label")
        if target == ".":
            return label or "`.`"
        # A label that only names the file adds nothing to its path.
        if label.strip("` ") in {"", target, posixpath.basename(target.partition("#")[0])}:
            return _code_span(target)
        return f"{label} ({_code_span(target)})"
    if (url := match.group("autolink")) is not None:
        target = _repo_path(url, work_dirs)
        return match.group(0) if target is None else _code_span(target)
    if (url := match.group("bare")) is not None:
        trimmed = url.rstrip(_TRAILING_PUNCTUATION)
        target = _repo_path(trimmed, work_dirs)
        return match.group(0) if target is None else _code_span(target) + url[len(trimmed) :]
    return match.group(0)


def rewrite_file_links(text: str, work_dirs: Sequence[Path]) -> str:
    """Rewrite Markdown links, autolinks and bare URLs to ``file://`` paths inside ``work_dirs``
    as repository-relative inline code, outside code fences and code spans."""
    if not work_dirs:
        return text
    out: list[str] = []
    # A paragraph at a time, as a code span can't run past one.
    lines = markdown.fenced(text.splitlines(keepends=True))
    for kept, group in itertools.groupby(lines, key=lambda item: item[1] or not item[0].strip()):
        chunk = "".join(line for line, _ in group)
        out.append(chunk if kept else _FILE_LINK_RE.sub(lambda match: _rewrite_link_match(match, work_dirs), chunk))
    return "".join(out)


def extract_pr_description(text: str) -> str:
    """Return the section between the last ``PR_DESCRIPTION_START`` line and the first
    ``PR_DESCRIPTION_END`` line after it, or ``text`` unchanged, with a warning, if no start marker appears.

    Markers in a code fence don't count, unless no start marker lies outside one,
    as an unclosed fence in agy's commentary would otherwise hide the description's markers."""
    lines = text.splitlines()
    fenced_lines = list(markdown.fenced(lines))
    for marked in (fenced_lines, [(line, False) for line in lines]):
        starts = [
            index
            for index, (line, in_fence) in enumerate(marked)
            if not in_fence and line.strip() == PR_DESCRIPTION_START
        ]
        if starts:
            start = starts[-1]
            for index in range(start + 1, len(marked)):
                line, in_fence = marked[index]
                if not in_fence and line.strip() == PR_DESCRIPTION_END:
                    return "\n".join(lines[start + 1 : index])
            return "\n".join(lines[start + 1 :])
    print(
        f"agy's output has no {PR_DESCRIPTION_START} line, so all of it goes into the pull request body.",
        file=sys.stderr,
    )
    return text


def format_pr_body(summary_text: str, *, repo: str, number: int, work_dirs: Sequence[Path]) -> str:
    """Build the pull request body from agy's summary, extracting the delimited description,
    rewriting working-copy links and dropping a duplicate close."""
    rewritten = rewrite_file_links(extract_pr_description(summary_text), work_dirs).strip()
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
    agy_sandbox.validate_microsandbox_version(args.microsandbox_version, isolate=args.isolate)
    msb_cmd = agy_sandbox.microsandbox_command(args.microsandbox_version)
    for option, value in (("--max-files", args.max_files), ("--max-lines", args.max_lines)):
        if value < 1:
            raise ValueError(f"{option} must be at least 1.")
    branch = f"{args.branch_prefix}{number}"
    token = os.environ.get("GITHUB_TOKEN") or github.gh_output("auth", "token")

    print(f"Checking issue {repo}#{number}...", file=sys.stderr)
    issue, comments = issue_agent.fetch_open_issue(repo, number, token)
    prompt_comments = issue_agent.prompt_comments(
        repo, number, issue, comments, include_untrusted=args.include_untrusted, verb="implement"
    )
    _check_linked(repo, number, branch, token, force=args.force)

    if args.isolate:
        issue_agent.ensure_sandbox_volume(msb_cmd=msb_cmd)

    if args.plan:
        issue, issue_context = plan_issue.ensure_plan(
            repo, number, issue, comments, prompt_comments, args=args, agy_cmd=agy_cmd, msb_cmd=msb_cmd, token=token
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
            ["gh", "repo", "clone", f"github.com/{repo}", str(checkout_dir), "--", "--depth", "1"],
            env=checkout.git_env(),
        )
        base = pull_request.prepare(checkout_dir, branch)
        agent_changes.export_worktree(checkout_dir, work)

        setup = agy_sandbox.setup_steps(args, work)
        memory = agy_sandbox.memory(args.memory, work) if args.isolate else agy_sandbox.DEFAULT_MEMORY
        prompt = build_prompt(issue_context, dev_env_installed=args.isolate and agy_sandbox.has_synced_env(setup))

        model_label = args.model or "default"
        isolated_note = ", isolated in microsandbox" if args.isolate else ""
        print(f"Running Antigravity ({model_label}, effort={args.effort}{isolated_note})...", file=sys.stderr)
        has_work = True
        change_summary = issue_agent.run_antigravity(
            work,
            prompt,
            model=args.model,
            effort=args.effort,
            agy_cmd=agy_cmd,
            sandbox=args.sandbox,
            # Headless agy can't edit files without it, which the microVM makes safe.
            dangerously_skip_permissions=args.isolate or args.dangerously_skip_permissions,
            isolate=args.isolate,
            name_prefix="implement-issue",
            read_only=False,
            setup=setup,
            memory=memory,
            msb_cmd=msb_cmd,
        )

        if removed := agent_changes.remove_git_entries(work):
            print(f"Ignoring the Git files agy made: {', '.join(removed)}", file=sys.stderr)
        git_dir = checkout_dir / ".git"
        changes = agent_changes.stage(git_dir, work)
        if not changes:
            has_work = False
            raise RuntimeError(f"agy changed nothing, so there's no pull request to open for {repo}#{number}.")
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
            message = f"{title}\n\nCloses #{number}, implemented by `{PROG}` with agy."
            print(f"Pushing {branch} to {repo}...", file=sys.stderr)
            agent_changes.commit_and_push(git_dir, work, branch=branch, message=message)
    except BaseException:
        if has_work:
            print(
                f"Kept the copy agy worked on in {work}, and the clone it came from in {checkout_dir}. "
                f"`{shlex.join(['git', f'--git-dir={checkout_dir / ".git"}', f'--work-tree={work}', 'status'])}` "
                f"shows the changes. Delete {tmp_dir.name} when you're done with it.",
                file=sys.stderr,
            )
        else:
            tmp_dir.cleanup()
        raise
    tmp_dir.cleanup()

    if args.dry_run:
        return 0
    url = pull_request.create(repo, token, branch=branch, base=base, title=title, body=body, draft=not args.ready)
    print(f"Opened {url} for {repo}#{number}.")
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=summary(__doc__),
        epilog="Reads the issue and opens the pull request with $GITHUB_TOKEN, defaulting to `gh auth token`.",
    )
    parser.add_argument("issue_url", help="URL to the GitHub issue")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument(
        "--isolate",
        action="store_true",
        help="Run agy inside a microsandbox microVM using the agy-auth volume, with a copy of the "
        "repository's files mounted writable, passing it --dangerously-skip-permissions",
    )
    where.add_argument("--on-host", action="store_true", help="Run agy on this machine")
    parser.add_argument("--model", default=None, help="Antigravity model to use (default: agy's configured default)")
    parser.add_argument(
        "--effort",
        choices=issue_agent.EFFORT_CHOICES,
        default="medium",
        help="Antigravity effort level (default: %(default)s)",
    )
    parser.add_argument(
        "--agy-cmd",
        default=None,
        help="Command prefix used to invoke Antigravity (default: agy; not allowed with --isolate)",
    )
    agy_sandbox.add_setup_arguments(parser)
    agy_sandbox.add_memory_argument(parser)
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
        help="Pass --dangerously-skip-permissions to agy with --on-host (--isolate always passes it)",
    )
    parser.add_argument(
        "--include-untrusted",
        action="store_true",
        help="Implement an issue opened by someone who isn't an owner, member or collaborator, "
        "and include such people's comments (consider pairing with --isolate)",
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
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the diff, title and body to stdout instead of pushing and opening the pull request",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    return github.guarded(f"{github.annotation('error')}{PROG}: ", lambda: _run(args))


run = main
