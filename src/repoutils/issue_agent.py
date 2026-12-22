"""The code that commands running an agent on a GitHub issue or pull request share.

It parses issue and pull request URLs, reads the issue and its comments, runs
Claude Code, Codex or ``agy`` headless (directly, or in a microsandbox VM), and logs the progress in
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
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlparse

from repoutils import claude_agent, claude_sandbox, codex_agent, codex_sandbox, github, sandbox_volume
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


CreateVm = Callable[[str, list[str], Callable[[], Path], Sequence[str]], list[str]]
"""Builds the command that creates VM ``name`` with ``options`` and ``msb_cmd``.
A harness that mounts the prompt calls the third argument, which writes it to a file and returns its path."""
PrepareVm = Callable[[str, Sequence[str]], str | None]
"""Checks VM ``name`` before setup, returning the guest executable's path if the harness needs one."""


@contextlib.contextmanager
def isolated_sandbox(
    repo_dir: Path,
    *,
    name_prefix: str,
    read_only: bool,
    create_vm: CreateVm,
    write_prompt: Callable[[], Path],
    prepare_vm: PrepareVm | None = None,
    setup: Sequence[str] = (),
    memory: str = agy_sandbox.DEFAULT_MEMORY,
    msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD,
) -> Generator[tuple[str, str | None]]:
    """Boot a microsandbox VM named ``<name_prefix>-<random hex>`` with ``memory``
    and ``repo_dir`` mounted (read-only if ``read_only``), run each ``setup``
    command in it with ``sh -c``, yield its name and optional guest executable path,
    then remove it. ``create_vm`` builds the create command, and may call
    ``write_prompt`` to mount the prompt's file. ``msb_cmd`` runs microsandbox."""
    name = f"{name_prefix}-{secrets.token_hex(4)}"
    mode = "ro," if read_only else ""
    mount = f"{repo_dir.resolve()}:{agy_sandbox.GUEST_REPO_DIR}:{mode}{agy_sandbox.GUEST_UID_GID}"
    print(f"Starting microsandbox VM {name}...", file=sys.stderr)
    options = [agy_sandbox.memory_option(memory), "--mount-dir", mount]
    run_cmd(create_vm(name, options, write_prompt, msb_cmd))
    try:
        executable = prepare_vm(name, msb_cmd) if prepare_vm is not None else None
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


class SandboxNotes(NamedTuple):
    """Prompt notes describing harness sandbox limits for host and isolated runs."""

    host_read_only: str = ""
    host_writable: str = ""
    isolated_read_only: str = ""
    isolated_writable: str = ""

    def for_run(self, *, read_only: bool, isolate: bool) -> str:
        """Return the prompt note for this run mode."""
        if isolate:
            return self.isolated_read_only if read_only else self.isolated_writable
        return self.host_read_only if read_only else self.host_writable


class AgentRunContext(NamedTuple):
    """Parameters passed to a harness runner, preflight check and model resolver."""

    repo_dir: Path
    prompt: str
    model: str | None
    effort: str | None
    agy_cmd: list[str]
    sandbox: bool
    dangerously_skip_permissions: bool
    read_only: bool
    msb_cmd: Sequence[str]
    trusted_config: bool
    sandbox_name: str | None = None
    executable: str | None = None
    project_doc_max_bytes: int | None = None


class Harness(NamedTuple):
    """Per-harness names, CLI restrictions, prompt notes and execution hooks."""

    display_name: str
    commit_name: str
    footer_label: str
    format_footer_model: Callable[[AgentModel | None], str]
    run: Callable[[AgentRunContext], str | AgentRun]
    """Returns the answer, or an ``AgentRun`` when the run itself reports the model, without ``resolve_model``."""
    resolve_model: Callable[[AgentRunContext], AgentModel | None] | None = None
    create_vm: CreateVm | None = None
    """None for a harness that can't run with ``--isolate``, which it must then refuse."""
    default_effort: str | None = None
    refused_options: tuple[str, ...] = ()
    unsupported_efforts: frozenset[str] = frozenset()
    sandbox_notes: SandboxNotes = SandboxNotes()
    seeds_sandbox_volume: bool = False
    login_volume: str | None = None
    """The guest-only login volume that an isolated run resets, which runs take turns to use."""
    prepare_vm: PrepareVm | None = None
    preflight: Callable[[AgentRunContext], AgentRunContext] | None = None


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


