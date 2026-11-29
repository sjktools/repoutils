"""Clone a GitHub issue's repository, generate an implementation plan with the
Antigravity CLI (``agy``), and post it as a marked issue comment.

Requires ``gh`` (for cloning) on ``PATH``, and an authenticated ``agy`` on
``PATH`` too unless given ``--isolate``, which runs the image's ``agy`` in a
microVM through ``uvx`` and ``microsandbox``. Reads and posts comments with
``$GITHUB_TOKEN``, defaulting to ``gh auth token``. The comment starts with the
hidden marker ``<!-- repoutils-<name> -->`` so later runs can update or hide it
without picking up another repository's ``comment-prefix`` setting.

Only text from the repository's owner, members and collaborators goes into the
prompt: it refuses an issue anyone else opened, and leaves out their comments,
unless given ``--include-untrusted`` (consider pairing with ``--isolate``)."""

import argparse
import contextlib
import errno
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Generator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from repoutils import config, github
from repoutils.commands import agy_sandbox
from repoutils.docstrings import summary

PROG = "repoutils plan-issue"
GUEST_REPO_DIR = f"{agy_sandbox.GUEST_HOME_DIR}/repo"
ISSUE_URL_RE = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9_-]*)/([A-Za-z0-9._-]+)/issues/(\d+)/?$")
EFFORT_CHOICES = ("low", "medium", "high", "xhigh", "max")
# The author associations whose issues and comments go into the prompt.
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
# Parameter keys in agy's tool_info.parameters to surface in progress logs, in priority order.
TOOL_DETAIL_KEYS = (
    "CommandLine",
    "Path",
    "TargetFile",
    "AbsolutePath",
    "DirectoryPath",
    "query",
    "Query",
    "SearchPath",
    "Url",
    "Pattern",
    "Role",
)
PATH_DETAIL_KEYS = frozenset({"Path", "TargetFile", "AbsolutePath", "DirectoryPath", "SearchPath"})
MAX_TOOL_DETAIL_LEN = 120


