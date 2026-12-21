"""The code that commands running an agent on a GitHub issue or pull request share.

It parses issue and pull request URLs, reads the issue and its comments, runs
Codex or ``agy`` headless (directly, or in a microsandbox VM), and logs the progress in
its stream-json output. ``plan-issue``, ``implement-issue`` and ``review-pr`` use it.
``agent_trust`` decides whose text goes into the prompt."""

import argparse
import contextlib
import errno
import json
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator, Sequence
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlparse

from repoutils import codex_agent, codex_sandbox, github
from repoutils.commands import agy_sandbox, check_agents_md

ISSUE_URL_RE = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9_-]*)/([A-Za-z0-9._-]+)/issues/(\d+)/?$")
PR_URL_RE = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9_-]*)/([A-Za-z0-9._-]+)/pull/(\d+)(?:/(?:files|commits|checks))?/?$")
EFFORT_CHOICES = ("low", "medium", "high", "xhigh", "max")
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


def _parse_github_url(url: str, *, pattern: re.Pattern[str], kind: str, example: str) -> tuple[str, int]:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() not in {
        "github.com",
        "www.github.com",
    }:
        raise ValueError(f"Not a GitHub {kind} URL: {url}")

    match = pattern.match(parsed.path)
    if not match:
        raise ValueError(f"Expected URL of the form {example}, got: {url}")

    owner, repo, number = match.groups()
    if repo in {".", ".."}:
        raise ValueError(f"Invalid repository name in URL: {url}")
    return f"{owner}/{repo}", int(number)


def parse_issue_url(url: str) -> tuple[str, int]:
    """Return ``('owner/repo', issue_number)`` from a GitHub issue URL."""
    return _parse_github_url(
        url, pattern=ISSUE_URL_RE, kind="issue", example="https://github.com/owner/repo/issues/123"
    )


def parse_pr_url(url: str) -> tuple[str, int]:
    """Return ``('owner/repo', pr_number)`` from a GitHub pull request URL."""
    return _parse_github_url(
        url, pattern=PR_URL_RE, kind="pull request", example="https://github.com/owner/repo/pull/123"
    )