def _format_agy_footer_model(model: AgentModel | None) -> str:
    if model is None:
        return " with a model it didn't name"
    if model.label:
        return f" with {model.label} (`{model.id}`)"
    return f" with `{model.id}`"


def _format_codex_footer_model(model: AgentModel | None) -> str:
    details = []
    if model and model.id:
        kind = "requested model" if model.model_requested else "default model"
        details.append(f"{kind} `{model.id}`")
    if model and model.effort:
        kind = "requested effort" if model.effort_requested else "default effort"
        details.append(f"{kind} `{model.effort}`")
    return f" ({', '.join(details)})" if details else ""


def _agy_effort(ctx: AgentRunContext) -> str:
    # run_agent_result fills in the table's default_effort, so agy always has one.
    assert ctx.effort is not None
    return ctx.effort


def _run_agy(ctx: AgentRunContext) -> str:
    cmd = build_antigravity_command(
        ctx.prompt,
        model=ctx.model,
        effort=_agy_effort(ctx),
        agy_cmd=ctx.agy_cmd,
        sandbox=ctx.sandbox,
        dangerously_skip_permissions=ctx.dangerously_skip_permissions,
        sandbox_name=ctx.sandbox_name,
        msb_cmd=ctx.msb_cmd,
    )
    if ctx.sandbox_name is not None:
        return _stream_antigravity(cmd, cwd=None, display_repo_dir=Path(agy_sandbox.GUEST_REPO_DIR), isolated=True)
    return _stream_antigravity(cmd, cwd=ctx.repo_dir, display_repo_dir=ctx.repo_dir)


def _resolve_agy_model(ctx: AgentRunContext) -> AgentModel | None:
    # agy's output names no model, unless given --model, so ask it the way it ran.
    return query_model(
        model=ctx.model,
        effort=_agy_effort(ctx),
        agy_cmd=ctx.agy_cmd,
        cwd=None if ctx.sandbox_name is not None else ctx.repo_dir,
        sandbox_name=ctx.sandbox_name,
        msb_cmd=ctx.msb_cmd,
    )


def _create_agy_vm(
    name: str, options: list[str], _write_prompt: Callable[[], Path], msb_cmd: Sequence[str]
) -> list[str]:
    return agy_sandbox.build_create_command(name, options, msb_cmd=msb_cmd)


def _run_codex(ctx: AgentRunContext) -> str:
    if ctx.sandbox_name is not None:
        assert ctx.executable is not None
        return codex_sandbox.run(
            ctx.sandbox_name,
            ctx.msb_cmd,
            executable=ctx.executable,
            model=ctx.model,
            effort=ctx.effort,
            read_only=ctx.read_only,
            project_doc_max_bytes=ctx.project_doc_max_bytes,
        )
    return codex_agent.run(
        ctx.repo_dir,
        ctx.prompt,
        model=ctx.model,
        effort=ctx.effort,
        read_only=ctx.read_only,
        project_doc_max_bytes=ctx.project_doc_max_bytes,
    )


def _resolve_codex_model(ctx: AgentRunContext) -> AgentModel | None:
    if ctx.sandbox_name is not None:
        assert ctx.executable is not None
        probe = codex_sandbox.discovery_command(ctx.sandbox_name, ctx.msb_cmd, ctx.executable)
        cwd: Path | None = None
    else:
        probe = ["codex", "app-server"]
        cwd = ctx.repo_dir
    resolved, level = codex_agent.discover(probe, cwd, ctx.model, ctx.effort)
    if resolved or level:
        return AgentModel(
            resolved or "", effort=level, model_requested=bool(ctx.model), effort_requested=bool(ctx.effort)
        )
    return None


def _create_codex_vm(
    name: str, options: list[str], write_prompt: Callable[[], Path], msb_cmd: Sequence[str]
) -> list[str]:
    return codex_sandbox.create_command(name, options, write_prompt(), msb_cmd)


def _prepare_codex_vm(name: str, msb_cmd: Sequence[str]) -> str:
    executable = codex_sandbox.resolve_codex(name, msb_cmd)
    codex_sandbox.check_login(name, msb_cmd, executable)
    return executable