def parse_issue_url(url: str) -> tuple[str, int]:
    """Return ``('owner/repo', issue_number)`` from a GitHub issue URL."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() not in {
        "github.com",
        "www.github.com",
    }:
        raise ValueError(f"Not a GitHub issue URL: {url}")

    match = ISSUE_URL_RE.match(parsed.path)
    if not match:
        raise ValueError(f"Expected URL of the form https://github.com/owner/repo/issues/123, got: {url}")

    owner, repo, number = match.groups()
    if repo in {".", ".."}:
        raise ValueError(f"Invalid repository name in URL: {url}")
    return f"{owner}/{repo}", int(number)


def run_cmd(
    cmd: list[str],
    *,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess command and raise a clear error on failure."""
    try:
        return subprocess.run(
            cmd,
            cwd=cwd,
            check=True,
            text=True,
            capture_output=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required executable not found: {cmd[0]}") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        stdout = (exc.stdout or "").strip()
        details = stderr or stdout or f"exit code {exc.returncode}"
        raise RuntimeError(f"Command failed: {shlex.join(cmd)}\n{details}") from exc


def fetch_open_issue(repo: str, number: int, token: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Fetch an issue and all of its comments via the GitHub API, ensuring it is open."""
    issue: dict[str, Any] = github.request("GET", f"{github.API_URL}/repos/{repo}/issues/{number}", token)
    if "pull_request" in issue:
        raise RuntimeError(f"{repo}#{number} is a pull request, not an issue.")
    state = str(issue.get("state", "")).upper()
    if state != "OPEN":
        raise RuntimeError(f"Issue {repo}#{number} is not open (current state: {state or 'UNKNOWN'}).")

    comments = github.issue_comments(repo, number, token)
    return issue, comments


def is_trusted(item: dict[str, Any]) -> bool:
    """Whether an issue or comment's author is the repository's owner, a member or a collaborator."""
    return item.get("author_association") in TRUSTED_ASSOCIATIONS


def format_issue_context(
    issue: dict[str, Any],
    comments: list[dict[str, Any]],
    *,
    marker: str | None = None,
) -> str:
    """Format the issue description and comments into Markdown for the agent prompt.

    When ``marker`` is given, earlier comments starting with it (such as a previous
    generated plan) are skipped so they do not anchor the new plan.
    """
    author = (issue.get("user") or {}).get("login") or "unknown"
    body = (issue.get("body") or "").strip() or "_No description provided._"

    lines = [
        f"# Issue #{issue['number']}: {issue['title']}",
        f"URL: {issue.get('html_url', '')}",
        f"Author: @{author}",
        "",
        "## Description",
        body,
    ]

    kept_comments = [
        comment for comment in comments if marker is None or not (comment.get("body") or "").startswith(marker)
    ]
    if kept_comments:
        lines.append("")
        lines.append("## Comments")
        for idx, comment in enumerate(kept_comments, start=1):
            c_author = (comment.get("user") or {}).get("login") or "unknown"
            c_created = comment.get("created_at") or ""
            c_body = (comment.get("body") or "").strip()
            lines.append(f"### Comment {idx} by @{c_author} ({c_created})")
            lines.append(c_body)
            lines.append("")

    return "\n".join(lines)


def build_prompt(issue_context: str) -> str:
    """Build the headless Antigravity prompt."""
    return (
        "You are tasked with studying the GitHub issue below and the repository in the "
        "current working directory, then producing a concrete implementation plan.\n"
        "\n"
        "Instructions:\n"
        "1. Follow the repository's root `AGENTS.md` (loaded automatically) and check for "
        "any relevant `AGENTS.md` files in subdirectories you inspect.\n"
        "2. Study the issue description, all comments, and the relevant parts of the codebase.\n"
        "3. Do NOT modify any files or run destructive commands; this is a planning-only pass.\n"
        "4. Output ONLY the Markdown implementation plan (no preamble or conversational "
        "filler), structured clearly so it can be posted directly as a GitHub issue comment. "
        "Include:\n"
        "   - Summary of the goal / root cause\n"
        "   - Relevant files and components to change\n"
        "   - Step-by-step implementation plan\n"
        "   - Edge cases, risks, and testing strategy\n"
        "\n"
        f"{issue_context}\n"
    )


def _relativize_path(raw_path: str, repo_dir: Path | None) -> str:
    """Return ``raw_path`` relative to ``repo_dir`` when it lies inside it."""
    if repo_dir is None:
        return raw_path
    path = Path(raw_path)
    for base in (repo_dir, repo_dir.resolve()):
        try:
            return str(path.relative_to(base))
        except ValueError:
            continue
    return raw_path


def _format_tool_detail(step: dict[str, Any], *, repo_dir: Path | None = None) -> str | None:
    """Extract a concise one-line summary of a tool call from a ``step_update`` payload."""
    tool_info = step.get("tool_info")
    if not isinstance(tool_info, dict):
        return None
    params = tool_info.get("parameters")
    if not isinstance(params, dict):
        return None

    for key in TOOL_DETAIL_KEYS:
        raw = params.get(key)
        if not isinstance(raw, str):
            continue
        value = raw.strip()
        if not value:
            continue
        line_range = ""
        if key in PATH_DETAIL_KEYS:
            value = _relativize_path(value, repo_dir)
            start = params.get("StartLine")
            end = params.get("EndLine")
            if isinstance(start, int) and not isinstance(start, bool):
                if isinstance(end, int) and not isinstance(end, bool):
                    line_range = f":{start}-{end}"
                else:
                    line_range = f":{start}-"
        # Replace control characters such as ESC, so a value can't send escape sequences to the terminal.
        detail = "".join(char if char.isprintable() else " " for char in value)
        detail = " ".join(detail.split())
        limit = MAX_TOOL_DETAIL_LEN - len(line_range)
        if len(detail) > limit:
            detail = f"{detail[: limit - 3]}..."
        return f"{detail}{line_range}"
    return None


def _handle_stream_event(event: dict[str, Any], *, repo_dir: Path | None = None) -> dict[str, Any] | None:
    """Log progress for one streaming event and return the result payload if present."""
    event_type = event.get("event")
    if event_type == "init":
        conv_id = event.get("conversation_id", "")
        print(f"[agy] started (conversation {conv_id})", file=sys.stderr, flush=True)
    elif event_type == "step_update":
        step = event.get("step_update")
        if isinstance(step, dict):
            step_type = step.get("step_type", "")
            state = step.get("state", "")
            if step_type == "tool" and state == "ACTIVE":
                tool_name = step.get("tool_name") or "unknown"
                detail = _format_tool_detail(step, repo_dir=repo_dir)
                suffix = f": {detail}" if detail else "..."
                print(f"[agy] tool: {tool_name}{suffix}", file=sys.stderr, flush=True)
            elif step_type == "agent_response" and state == "DONE":
                dur = step.get("duration_seconds")
                suffix = f" ({dur:.1f}s)" if isinstance(dur, int | float) else ""
                print(f"[agy] response ready{suffix}", file=sys.stderr, flush=True)
    elif event_type == "result":
        raw_result = event.get("result")
        return raw_result if isinstance(raw_result, dict) else {}
    return None


def _ensure_sandbox_volume() -> None:
    """Initialize the agy-auth microsandbox volume, translating errors to RuntimeError."""
    try:
        agy_sandbox.ensure_volume()
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required executable not found: {agy_sandbox.MSB_CMD[0]}") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        details = stderr or f"exit code {exc.returncode}"
        raise RuntimeError(f"Failed to initialize microsandbox volume: {details}") from exc


def build_antigravity_command(
    prompt: str,
    *,
    model: str | None = None,
    effort: str,
    agy_cmd: list[str],
    sandbox: bool = False,
    dangerously_skip_permissions: bool = False,
    sandbox_name: str | None = None,
) -> list[str]:
    """Build the command to run Antigravity directly, or in the microsandbox VM ``sandbox_name``."""
    inner_cmd = [*agy_cmd, "-p", prompt]
    if model is not None:
        inner_cmd.extend(["--model", model])
    inner_cmd.extend(["--effort", effort])
    if sandbox:
        inner_cmd.append("--sandbox")
    if dangerously_skip_permissions:
        inner_cmd.append("--dangerously-skip-permissions")
    inner_cmd.extend(["--disable-slash-commands", "--output-format", "stream-json"])
    if sandbox_name is None:
        return inner_cmd
    # `microsandbox run` holds back a command's output until it exits when stdin isn't a terminal,
    # but `exec --stream` passes each line on as it comes, so the progress log keeps up.
    return [
        *agy_sandbox.MSB_CMD,
        "exec",
        "--stream",
        "--no-stdin",
        "--workdir",
        GUEST_REPO_DIR,
        sandbox_name,
        "--",
        *inner_cmd,
    ]


@contextlib.contextmanager
def _isolated_sandbox(repo_dir: Path) -> Generator[str]:
    """Boot a microsandbox VM with ``repo_dir`` mounted read-only, yield its name, then remove it."""
    name = f"plan-issue-{secrets.token_hex(4)}"
    mount = f"{repo_dir.resolve()}:{GUEST_REPO_DIR}:ro,{agy_sandbox.GUEST_UID_GID}"
    print(f"Starting microsandbox VM {name}...", file=sys.stderr)
    run_cmd(agy_sandbox.build_create_command(name, ["--mount-dir", mount]))
    try:
        yield name
    finally:
        result = subprocess.run(
            [*agy_sandbox.MSB_CMD, "remove", "--force", "--quiet", name],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            print(
                f"Warning: failed to remove microsandbox VM {name!r}. "
                f"Remove it with `{shlex.join([*agy_sandbox.MSB_CMD, 'remove', '--force', name])}`.",
                file=sys.stderr,
            )


def run_antigravity(
    repo_dir: Path,
    prompt: str,
    *,
    model: str | None = None,
    effort: str,
    agy_cmd: list[str],
    sandbox: bool = False,
    dangerously_skip_permissions: bool = False,
    isolate: bool = False,
) -> str:
    """Run Antigravity CLI in headless streaming mode, printing progress to stderr."""
    with _isolated_sandbox(repo_dir) if isolate else contextlib.nullcontext() as sandbox_name:
        cmd = build_antigravity_command(
            prompt,
            model=model,
            effort=effort,
            agy_cmd=agy_cmd,
            sandbox=sandbox,
            dangerously_skip_permissions=dangerously_skip_permissions,
            sandbox_name=sandbox_name,
        )
        if sandbox_name is not None:
            return _stream_antigravity(cmd, cwd=None, display_repo_dir=Path(GUEST_REPO_DIR))
        return _stream_antigravity(cmd, cwd=repo_dir, display_repo_dir=repo_dir)


def _stream_antigravity(cmd: list[str], *, cwd: Path | None, display_repo_dir: Path) -> str:
    """Run ``cmd``, log the progress in its stream-json output, and return the plan."""
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=None,  # Let agy diagnostics/warnings stream directly to terminal.
            text=True,
            bufsize=1,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required executable not found: {cmd[0]}") from exc
    except OSError as exc:
        if exc.errno == errno.E2BIG:
            raise RuntimeError("Prompt is too large to pass to agy on the command line.") from exc
        raise

    result_payload: dict[str, Any] | None = None
    with proc:
        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    # Surface any unexpected non-JSON line on stderr.
                    print(f"[agy] {line}", file=sys.stderr, flush=True)
                    continue
                if not isinstance(event, dict):
                    print(f"[agy] {line}", file=sys.stderr, flush=True)
                    continue
                payload = _handle_stream_event(event, repo_dir=display_repo_dir)
                if payload is not None:
                    result_payload = payload
            returncode = proc.wait()
        except BaseException:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            raise

    if result_payload is not None and result_payload.get("status") != "SUCCESS":
        status = result_payload.get("status")
        error_msg = result_payload.get("error") or f"status={status}"
        suffix = f" (exit code {returncode})" if returncode != 0 else ""
        raise RuntimeError(f"Antigravity headless run failed{suffix}: {error_msg}")
    if returncode != 0:
        raise RuntimeError(f"Antigravity exited with code {returncode}.")
    if result_payload is None:
        raise RuntimeError("Antigravity stream ended without a final result event.")

    plan = str(result_payload.get("response") or "").strip()
    if not plan:
        raise RuntimeError("Antigravity returned an empty response.")
    return plan


def _run(args: argparse.Namespace) -> int:
    repo, number = parse_issue_url(args.issue_url)
    if args.isolate and args.agy_cmd is not None:
        raise ValueError("--isolate cannot be combined with --agy-cmd.")
    agy_cmd = shlex.split(args.agy_cmd if args.agy_cmd is not None else "agy")
    if not agy_cmd:
        raise ValueError("--agy-cmd must not be empty.")
    token = os.environ.get("GITHUB_TOKEN") or github.gh_output("auth", "token")
    marker = f"<!-- {config.DEFAULT_COMMENT_PREFIX}-{args.marker_name} -->"

    print(f"Checking issue {repo}#{number}...", file=sys.stderr)
    issue, comments = fetch_open_issue(repo, number, token)
    # The update-only check below reads every comment, as the token's own
    # earlier plan may be a bot's, which isn't a collaborator.
    prompt_comments = comments
    if not args.include_untrusted:
        if not is_trusted(issue):
            author = (issue.get("user") or {}).get("login") or "unknown"
            raise RuntimeError(
                f"{repo}#{number} was opened by @{author}, who isn't an owner, member or collaborator "
                "of the repository (pass --include-untrusted to plan it anyway)."
            )
        prompt_comments = [comment for comment in comments if is_trusted(comment)]
        if len(prompt_comments) < len(comments):
            print(
                f"Leaving out {len(comments) - len(prompt_comments)} comment(s) by people who aren't owners, "
                "members or collaborators.",
                file=sys.stderr,
            )

    resolved_author: str | None = args.author
    if args.post_mode in {"replace", "update-only"} and not args.dry_run:
        resolved_author = github.comment_author(args.author, token)
        if args.post_mode == "update-only":
            has_earlier = any(
                (comment.get("body") or "").startswith(marker)
                and (comment.get("user") or {}).get("login") == resolved_author
                for comment in comments
            )
            if not has_earlier:
                print(f"Not posting: {repo}#{number} has no earlier comment to update.")
                return 0

    issue_context = format_issue_context(issue, prompt_comments, marker=marker)

    if args.isolate:
        _ensure_sandbox_volume()

    with tempfile.TemporaryDirectory(prefix="issue-plan-") as tmp:
        repo_dir = Path(tmp) / "repo"

        print(f"Cloning {repo} into {repo_dir}...", file=sys.stderr)
        run_cmd(["gh", "repo", "clone", f"github.com/{repo}", str(repo_dir), "--", "--depth", "1"])

        model_label = args.model or "default"
        isolated_note = ", isolated in microsandbox" if args.isolate else ""
        print(f"Running Antigravity ({model_label}, effort={args.effort}{isolated_note})...", file=sys.stderr)
        prompt = build_prompt(issue_context)
        plan_md = run_antigravity(
            repo_dir,
            prompt,
            model=args.model,
            effort=args.effort,
            agy_cmd=agy_cmd,
            sandbox=args.sandbox,
            dangerously_skip_permissions=args.dangerously_skip_permissions,
            isolate=args.isolate,
        )

    if args.dry_run:
        print(plan_md)
        return 0

    print(f"Posting comment to {repo}#{number} with marker '{marker}'...", file=sys.stderr)
    hidden = github.post_marked_comment(
        repo, number, marker, f"{marker}\n{plan_md}\n", token, mode=args.post_mode, author=resolved_author
    )
    if hidden is None:
        print(f"Not posting: {repo}#{number} has no earlier comment to update.")
    elif args.post_mode == "hide-previous":
        print(f"Posted plan to {repo}#{number}, and hid {hidden} earlier comment(s).")
    else:
        print(f"Posted plan to {repo}#{number}.")
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=summary(__doc__),
        epilog="Reads and posts comments with $GITHUB_TOKEN, defaulting to `gh auth token`.",
    )
    parser.add_argument("issue_url", help="URL to the GitHub issue")
    parser.add_argument(
        "--model",
        default=None,
        help="Antigravity model to use (default: agy's configured default)",
    )
    parser.add_argument(
        "--effort",
        choices=EFFORT_CHOICES,
        default="medium",
        help="Antigravity effort level (default: %(default)s)",
    )
    parser.add_argument(
        "--marker-name",
        default="implementation-plan",
        help="Marker name for the comment (default: %(default)s -> <!-- repoutils-implementation-plan -->)",
    )
    parser.add_argument(
        "--post-mode",
        choices=github.COMMENT_MODES,
        default="replace",
        help="How to handle an existing marked comment (default: %(default)s)",
    )
    parser.add_argument(
        "--author",
        help="Login the token comments as, e.g. github-actions[bot], to find the comment to edit "
        "(default: looked up, which only works for a user token; used only by replace and update-only)",
    )
    parser.add_argument(
        "--agy-cmd",
        default=None,
        help="Command prefix used to invoke Antigravity (default: agy; not allowed with --isolate)",
    )
    parser.add_argument(
        "--isolate",
        action="store_true",
        help="Run agy inside a microsandbox microVM using the agy-auth volume "
        "with the cloned repository mounted read-only (recommended with --include-untrusted)",
    )
    parser.add_argument(
        "--sandbox",
        action="store_true",
        help="Pass --sandbox to agy to enable terminal sandboxing (default: off)",
    )
    parser.add_argument(
        "--dangerously-skip-permissions",
        action="store_true",
        help="Pass --dangerously-skip-permissions to agy",
    )
    parser.add_argument(
        "--include-untrusted",
        action="store_true",
        help="Plan an issue opened by someone who isn't an owner, member or collaborator, "
        "and include such people's comments (consider pairing with --isolate)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the generated plan to stdout instead of posting to GitHub",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    return github.guarded(f"{github.annotation('error')}{PROG}: ", lambda: _run(args))


run = main