def run_cmd(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess command and raise a clear error on failure."""
    try:
        return subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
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
        print(f"[agy] started (conversation {conv_id})", file=sys.stderr)
    elif event_type == "step_update":
        step = event.get("step_update")
        if isinstance(step, dict):
            step_type = step.get("step_type", "")
            state = step.get("state", "")
            if step_type == "tool" and state == "ACTIVE":
                tool_name = step.get("tool_name") or "unknown"
                detail = _format_tool_detail(step, repo_dir=repo_dir)
                suffix = f": {detail}" if detail else "..."
                print(f"[agy] tool: {tool_name}{suffix}", file=sys.stderr)
            elif step_type == "agent_response" and state == "DONE":
                dur = step.get("duration_seconds")
                suffix = f" ({dur:.1f}s)" if isinstance(dur, int | float) else ""
                print(f"[agy] response ready{suffix}", file=sys.stderr)
    elif event_type == "result":
        raw_result = event.get("result")
        return raw_result if isinstance(raw_result, dict) else {}
    return None


def ensure_sandbox_volume(*, msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD) -> None:
    """Initialize the agy-auth microsandbox volume, translating errors to RuntimeError."""
    try:
        agy_sandbox.ensure_volume(msb_cmd=msb_cmd)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required executable not found: {msb_cmd[0]}") from exc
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
    msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD,
) -> list[str]:
    """Build the command to run Antigravity directly, or in the microsandbox VM
    ``sandbox_name`` with ``msb_cmd``."""
    inner_cmd = [*agy_cmd, "-p", prompt]
    if model is not None:
        inner_cmd.extend(["--model", model])
    inner_cmd.extend(["--effort", effort])
    if sandbox:
        inner_cmd.append("--sandbox")
    if dangerously_skip_permissions:
        inner_cmd.append("--dangerously-skip-permissions")
    inner_cmd.extend(["--disable-slash-commands", "--output-format", "stream-json"])
    return _in_sandbox(inner_cmd, sandbox_name, msb_cmd)


def _in_sandbox(inner_cmd: list[str], sandbox_name: str | None, msb_cmd: Sequence[str]) -> list[str]:
    """``inner_cmd``, run in the microsandbox VM ``sandbox_name`` with ``msb_cmd`` unless that is None."""
    if sandbox_name is None:
        return inner_cmd
    # `microsandbox run` holds back a command's output until it exits when stdin isn't a terminal,
    # but `exec --stream` passes each line on as it comes, so the progress log keeps up.
    exec_cmd = [
        *msb_cmd,
        "exec",
        "--stream",
        "--no-stdin",
        "--workdir",
        agy_sandbox.GUEST_REPO_DIR,
        sandbox_name,
    ]
    return [*exec_cmd, "--", "sh", "-c", f'{agy_sandbox.GUEST_ENV_EXPORT}; exec "$@"', "_", *inner_cmd]


class AgentModel(NamedTuple):
    """A requested or reported model ID and optional display label."""

    id: str
    label: str | None = None
    effort: str | None = None
    model_requested: bool = False
    effort_requested: bool = False


def query_model(
    *,
    model: str | None,
    effort: str,
    agy_cmd: list[str],
    cwd: Path | None,
    sandbox_name: str | None = None,
    msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD,
) -> AgentModel | None:
    """The model that agy runs with for ``model`` (its default if None) and ``effort``, from its ``/model``
    command, or None, with a warning, if that fails, as the model only goes into a footer."""
    inner_cmd = [*agy_cmd, "-p", "/model"]
    if model is not None:
        inner_cmd.extend(["--model", model])
    inner_cmd.extend(["--effort", effort, "--output-format", "stream-json"])
    try:
        result = subprocess.run(
            _in_sandbox(inner_cmd, sandbox_name, msb_cmd),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"Warning: couldn't ask agy for its model: {error}", file=sys.stderr)
        return None
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        command = event.get("command") if isinstance(event, dict) and event.get("event") == "command_result" else None
        data = command.get("data") if isinstance(command, dict) else None
        if not isinstance(data, dict):
            continue
        model_id, label = data.get("id"), data.get("label")
        if isinstance(model_id, str) and model_id:
            return AgentModel(model_id, label if isinstance(label, str) and label else None)
    print(f"Warning: agy's /model gave no model (exit code {result.returncode}).", file=sys.stderr)
    return None


@contextlib.contextmanager
def isolated_sandbox(
    repo_dir: Path,
    *,
    name_prefix: str,
    read_only: bool,
    codex_prompt: Path | None = None,
    setup: Sequence[str] = (),
    memory: str = agy_sandbox.DEFAULT_MEMORY,
    msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD,
) -> Generator[tuple[str, str | None]]:
    """Boot a microsandbox VM named ``<name_prefix>-<random hex>`` with ``memory``
    and ``repo_dir`` mounted (read-only if ``read_only``), run each ``setup``
    command in it with ``sh -c``, yield its name and optional Codex path, then remove it. ``msb_cmd``
    runs microsandbox. Supplying a Codex prompt selects the Codex image and login volume."""
    name = f"{name_prefix}-{secrets.token_hex(4)}"
    mode = "ro," if read_only else ""
    mount = f"{repo_dir.resolve()}:{agy_sandbox.GUEST_REPO_DIR}:{mode}{agy_sandbox.GUEST_UID_GID}"
    print(f"Starting microsandbox VM {name}...", file=sys.stderr)
    options = [agy_sandbox.memory_option(memory), "--mount-dir", mount]
    create = (
        codex_sandbox.create_command(name, options, codex_prompt, msb_cmd)
        if codex_prompt is not None
        else agy_sandbox.build_create_command(name, options, msb_cmd=msb_cmd)
    )
    run_cmd(create)
    try:
        executable = None
        if codex_prompt is not None:
            executable = codex_sandbox.resolve_codex(name, msb_cmd)
            codex_sandbox.check_login(name, msb_cmd, executable)
        for step in setup:
            print(f"Running setup command: {step}", file=sys.stderr)
            exec_cmd = [*msb_cmd, "exec", "--no-stdin", "--workdir", agy_sandbox.GUEST_REPO_DIR, name]
            run_cmd([*exec_cmd, "--", "sh", "-c", f"{agy_sandbox.GUEST_ENV_EXPORT}\n{step}"])
        yield name, executable
    finally:
        result = subprocess.run(
            [*msb_cmd, "remove", "--force", "--quiet", name],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            print(
                f"Warning: failed to remove microsandbox VM {name!r}. "
                f"Remove it with `{shlex.join([*msb_cmd, 'remove', '--force', name])}`.",
                file=sys.stderr,
            )


class AgentRun(NamedTuple):
    """The final answer and model information, when available."""

    response: str
    model: AgentModel | None


def add_harness_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--harness",
        choices=("agy", "codex"),
        default="agy",
        help="Agent CLI (default: agy). Use --isolate to run the selected CLI in microsandbox.",
    )


def parse_agent_args(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    args = parser.parse_args(argv)
    if args.harness == "agy" and args.effort is None:
        args.effort = "medium"
    return args


def agent_name(harness: str) -> str:
    """The name that messages and commit messages give the agent run with ``harness``."""
    return "Codex" if harness == "codex" else "agy"


def codex_sandbox_note(*, read_only: bool) -> str:
    """The prompt's note on what Codex's sandbox stops its commands from doing, as tests may need it."""
    writable = (
        "can't write files"
        if read_only
        else "can write only in the current working directory and in `$TMPDIR`, not under your home directory"
    )
    return (
        f" Your commands run in a sandbox that has no network access and {writable}, so a command that "
        "downloads packages or writes a cache (such as `uv run`, which writes uv's cache in your home "
        "directory) may fail."
    )


def log_run(args: argparse.Namespace) -> None:
    name = "Codex" if args.harness == "codex" else "Antigravity"
    location = ", isolated in microsandbox" if args.isolate else ""
    print(
        f"Running {name} ({args.model or 'default'}, effort={args.effort or 'default'}{location})...", file=sys.stderr
    )


def validate_harness(args: argparse.Namespace) -> None:
    if args.harness == "codex":
        for flag in ("sandbox", "dangerously_skip_permissions"):
            if getattr(args, flag):
                raise ValueError(f"--harness codex cannot be combined with --{flag.replace('_', '-')}.")
        if args.agy_cmd is not None:
            raise ValueError("--harness codex cannot be combined with --agy-cmd.")
        if args.effort == "max":
            raise ValueError("--harness codex does not support --effort max.")


def run_agent(repo_dir: Path, prompt: str, **kwargs: Any) -> str:
    """``run_agent_result``'s response alone, without querying the harness for attribution."""
    return run_agent_result(repo_dir, prompt, ask_model=False, **kwargs).response


def run_agent_result(
    repo_dir: Path,
    prompt: str,
    *,
    harness: str = "agy",
    model: str | None = None,
    effort: str | None,
    agy_cmd: list[str],
    sandbox: bool = False,
    dangerously_skip_permissions: bool = False,
    isolate: bool = False,
    name_prefix: str = "agy",
    read_only: bool = True,
    setup: Sequence[str] = (),
    memory: str = agy_sandbox.DEFAULT_MEMORY,
    msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD,
    ask_model: bool = True,
    trusted_config: bool = True,
) -> AgentRun:
    """Run the selected CLI in headless streaming mode, printing progress to stderr, and return its response
    and available model and effort information when ``ask_model`` is true.

    With ``isolate``, it runs in a microsandbox VM from ``isolated_sandbox``, given
    ``name_prefix``, ``read_only``, ``setup``, ``memory`` and ``msb_cmd``.
    Codex gets ``repo_dir``'s ``[tool.repoutils.agents-md] max-bytes`` only if ``trusted_config``.
    """
    # Read before any VM starts, so a bad setting fails first. Discovery takes no turn, so it needs none.
    doc_limit = check_agents_md.codex_limit(repo_dir) if harness == "codex" and trusted_config else None
    with contextlib.ExitStack() as stack:
        sandbox_name = executable = None
        if isolate:
            prompt_file = None
            if harness == "codex":
                tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix="repoutils-prompt-"))
                prompt_file = Path(tmp) / "prompt"
                prompt_file.write_bytes(prompt.encode())
            sandbox_name, executable = stack.enter_context(
                isolated_sandbox(
                    repo_dir,
                    name_prefix=name_prefix,
                    read_only=read_only,
                    setup=setup,
                    memory=memory,
                    msb_cmd=msb_cmd,
                    codex_prompt=prompt_file,
                )
            )
        if harness == "codex":
            if sandbox_name is not None:
                assert executable is not None
                response = codex_sandbox.run(
                    sandbox_name,
                    msb_cmd,
                    executable=executable,
                    model=model,
                    effort=effort,
                    read_only=read_only,
                    project_doc_max_bytes=doc_limit,
                )
                probe = codex_sandbox.discovery_command(sandbox_name, msb_cmd, executable)
                cwd = None
            else:
                response = codex_agent.run(
                    repo_dir, prompt, model=model, effort=effort, read_only=read_only, project_doc_max_bytes=doc_limit
                )
                probe = ["codex", "app-server"]
                cwd = repo_dir
            if not ask_model:
                return AgentRun(response, None)
            resolved, level = codex_agent.discover(probe, cwd, model, effort)
            info = (
                AgentModel(resolved or "", effort=level, model_requested=bool(model), effort_requested=bool(effort))
                if resolved or level
                else None
            )
            return AgentRun(response, info)

        effort = effort or "medium"

        cmd = build_antigravity_command(
            prompt,
            model=model,
            effort=effort,
            agy_cmd=agy_cmd,
            sandbox=sandbox,
            dangerously_skip_permissions=dangerously_skip_permissions,
            sandbox_name=sandbox_name,
            msb_cmd=msb_cmd,
        )
        if sandbox_name is not None:
            response = _stream_antigravity(
                cmd, cwd=None, display_repo_dir=Path(agy_sandbox.GUEST_REPO_DIR), isolated=True
            )
        else:
            response = _stream_antigravity(cmd, cwd=repo_dir, display_repo_dir=repo_dir)
        # agy's output names no model, unless given --model, so ask it the way it ran.
        used = (
            query_model(
                model=model,
                effort=effort,
                agy_cmd=agy_cmd,
                cwd=None if sandbox_name is not None else repo_dir,
                sandbox_name=sandbox_name,
                msb_cmd=msb_cmd,
            )
            if ask_model
            else None
        )
    return AgentRun(response, used)


