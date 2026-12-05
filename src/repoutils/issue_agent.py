"""The code that commands running Antigravity (``agy``) on a GitHub issue share.

It reads the issue and its comments, keeps text from people the repository
trusts, runs ``agy`` headless (directly, or in a microsandbox VM), and logs the
progress in its stream-json output. ``plan-issue`` and ``implement-issue`` use it."""

import argparse
import contextlib
import errno
import json
import re
import secrets
import shlex
import subprocess
import sys
import time
from collections.abc import Generator, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from repoutils import config, github
from repoutils.commands import agy_sandbox, check_pins

GUEST_REPO_DIR = f"{agy_sandbox.GUEST_HOME_DIR}/repo"
GUEST_VENV_DIR = f"{agy_sandbox.GUEST_HOME_DIR}/.venv"
_GUEST_ENV_EXPORT = f'export UV_PROJECT_ENVIRONMENT={GUEST_VENV_DIR} PATH="{GUEST_VENV_DIR}/bin:$PATH"'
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


def is_trusted(item: dict[str, Any]) -> bool:
    """Whether an issue or comment's author is the repository's owner, a member or a collaborator."""
    return item.get("author_association") in TRUSTED_ASSOCIATIONS


def prompt_comments(
    repo: str, number: int, issue: dict[str, Any], comments: list[dict[str, Any]], *, include_untrusted: bool, verb: str
) -> list[dict[str, Any]]:
    """The comments whose text goes into the prompt: every one with ``include_untrusted``,
    else only those of trusted authors. Without ``include_untrusted``, raises RuntimeError
    if the issue's own author isn't trusted, saying that --include-untrusted would
    ``verb`` it anyway."""
    if include_untrusted:
        return comments
    if not is_trusted(issue):
        author = (issue.get("user") or {}).get("login") or "unknown"
        raise RuntimeError(
            f"{repo}#{number} was opened by @{author}, who isn't an owner, member or collaborator "
            f"of the repository (pass --include-untrusted to {verb} it anyway)."
        )
    trusted = [comment for comment in comments if is_trusted(comment)]
    if len(trusted) < len(comments):
        print(
            f"Leaving out {len(comments) - len(trusted)} comment(s) by people who aren't owners, "
            "members or collaborators.",
            file=sys.stderr,
        )
    return trusted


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


def ensure_sandbox_volume() -> None:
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
    exec_cmd = [*agy_sandbox.MSB_CMD, "exec", "--stream", "--no-stdin", "--workdir", GUEST_REPO_DIR, sandbox_name]
    return [*exec_cmd, "--", "sh", "-c", f'{_GUEST_ENV_EXPORT}; exec "$@"', "_", *inner_cmd]


def _has_dev_group(repo_dir: Path) -> bool:
    try:
        pyproject = config.read_pyproject(repo_dir / config.PYPROJECT)
    except (OSError, config.ConfigError):
        return False
    groups = pyproject.get("dependency-groups")
    return isinstance(groups, dict) and "dev" in groups


def default_setup(repo_dir: Path) -> list[str]:
    """The default setup commands for ``repo_dir`` in the microsandbox VM:
    ``just`` at the ``justfile``'s minimum version (else latest), plus
    ``uv sync --locked`` (with ``--group dev`` when defined) if ``uv.lock``
    and ``pyproject.toml`` are present."""
    just_version = check_pins.just_minimum(repo_dir)
    just_pkg = f"rust-just=={just_version}" if just_version else "rust-just"
    steps = [f"uv tool install {shlex.quote(just_pkg)}"]
    if (repo_dir / "uv.lock").is_file() and (repo_dir / config.PYPROJECT).is_file():
        steps.append("uv sync --locked --group dev" if _has_dev_group(repo_dir) else "uv sync --locked")
    return steps


def has_synced_env(setup: Sequence[str]) -> bool:
    """Whether ``setup`` runs ``uv sync`` to install the project's environment."""
    return any(re.search(r"\buv\s+sync\b", step) for step in setup)


def add_setup_arguments(parser: argparse.ArgumentParser) -> None:
    """Add --setup and --no-setup, which setup_steps reads."""
    parser.add_argument(
        "--setup",
        action="append",
        metavar="COMMAND",
        help="A shell command to run in the microsandbox VM before agy, with --isolate; repeat for more "
        "(default: [tool.repoutils.agy] setup, else pinned rust-just and uv sync --locked)",
    )
    parser.add_argument("--no-setup", action="store_true", help="Run no setup commands before agy")


