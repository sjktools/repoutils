"""The code that commands running an agent on a GitHub issue or pull request share.

It parses issue and pull request URLs, reads the issue and its comments, runs
Claude Code, Codex or ``agy`` headless (directly, or in a microsandbox VM), and logs the progress in
its stream-json output. ``plan-issue``, ``implement-issue`` and ``review-pr`` use it.
``agent_trust`` decides whose text goes into the prompt."""

import contextlib
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from repoutils import checkout, github, sandbox_volume
from repoutils.agent_harness import DEFAULT_HARNESS, AgentRun, AgentRunContext, CreateVm, PrepareVm, harness_spec
from repoutils.commands import agy_sandbox

ISSUE_URL_RE = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9_-]*)/([A-Za-z0-9._-]+)/issues/(\d+)/?$")
PR_URL_RE = re.compile(r"^/([A-Za-z0-9][A-Za-z0-9_-]*)/([A-Za-z0-9._-]+)/pull/(\d+)(?:/(?:files|commits|checks))?/?$")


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
    github_token: str | None = None,
) -> Generator[tuple[str, str | None]]:
    """Boot a microsandbox VM named ``<name_prefix>-<random hex>`` with ``memory``
    and ``repo_dir`` mounted (read-only if ``read_only``), run each ``setup``
    command in it with ``sh -c``, yield its name and optional guest executable path,
    then remove it. ``create_vm`` builds the create command, and may call
    ``write_prompt`` to mount the prompt's file. ``msb_cmd`` runs microsandbox.
    With ``github_token``, the guest gets ``GH_TOKEN`` as a placeholder that
    microsandbox swaps for the token only in requests to ``api.github.com``."""
    name = f"{name_prefix}-{secrets.token_hex(4)}"
    mode = "ro," if read_only else ""
    mount = f"{repo_dir.resolve()}:{agy_sandbox.GUEST_REPO_DIR}:{mode}{agy_sandbox.GUEST_UID_GID}"
    print(f"Starting microsandbox VM {name}...", file=sys.stderr)
    options = [agy_sandbox.memory_option(memory), "--mount-dir", mount]
    env = None
    if github_token is not None:
        options += agy_sandbox.GITHUB_TOKEN_OPTIONS
        # microsandbox reads the value from its own environment, so it never appears in an argument.
        env = {**os.environ, agy_sandbox.GUEST_GITHUB_TOKEN_VAR: github_token}
    run_cmd(create_vm(name, options, write_prompt, msb_cmd), env=env)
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
    github_token: str | None = None,
) -> AgentRun:
    """Run the selected CLI in headless streaming mode, printing progress to stderr, and return its response
    and available model and effort information when ``ask_model`` is true.

    With ``isolate``, it runs in a microsandbox VM from ``isolated_sandbox``, given
    ``name_prefix``, ``read_only``, ``setup``, ``memory``, ``msb_cmd`` and ``github_token``.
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
                    github_token=github_token,
                )
            )
            ctx = ctx._replace(sandbox_name=sandbox_name, executable=executable)
        outcome = spec.run(ctx)
        if isinstance(outcome, AgentRun):
            return outcome if ask_model else outcome._replace(model=None)
        used = spec.resolve_model(ctx) if ask_model and spec.resolve_model is not None else None
    return AgentRun(outcome, used)


# What a fresh ``gh repo clone`` writes to .git/config: ``upstream`` and ``gh-resolved`` for a fork,
# ``branch.<name>.rebase`` with ``branch.autoSetupRebase``, and a dotted remote name from ``clone.defaultRemoteName``.
_CLONE_CORE_KEYS = frozenset(
    {"repositoryformatversion", "filemode", "bare", "logallrefupdates", "ignorecase", "precomposeunicode", "symlinks"}
)
_CLONE_KEY_RE = re.compile(
    r"remote\..+\.(?:url|fetch|gh-resolved)|branch\..+\.(?:remote|merge|rebase)|extensions\.[^.]+"
)


def check_git_config(repo_dir: Path) -> None:
    """Reject anything in a fresh clone's .git/config that a clone doesn't
    write, and credentials in its remote URLs, before setup or the agent
    sees it, raising RuntimeError without naming the setting or its value."""
    try:
        config = run_cmd(
            ["git", "config", "--file", ".git/config", "--null", "--list"],
            cwd=repo_dir,
            env=checkout.git_env(),
        ).stdout
    except (RuntimeError, OSError, UnicodeError):
        # Git's diagnostics can include the offending configuration.
        raise RuntimeError("Could not verify the clone's Git configuration.") from None

    for entry in filter(None, config.split("\0")):
        name, _, value = entry.partition("\n")
        key = name.lower()
        section, _, rest = key.partition(".")
        if not (section == "core" and rest in _CLONE_CORE_KEYS) and not _CLONE_KEY_RE.fullmatch(key):
            # A key can hold a credential too, as in url.<url>.insteadOf.
            raise RuntimeError("The clone's Git configuration has a setting that a fresh clone doesn't write.")
        if key.endswith(".url"):
            # GitHub SSH remotes use git@host:path or ssh://git@host/path.
            remote = value.removeprefix("ssh://").removeprefix("git@")
            if "@" in remote or "?" in remote or "#" in remote:
                raise RuntimeError("The clone's Git configuration may contain credentials in a URL.")
