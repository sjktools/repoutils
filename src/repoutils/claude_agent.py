"""Run Claude Code headless on the host, in auto mode, and check its stream-json output."""

import json
import sys
import tempfile
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any, NamedTuple

from repoutils import config
from repoutils.codex_agent import printable, read_output

DEFAULT_MODEL = "opus"
"""The model that ``--harness claude`` asks for unless given ``--model`` or ``[tool.repoutils.claude] model``,
as Claude Code's own default for a fresh configuration can be a small model."""
READ_ONLY_TOOLS_DENIED = "Edit,Write,NotebookEdit"
HOST_PERMISSION_MODE = "auto"
CREDENTIAL_WARNING = timedelta(days=7)
_MAX_DETAIL = 200
# Keys of a tool_use block's input to show in progress logs, in priority order.
_DETAIL_KEYS = ("command", "file_path", "notebook_path", "pattern", "path", "url", "query", "description")


def configured_model(repo_dir: Path) -> str:
    """``repo_dir``'s ``[tool.repoutils.claude] model``, or DEFAULT_MODEL."""
    value = config.section("claude", repo_dir).get("model", DEFAULT_MODEL)
    if not isinstance(value, str) or not value.strip():
        raise config.ConfigError('[tool.repoutils.claude] model must be a model name, such as "opus"')
    return value.strip()


def sandbox_note(*, read_only: bool) -> str:
    """The prompt's note on what the permission settings stop the agent from doing."""
    if not read_only:
        return ""
    return (
        " You can't use the Edit, Write or NotebookEdit tools, and don't write files in the repository by other means."
    )


_GLOB_CHARACTERS = frozenset("*?[]{}()\\!")


def _path_rule(path: Path) -> str:
    # Permission rules are gitignore-style globs, so a pattern character in the path could match
    # other directories, such as a sibling of the checkout under an allow rule.
    if found := sorted(_GLOB_CHARACTERS.intersection(path.as_posix())):
        raise RuntimeError(
            f"Can't run Claude Code in {path}, as a permission rule can't name a path with {' '.join(found)} in it."
        )
    # `//` starts an absolute path in a permission rule, where `/` is relative to the settings.
    return f"Edit(/{path.as_posix()}/**)"


def settings(repo_dir: Path, *, read_only: bool) -> dict[str, Any]:
    """The ``--settings`` that either deny every edit in ``repo_dir`` or allow edits there.
    Shell commands run without the Bash sandbox, with network access, as auto mode reviews them."""
    paths = sorted({str(repo_dir.absolute()), str(repo_dir.resolve())})
    rules = [_path_rule(Path(path)) for path in paths]
    return {"permissions": {"deny": rules} if read_only else {"allow": rules}}


def command(repo_dir: Path, *, model: str | None, effort: str | None, read_only: bool) -> list[str]:
    """The ``claude`` command line, which reads the prompt from stdin.

    It runs in auto mode, as interactive use does, so a classifier rather than a prompt reviews each action.
    It loads only the user's settings (not the repository's hooks, ``env`` or ``apiKeyHelper``),
    connects no ``.mcp.json`` servers and runs no slash commands. It doesn't use ``--bare``,
    which ignores subscription logins and skips ``CLAUDE.md``."""
    cmd = [
        "claude",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--no-session-persistence",
        "--setting-sources",
        "user",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--permission-mode",
        HOST_PERMISSION_MODE,
        "--permission-prompts",
        "none",
        "--settings",
        json.dumps(settings(repo_dir, read_only=read_only)),
    ]
    if read_only:
        cmd.extend(["--disallowedTools", READ_ONLY_TOOLS_DENIED])
    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["--effort", effort])
    return cmd


class Run(NamedTuple):
    """The final answer and the model that ``system/init`` reported."""

    answer: str
    model: str | None


def run(repo_dir: Path, prompt: str, *, model: str | None, effort: str | None, read_only: bool) -> Run:
    """Run Claude Code in ``repo_dir``, streaming progress to stderr, and return its final answer."""
    cmd = command(repo_dir, model=model, effort=effort, read_only=read_only)
    # Keep the prompt out of argv and avoid blocking on a full stdin pipe while reading progress.
    with tempfile.TemporaryFile() as source:
        source.write(prompt.encode())
        source.seek(0)
        return stream(cmd, cwd=repo_dir, source=source)


def stream(
    cmd: list[str],
    *,
    cwd: Path | None,
    source: IO[bytes] | int,
    permission_mode: str | None = HOST_PERMISSION_MODE,
    login: str = "`claude auth login`",
) -> Run:
    """Run ``cmd``, which prints Claude Code's stream-json, streaming progress to stderr, and return its final
    answer. Unless ``permission_mode`` is None, stop it if ``system/init`` reports another permission mode.
    ``login`` is the command that a warning of an expiring sign-in names."""
    session, status = read_output(
        cmd,
        cwd=cwd,
        env=None,
        source=source,
        read=lambda lines: _progress(lines, permission_mode=permission_mode, login=login),
    )
    return session.check(status)