def format_duration(seconds: float) -> str:
    """``seconds`` as whole hours, minutes and seconds, such as ``1h 2m 3s``, ``4m 5s`` or ``6s``."""
    minutes, secs = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    return f"{minutes}m {secs}s" if minutes else f"{secs}s"


def exit_error(returncode: int, *, isolated: bool) -> str:
    """The error for agy exiting with ``returncode``, which says when a signal
    probably killed it: ``microsandbox exec`` exits with 255 for a command a
    signal killed, and ``subprocess`` gives ``-N`` for signal N."""
    if returncode < 0:
        return f"Antigravity was killed by signal {-returncode}."
    if returncode == 255 and isolated:
        return (
            "Antigravity exited with code 255, which microsandbox gives a command that a signal killed, "
            "often because the VM ran out of memory (give it more with --memory)."
        )
    return f"Antigravity exited with code {returncode}."


def _stream_antigravity(cmd: list[str], *, cwd: Path | None, display_repo_dir: Path, isolated: bool = False) -> str:
    """Run ``cmd``, log the progress in its stream-json output, log how long
    it ran, and return the response. ``isolated`` says ``cmd`` runs agy with
    ``microsandbox exec``."""
    start = time.monotonic()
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
                    print(f"[agy] {line}", file=sys.stderr)
                    continue
                if not isinstance(event, dict):
                    print(f"[agy] {line}", file=sys.stderr)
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
    print(f"[agy] finished in {format_duration(time.monotonic() - start)}", file=sys.stderr)

    if result_payload is not None and result_payload.get("status") != "SUCCESS":
        status = result_payload.get("status")
        error_msg = result_payload.get("error") or f"status={status}"
        suffix = f" (exit code {returncode})" if returncode != 0 else ""
        raise RuntimeError(f"Antigravity headless run failed{suffix}: {error_msg}")
    if returncode != 0:
        raise RuntimeError(exit_error(returncode, isolated=isolated))
    if result_payload is None:
        raise RuntimeError("Antigravity stream ended without a final result event.")

    response = str(result_payload.get("response") or "").strip()
    if not response:
        raise RuntimeError("Antigravity returned an empty response.")
    return response
