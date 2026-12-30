"""The agent harnesses that ``issue_agent`` runs (Antigravity, Codex and Claude Code), kept apart from it for length.

``HARNESSES`` describes each one: its names, the options it refuses, its prompt notes,
and the hooks that run it, find its model and set up its microsandbox VM.
It also holds the ``--harness`` option's parsing and checks."""

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NamedTuple

from repoutils import agy_agent, claude_agent, claude_sandbox, codex_agent, codex_sandbox
from repoutils.commands import agy_sandbox, check_agents_md

EFFORT_CHOICES = ("low", "medium", "high", "xhigh", "max")


class AgentModel(NamedTuple):
    """A requested or reported model ID and optional display label."""

    id: str
    label: str | None = None
    effort: str | None = None
    model_requested: bool = False
    effort_requested: bool = False


CreateVm = Callable[[str, list[str], Callable[[], Path], Sequence[str]], list[str]]
"""Builds the command that creates VM ``name`` with ``options`` and ``msb_cmd``.
A harness that mounts the prompt calls the third argument, which writes it to a file and returns its path."""
PrepareVm = Callable[[str, Sequence[str]], str | None]
"""Checks VM ``name`` before setup, returning the guest executable's path if the harness needs one."""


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
        f" Your commands run in a sandbox that {writable}, so a command that writes a cache "
        "(such as `uv run`, which writes uv's cache in your home directory) may fail."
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
    cmd = agy_agent.build_antigravity_command(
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
        return agy_agent.stream(cmd, cwd=None, display_repo_dir=Path(agy_sandbox.GUEST_REPO_DIR), isolated=True)
    return agy_agent.stream(cmd, cwd=ctx.repo_dir, display_repo_dir=ctx.repo_dir)


def _resolve_agy_model(ctx: AgentRunContext) -> AgentModel | None:
    # agy's output names no model, unless given --model, so ask it the way it ran.
    found = agy_agent.query_model(
        model=ctx.model,
        effort=_agy_effort(ctx),
        agy_cmd=ctx.agy_cmd,
        cwd=None if ctx.sandbox_name is not None else ctx.repo_dir,
        sandbox_name=ctx.sandbox_name,
        msb_cmd=ctx.msb_cmd,
    )
    return AgentModel(*found) if found is not None else None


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
        agy_agent.ensure_sandbox_volume(msb_cmd=msb_cmd)


def github_note(*, isolate: bool, github_token: bool, report_in: str) -> str:
    """The prompt's note on reading what the prompt refers to, for a run in the VM if ``isolate``,
    with the GitHub token if ``github_token``. ``report_in`` names where the agent says what it couldn't read."""
    note = (
        " To read an issue, a pull request, a repository or a page that this refers to, or that you need, "
        "use `gh` (such as `gh issue view`, `gh pr view` or `gh api`) or fetch it. "
        "Use `gh` only to read: don't comment, push or change anything on GitHub."
    )
    if isolate and github_token:
        note += " Its token works only for `api.github.com`, so `git` can't fetch a private repository."
    elif isolate:
        note += " There is no GitHub token here, so you can read only public repositories, at 60 requests an hour."
    return f"{note} If you need something that you couldn't read, say so in {report_in} rather than guess what it says."


def add_github_token_argument(parser: argparse.ArgumentParser) -> None:
    """Add --no-github-token, which ``vm_github_token`` reads."""
    parser.add_argument(
        "--no-github-token",
        action="store_true",
        help="With --isolate, don't give the agent this command's GitHub token, which it otherwise gets for "
        "api.github.com only, so it can read private repositories (off anyway with --include-untrusted)",
    )


def validate_github_token_args(args: argparse.Namespace) -> None:
    """Reject --no-github-token without --isolate, before any network or clone work."""
    if args.no_github_token and not args.isolate:
        raise ValueError("--no-github-token needs --isolate, as an agent on the host has the host's credentials.")


def vm_github_token(args: argparse.Namespace, token: str) -> str | None:
    """``token``, for the VM of an ``--isolate`` run, unless given --no-github-token or --include-untrusted,
    as untrusted text could steer the agent to write to GitHub with it."""
    if not args.isolate or args.no_github_token or getattr(args, "include_untrusted", False):
        return None
    return token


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