def validate_setup_args(args: argparse.Namespace) -> None:
    """Reject invalid --setup / --no-setup combinations before any network or clone work."""
    if (args.setup is not None or args.no_setup) and not args.isolate:
        raise ValueError("--setup and --no-setup need --isolate, as setup commands run only in the microsandbox VM.")
    if args.setup is not None and args.no_setup:
        raise ValueError("--setup cannot be combined with --no-setup.")


def setup_steps(args: argparse.Namespace, repo_dir: Path = Path()) -> list[str]:
    """The setup commands that --setup and --no-setup give, else ``repo_dir``'s
    ``[tool.repoutils.agy] setup``, else ``default_setup(repo_dir)``, and none
    without --isolate, as they run only in the VM. Raises ValueError if either
    option is given without --isolate."""
    validate_setup_args(args)
    if args.no_setup or not args.isolate:
        return []
    if args.setup is not None:
        return list(args.setup)
    section = config.section("agy", repo_dir)
    if "setup" in section:
        return config.string_list(section, "setup", [], "[tool.repoutils.agy]")
    return default_setup(repo_dir)


@contextlib.contextmanager
def isolated_sandbox(repo_dir: Path, *, name_prefix: str, read_only: bool, setup: Sequence[str] = ()) -> Generator[str]:
    """Boot a microsandbox VM named ``<name_prefix>-<random hex>`` with ``repo_dir`` mounted
    (read-only if ``read_only``), run each ``setup`` command in it with ``sh -c``,
    yield its name, then remove it."""
    name = f"{name_prefix}-{secrets.token_hex(4)}"
    mode = "ro," if read_only else ""
    mount = f"{repo_dir.resolve()}:{GUEST_REPO_DIR}:{mode}{agy_sandbox.GUEST_UID_GID}"
    print(f"Starting microsandbox VM {name}...", file=sys.stderr)
    run_cmd(agy_sandbox.build_create_command(name, ["--mount-dir", mount]))
    try:
        for step in setup:
            print(f"Running setup command: {step}", file=sys.stderr)
            exec_cmd = [*agy_sandbox.MSB_CMD, "exec", "--no-stdin", "--workdir", GUEST_REPO_DIR, name]
            run_cmd([*exec_cmd, "--", "sh", "-c", f"{_GUEST_ENV_EXPORT}\n{step}"])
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
    name_prefix: str = "agy",
    read_only: bool = True,
    setup: Sequence[str] = (),
) -> str:
    """Run Antigravity CLI in headless streaming mode, printing progress to stderr, and return its response.

    With ``isolate``, it runs in a microsandbox VM from ``isolated_sandbox``, given
    ``name_prefix``, ``read_only`` and ``setup``.
    """
    isolation = (
        isolated_sandbox(repo_dir, name_prefix=name_prefix, read_only=read_only, setup=setup) if isolate else None
    )
    with isolation or contextlib.nullcontext() as sandbox_name:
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


def format_duration(seconds: float) -> str:
    """``seconds`` as whole hours, minutes and seconds, such as ``1h 2m 3s``, ``4m 5s`` or ``6s``."""
    minutes, secs = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    return f"{minutes}m {secs}s" if minutes else f"{secs}s"


def _stream_antigravity(cmd: list[str], *, cwd: Path | None, display_repo_dir: Path) -> str:
    """Run ``cmd``, log the progress in its stream-json output, log how long
    it ran, and return the response."""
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
    print(f"[agy] finished in {format_duration(time.monotonic() - start)}", file=sys.stderr, flush=True)

    if result_payload is not None and result_payload.get("status") != "SUCCESS":
        status = result_payload.get("status")
        error_msg = result_payload.get("error") or f"status={status}"
        suffix = f" (exit code {returncode})" if returncode != 0 else ""
        raise RuntimeError(f"Antigravity headless run failed{suffix}: {error_msg}")
    if returncode != 0:
        raise RuntimeError(f"Antigravity exited with code {returncode}.")
    if result_payload is None:
        raise RuntimeError("Antigravity stream ended without a final result event.")

    response = str(result_payload.get("response") or "").strip()
    if not response:
        raise RuntimeError("Antigravity returned an empty response.")
    return response