def _codex_preflight(ctx: AgentRunContext) -> AgentRunContext:
    # Read before any VM starts, so a bad setting fails first. Discovery takes no turn, so it needs none.
    if not ctx.trusted_config:
        return ctx
    return ctx._replace(project_doc_max_bytes=check_agents_md.codex_limit(ctx.repo_dir))


def _format_claude_footer_model(model: AgentModel | None) -> str:
    details = []
    if model and model.id:
        details.append(f"model `{model.id}`")
    # system/init reports no effort, so name it only when requested.
    if model and model.effort:
        details.append(f"requested effort `{model.effort}`")
    return f" ({', '.join(details)})" if details else ""


def _run_claude(ctx: AgentRunContext) -> AgentRun:
    if ctx.sandbox_name is not None:
        assert ctx.executable is not None
        result = claude_sandbox.run(
            ctx.sandbox_name, ctx.msb_cmd, executable=ctx.executable, model=ctx.model, effort=ctx.effort
        )
    else:
        result = claude_agent.run(ctx.repo_dir, ctx.prompt, model=ctx.model, effort=ctx.effort, read_only=ctx.read_only)
    if result.model is None and ctx.effort is None:
        return AgentRun(result.answer, None)
    return AgentRun(
        result.answer,
        AgentModel(result.model or "", effort=ctx.effort, model_requested=True, effort_requested=bool(ctx.effort)),
    )


def _create_claude_vm(
    name: str, options: list[str], write_prompt: Callable[[], Path], msb_cmd: Sequence[str]
) -> list[str]:
    return claude_sandbox.create_command(name, options, write_prompt(), msb_cmd)


def _claude_preflight(ctx: AgentRunContext) -> AgentRunContext:
    # Claude Code's default for a fresh configuration can be a small model, so always name one.
    if ctx.model:
        return ctx
    model = claude_agent.configured_model(ctx.repo_dir) if ctx.trusted_config else claude_agent.DEFAULT_MODEL
    print(f"Asking Claude Code for model {model}.", file=sys.stderr)
    return ctx._replace(model=model)


_IMPLEMENT_NOTE = " Say in the description which tests and checks you couldn't run, rather than claiming they pass."
DEFAULT_HARNESS = "agy"
HARNESSES: dict[str, Harness] = {
    "agy": Harness(
        display_name="Antigravity",
        commit_name="agy",
        footer_label="Antigravity (`agy`)",
        format_footer_model=_format_agy_footer_model,
        run=_run_agy,
        resolve_model=_resolve_agy_model,
        create_vm=_create_agy_vm,
        default_effort="medium",
        seeds_sandbox_volume=True,
    ),
    "codex": Harness(
        display_name="Codex",
        commit_name="Codex",
        footer_label="Codex (`codex`)",
        format_footer_model=_format_codex_footer_model,
        run=_run_codex,
        resolve_model=_resolve_codex_model,
        create_vm=_create_codex_vm,
        refused_options=("sandbox", "dangerously_skip_permissions", "agy_cmd"),
        unsupported_efforts=frozenset({"max"}),
        sandbox_notes=SandboxNotes(
            host_read_only=codex_sandbox_note(read_only=True),
            host_writable=codex_sandbox_note(read_only=False) + _IMPLEMENT_NOTE,
            isolated_writable=_IMPLEMENT_NOTE,
        ),
        prepare_vm=_prepare_codex_vm,
        login_volume=codex_sandbox.VOLUME,
        preflight=_codex_preflight,
    ),
    "claude": Harness(
        display_name="Claude Code",
        commit_name="Claude Code",
        footer_label="Claude Code (`claude`)",
        format_footer_model=_format_claude_footer_model,
        run=_run_claude,
        create_vm=_create_claude_vm,
        refused_options=("sandbox", "dangerously_skip_permissions", "agy_cmd"),
        sandbox_notes=SandboxNotes(
            host_read_only=claude_agent.sandbox_note(read_only=True),
            host_writable=claude_agent.sandbox_note(read_only=False) + _IMPLEMENT_NOTE,
            isolated_writable=_IMPLEMENT_NOTE,
        ),
        prepare_vm=claude_sandbox.check_login,
        login_volume=claude_sandbox.VOLUME,
        preflight=_claude_preflight,
    ),
}