class _Session(NamedTuple):
    model: str | None
    result: dict[str, Any] | None

    def check(self, status: int) -> Run:
        """The answer, or RuntimeError unless the result is a success, Claude Code exited 0
        and the answer isn't empty."""
        errors: list[str] = []
        result = self.result
        if result is None:
            errors.append("Claude Code gave no result.")
        elif result.get("is_error") is not False or result.get("subtype") != "success":
            # An authentication failure has subtype "success" but is_error true.
            detail = result.get("result") or result.get("errors") or result.get("subtype") or "unknown error"
            errors.append(f"Claude Code failed: {printable(str(detail))}")
        if status < 0:
            errors.append(f"Claude Code was killed by signal {-status}.")
        elif status:
            errors.append(f"Claude Code exited with code {status}.")
        if errors:
            raise RuntimeError(" ".join(errors))
        assert result is not None
        answer = result.get("result")
        if not isinstance(answer, str) or not answer.strip():
            raise RuntimeError("Claude Code returned no final message.")
        return Run(answer, self.model)


def _progress(
    lines: Iterable[bytes], *, permission_mode: str | None = HOST_PERMISSION_MODE, login: str = "`claude auth login`"
) -> _Session:
    model: str | None = None
    result: dict[str, Any] | None = None
    started = False
    for line in lines:
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Claude Code printed a line that isn't JSON.") from exc
        if not isinstance(event, dict):
            raise RuntimeError("Claude Code printed an event that isn't a JSON object.")
        kind, subtype = event.get("type"), event.get("subtype")
        if kind == "system" and subtype == "init":
            if permission_mode is not None and (reported_mode := event.get("permissionMode")) != permission_mode:
                # Stop before the agent acts, as another mode may deny every action or allow any.
                raise RuntimeError(
                    f"Claude Code started in permission mode {printable(str(reported_mode))}, not "
                    f"{permission_mode}, so it may not be available to this account or model."
                )
            started = True
            reported = event.get("model")
            model = reported if isinstance(reported, str) and reported else None
            print(f"Claude Code started with {printable(model or 'an unnamed model')}.", file=sys.stderr)
        elif kind == "system" and subtype == "api_retry":
            print(f"Claude Code is retrying an API request{_retry(event)}.", file=sys.stderr)
        elif kind == "assistant":
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    print(f"Claude Code tool: {_describe(block)}", file=sys.stderr)
        elif kind == "result":
            result = event
            print(f"Claude Code finished{_usage(event)}.", file=sys.stderr)
            _warn_expiry(event.get("credential_expires_at"), login=login)
            if denials := _denials(event.get("permission_denials")):
                print(f"Claude Code was denied: {denials}", file=sys.stderr)
    if result is not None and not started and permission_mode is not None:
        raise RuntimeError("Claude Code reported no system/init event, so its permission mode can't be checked.")
    return _Session(model, result)


def _describe(block: dict[str, Any]) -> str:
    name = printable(str(block.get("name") or "unknown"))
    params = block.get("input")
    detail = ""
    if isinstance(params, dict):
        detail = next((value for key in _DETAIL_KEYS if isinstance(value := params.get(key), str) and value), "")
    detail = printable(detail)
    if len(detail) > _MAX_DETAIL:
        detail = detail[: _MAX_DETAIL - 3] + "..."
    return f"{name}: {detail}" if detail else name


def _retry(event: dict[str, Any]) -> str:
    details: list[str] = []
    attempt, most = event.get("attempt"), event.get("max_retries")
    if isinstance(attempt, int):
        details.append(f"attempt {attempt}" + (f" of {most}" if isinstance(most, int) else ""))
    if isinstance(status := event.get("error_status"), int):
        details.append(f"status {status}")
    if isinstance(error := event.get("error"), str) and error:
        details.append(printable(error))
    if isinstance(delay := event.get("retry_delay_ms"), int | float) and not isinstance(delay, bool):
        details.append(f"in {delay / 1000:.1f}s")
    return f" ({', '.join(details)})" if details else ""


def _usage(event: dict[str, Any]) -> str:
    """The token counts and cost of a result, as a parenthesised note, or nothing."""
    details: list[str] = []
    usage = event.get("usage")
    if isinstance(usage, dict):
        names = {
            "input_tokens": "input",
            "cache_read_input_tokens": "cached input",
            "cache_creation_input_tokens": "cache write",
            "output_tokens": "output",
        }
        counts = [f"{usage[key]:,} {name}" for key, name in names.items() if isinstance(usage.get(key), int)]
        if counts:
            details.append(f"{', '.join(counts)} tokens")
    cost = event.get("total_cost_usd")
    if isinstance(cost, int | float) and not isinstance(cost, bool):
        details.append(f"${cost:.2f}")
    return f" ({', '.join(details)})" if details else ""


def _denials(value: object) -> str:
    names = (
        [printable(str(item.get("tool_name") or "unknown")) for item in value if isinstance(item, dict)]
        if isinstance(value, list)
        else []
    )
    return ", ".join(names)


def expiry(value: object) -> datetime | None:
    """``credential_expires_at`` as a time, from epoch seconds or milliseconds or an ISO 8601 string, or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        seconds = value / 1000 if value > 1e11 else value
        try:
            return datetime.fromtimestamp(seconds, UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


def _warn_expiry(value: object, now: datetime | None = None, *, login: str = "`claude auth login`") -> None:
    expires = expiry(value)
    if expires is None:
        return
    left = expires - (now or datetime.now(UTC))
    if left <= CREDENTIAL_WARNING:
        if left.total_seconds() <= 0:
            when = "has expired"
        elif left.days:
            when = f"expires in {left.days} days" if left.days > 1 else "expires in a day"
        else:
            when = "expires within a day"
        print(
            f"Warning: Claude Code's sign-in {when} ({expires.astimezone(UTC):%Y-%m-%d %H:%M} UTC). "
            f"Sign in again with {login}.",
            file=sys.stderr,
        )