def harness_spec(harness: str) -> Harness:
    """Return the ``Harness`` description for ``harness``, or raise ValueError."""
    try:
        return HARNESSES[harness]
    except KeyError as exc:
        raise ValueError(f"Unknown harness: {harness!r}.") from exc


def sandbox_note(harness: str, *, read_only: bool, isolate: bool) -> str:
    """Return the prompt's sandbox note for ``harness`` and the run mode."""
    return harness_spec(harness).sandbox_notes.for_run(read_only=read_only, isolate=isolate)


def prepare_isolated(harness: str, *, msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD) -> None:
    """Prepare any host-side microsandbox volume required before an isolated run."""
    if harness_spec(harness).seeds_sandbox_volume:
        ensure_sandbox_volume(msb_cmd=msb_cmd)


def add_harness_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--harness",
        choices=tuple(HARNESSES),
        default=DEFAULT_HARNESS,
        help=f"Agent CLI (default: {DEFAULT_HARNESS}). Use --isolate to run the selected CLI in microsandbox.",
    )


def parse_agent_args(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    args = parser.parse_args(argv)
    if args.effort is None:
        args.effort = harness_spec(args.harness).default_effort
    return args


def agent_name(harness: str) -> str:
    """The name that messages and commit messages give the agent run with ``harness``."""
    return harness_spec(harness).commit_name


def log_run(args: argparse.Namespace) -> None:
    name = harness_spec(args.harness).display_name
    location = ", isolated in microsandbox" if args.isolate else ""
    print(
        f"Running {name} ({args.model or 'default'}, effort={args.effort or 'default'}{location})...", file=sys.stderr
    )


def validate_harness(args: argparse.Namespace) -> None:
    spec = harness_spec(args.harness)
    for option in spec.refused_options:
        value = getattr(args, option)
        if value is not None and value is not False:
            raise ValueError(f"--harness {args.harness} cannot be combined with --{option.replace('_', '-')}.")
    if args.effort in spec.unsupported_efforts:
        raise ValueError(f"--harness {args.harness} does not support --effort {args.effort}.")


def run_agent(repo_dir: Path, prompt: str, **kwargs: Any) -> str:
    """``run_agent_result``'s response alone, without querying the harness for attribution."""
    return run_agent_result(repo_dir, prompt, ask_model=False, **kwargs).response


def run_agent_result(
    repo_dir: Path,
    prompt: str,
    *,
    harness: str = DEFAULT_HARNESS,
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
    spec = harness_spec(harness)
    ctx = AgentRunContext(
        repo_dir=repo_dir,
        prompt=prompt,
        model=model,
        effort=effort or spec.default_effort,
        agy_cmd=agy_cmd,
        sandbox=sandbox,
        dangerously_skip_permissions=dangerously_skip_permissions,
        read_only=read_only,
        msb_cmd=msb_cmd,
        trusted_config=trusted_config,
    )
    if spec.preflight is not None:
        ctx = spec.preflight(ctx)
    with contextlib.ExitStack() as stack:

        def write_prompt() -> Path:
            # Only for a harness that mounts it, and removed after the VM.
            tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix="repoutils-prompt-"))
            prompt_file = Path(tmp) / "prompt"
            prompt_file.write_bytes(prompt.encode())
            return prompt_file

        if isolate:
            assert spec.create_vm is not None, f"{harness} refuses --isolate"
            if spec.login_volume is not None:
                stack.enter_context(sandbox_volume.locked(spec.login_volume))
            sandbox_name, executable = stack.enter_context(
                isolated_sandbox(
                    repo_dir,
                    name_prefix=name_prefix,
                    read_only=read_only,
                    create_vm=spec.create_vm,
                    prepare_vm=spec.prepare_vm,
                    write_prompt=write_prompt,
                    setup=setup,
                    memory=memory,
                    msb_cmd=msb_cmd,
                )
            )
            ctx = ctx._replace(sandbox_name=sandbox_name, executable=executable)
        outcome = spec.run(ctx)
        if isinstance(outcome, AgentRun):
            return outcome if ask_model else outcome._replace(model=None)
        used = spec.resolve_model(ctx) if ask_model and spec.resolve_model is not None else None
    return AgentRun(outcome, used)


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
