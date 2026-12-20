"""Collect OpenAI Codex CLI usage and rate limits via `codex app-server`.

Spawns `codex app-server`, performs the JSON-RPC `initialize` / `initialized`
handshake over standard input and output, and queries `account/read`,
`account/rateLimits/read`, and `account/usage/read`. Prints a human-readable
summary by default, or the collected results and errors as JSON with `--json`.
"""

import argparse
import contextlib
import json
import math
import os
import selectors
import subprocess
import sys
import time
from collections.abc import Generator, Sequence
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any, TypeGuard

from repoutils.docstrings import summary

DEFAULT_CMD: tuple[str, ...] = ("codex", "app-server")
DEFAULT_TIMEOUT = 10.0
_TERMINATE_TIMEOUT = 3.0
_MAX_STDERR_BYTES = 65536
_MAX_DAILY_BUCKETS = 7
_QUERIES: tuple[tuple[int, str, str], ...] = (
    (2, "account", "account/read"),
    (3, "rate_limits", "account/rateLimits/read"),
    (4, "usage", "account/usage/read"),
)


def _client_version() -> str:
    try:
        return package_version("repoutils")
    except PackageNotFoundError:
        return "0.0.0"


class RpcError(RuntimeError):
    """A server rejection, distinct from a malformed response or transport failure."""

    def __init__(self, method: str, error: object) -> None:
        super().__init__(f"{method} failed: {error}")
        self.message = str(error.get("message", "")) if isinstance(error, dict) else str(error)


class JsonRpcClient:
    """Newline-delimited JSON-RPC client over a subprocess's stdin/stdout pipes."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        if proc.stdin is None or proc.stdout is None or proc.stderr is None:
            raise RuntimeError("codex app-server pipes are not available")
        self._stdin = proc.stdin
        self._stdout_fd = proc.stdout.fileno()
        self._stderr_fd = proc.stderr.fileno()
        self._buf = bytearray()
        self._stderr_buf = bytearray()
        self._selector = selectors.DefaultSelector()
        self._selector.register(self._stdout_fd, selectors.EVENT_READ, data="stdout")
        self._selector.register(self._stderr_fd, selectors.EVENT_READ, data="stderr")
        self._stderr_open = True

    @property
    def stderr_text(self) -> str:
        return self._stderr_buf.decode("utf-8", errors="replace").strip()

    def close(self) -> None:
        self._selector.close()

    def send(self, msg: dict[str, Any]) -> None:
        payload = (json.dumps(msg) + "\n").encode("utf-8")
        try:
            self._stdin.write(payload)
            self._stdin.flush()
        except BrokenPipeError as error:
            raise self._closed_pipe_error("stdin") from error

    def _closed_pipe_error(self, stream: str) -> EOFError:
        self._drain_available_stderr()
        detail = f": {self.stderr_text}" if self.stderr_text else ""
        return EOFError(f"codex app-server closed {stream} unexpectedly{detail}")

    def _read_stderr(self) -> bool:
        chunk = os.read(self._stderr_fd, 4096)
        if not chunk:
            self._selector.unregister(self._stderr_fd)
            self._stderr_open = False
            return False
        remaining = _MAX_STDERR_BYTES - len(self._stderr_buf)
        if remaining > 0:
            self._stderr_buf.extend(chunk[:remaining])
        return True

    def _drain_available_stderr(self) -> None:
        if not self._stderr_open:
            return
        if self._stdout_fd in self._selector.get_map():
            self._selector.unregister(self._stdout_fd)
        # A server can keep writing diagnostics after closing stdout.
        while len(self._stderr_buf) < _MAX_STDERR_BYTES and self._selector.select(timeout=0):
            if not self._read_stderr():
                break

    def _read_line(self, deadline: float) -> dict[str, Any]:
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                raw = bytes(self._buf[:nl]).decode("utf-8", errors="replace").strip()
                del self._buf[: nl + 1]
                if not raw:
                    continue
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError as error:
                    raise RuntimeError(f"codex app-server returned invalid JSON: {error}") from error
                if not isinstance(parsed, dict):
                    raise RuntimeError(f"codex app-server returned unexpected JSON value: {type(parsed).__name__}")
                return parsed

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out waiting for codex app-server response")

            events = self._selector.select(timeout=remaining)
            if not events:
                raise TimeoutError("Timed out waiting for codex app-server response")

            for key, _ in events:
                if key.data == "stderr":
                    self._read_stderr()
                else:
                    chunk = os.read(self._stdout_fd, 4096)
                    if not chunk:
                        raise self._closed_pipe_error("stdout")
                    self._buf.extend(chunk)

    def request(
        self,
        req_id: int,
        method: str,
        params: dict[str, Any] | None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> dict[str, Any]:
        self.send({"id": req_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            msg = self._read_line(deadline)
            if msg.get("id") != req_id:
                continue
            if "error" in msg and msg["error"] is not None:
                raise RpcError(method, msg["error"])
            result = msg.get("result")
            if result is None:
                return {}
            if not isinstance(result, dict):
                raise RuntimeError(f"{method} returned unexpected result: {type(result).__name__}")
            return result


def _shutdown_process(proc: subprocess.Popen[bytes]) -> None:
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=_TERMINATE_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    else:
        proc.wait()


@contextlib.contextmanager
def app_server(
    cmd: Sequence[str], timeout: float = DEFAULT_TIMEOUT, *, cwd: Path | None = None
) -> Generator[JsonRpcClient]:
    """Start a Codex app-server session and always close the pipes and process."""
    try:
        proc = subprocess.Popen(
            list(cmd),
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as error:
        raise RuntimeError(f"can't run {cmd[0]}: {error}") from error

    rpc: JsonRpcClient | None = None
    try:
        rpc = JsonRpcClient(proc)
        rpc.request(
            1,
            "initialize",
            {
                "clientInfo": {
                    "name": "repoutils",
                    "title": "repoutils codex-usage",
                    "version": _client_version(),
                }
            },
            timeout=timeout,
        )
        rpc.send({"method": "initialized", "params": {}})

        yield rpc
    finally:
        if rpc is not None:
            rpc.close()
        _shutdown_process(proc)


def collect_usage(
    *,
    cmd: Sequence[str] = DEFAULT_CMD,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Query `codex app-server` for account, rate limits, and usage data."""
    output: dict[str, Any] = {
        "ok": False,
        "account": None,
        "rate_limits": None,
        "usage": None,
        "errors": {},
    }
    if not cmd:
        output["errors"]["fatal"] = "codex app-server command cannot be empty"
        return output
    try:
        with app_server(cmd, timeout) as rpc:
            for req_id, key, method in _QUERIES:
                try:
                    # Older Codex servers expect a unit value for this method.
                    params: dict[str, Any] | None = None if method == "account/rateLimits/read" else {}
                    output[key] = rpc.request(req_id, method, params, timeout=timeout)
                except EOFError as error:
                    output["errors"][key] = str(error)
                    break
                except Exception as error:
                    output["errors"][key] = str(error)

        output["ok"] = len(output["errors"]) == 0
    except Exception as error:
        output["errors"]["fatal"] = str(error)
    return output


def _is_number(value: object) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _format_duration_mins(mins: int) -> str:
    if mins >= 1440 and mins % 1440 == 0:
        return f"{mins // 1440}d"
    if mins >= 60 and mins % 60 == 0:
        return f"{mins // 60}h"
    return f"{mins}m"


def _format_timestamp(ts: int | float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d %H:%M UTC")


def _format_window(label: str, window: dict[str, Any]) -> str | None:
    parts: list[str] = []
    used = window.get("usedPercent")
    if _is_number(used):
        parts.append(f"{used}% used")
    resets_at = window.get("resetsAt")
    if _is_number(resets_at):
        try:
            parts.append(f"resets {_format_timestamp(resets_at)}")
        except (OverflowError, OSError, ValueError):
            pass
    if not parts:
        return None
    mins = window.get("windowDurationMins")
    duration = f" ({_format_duration_mins(mins)})" if isinstance(mins, int) and not isinstance(mins, bool) else ""
    return f"{label}{duration}: {', '.join(parts)}"


def _format_account(account_data: dict[str, Any]) -> list[str]:
    nested = account_data.get("account")
    info = nested if isinstance(nested, dict) else account_data
    lines: list[str] = []
    for key, label in (
        ("email", "Email"),
        ("planType", "Plan"),
        ("type", "Type"),
        ("workspaceName", "Workspace"),
    ):
        value = info.get(key)
        if value is not None:
            lines.append(f"  {label}: {value}")
    if not lines:
        return []
    return ["Account:", *lines]


def _format_limit_entry(entry: dict[str, Any], *, indent: str) -> list[str]:
    lines: list[str] = []
    for key, label in (("primary", "Primary"), ("secondary", "Secondary")):
        window = entry.get(key)
        if isinstance(window, dict):
            formatted = _format_window(label, window)
            if formatted is not None:
                lines.append(f"{indent}{formatted}")
    credits = entry.get("credits")
    if isinstance(credits, dict):
        if credits.get("unlimited") is True:
            lines.append(f"{indent}Credits: unlimited")
        elif credits.get("hasCredits") is True:
            balance = credits.get("balance")
            lines.append(f"{indent}Credits: {balance}" if balance is not None else f"{indent}Credits: available")
        else:
            lines.append(f"{indent}Credits: none")
    if entry.get("spendControlReached") is True:
        lines.append(f"{indent}Spend control reached: yes")
    return lines


def _format_rate_limits(rate_limits_data: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    if rate_limits_data.get("ordinaryUsageAllowed") is False:
        lines.append("  Ordinary usage allowed: no")

    by_id = rate_limits_data.get("rateLimitsByLimitId")
    entries: list[tuple[str, list[str]]] = []
    if isinstance(by_id, dict):
        for limit_id, entry in by_id.items():
            if not isinstance(entry, dict):
                continue
            details = _format_limit_entry(entry, indent="  ")
            if details:
                name = entry.get("limitName")
                label = f"{name} ({limit_id})" if isinstance(name, str) and name else str(limit_id)
                entries.append((label, details))

    if not entries:
        primary_limits = rate_limits_data.get("rateLimits")
        if isinstance(primary_limits, dict):
            lines.extend(_format_limit_entry(primary_limits, indent="  "))
    elif len(entries) == 1:
        lines.extend(entries[0][1])
    else:
        for label, details in entries:
            lines.append(f"  {label}:")
            lines.extend(f"  {detail}" for detail in details)

    if not lines:
        return []
    return ["Rate limits:", *lines]


def _format_usage_section(usage_data: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    stats = usage_data.get("summary")
    if isinstance(stats, dict):
        lifetime = stats.get("lifetimeTokens")
        if isinstance(lifetime, int) and not isinstance(lifetime, bool):
            lines.append(f"  Lifetime tokens: {lifetime:,}")
        peak = stats.get("peakDailyTokens")
        if isinstance(peak, int) and not isinstance(peak, bool):
            lines.append(f"  Peak daily tokens: {peak:,}")
        longest_turn = stats.get("longestRunningTurnSec")
        if isinstance(longest_turn, int) and not isinstance(longest_turn, bool):
            lines.append(f"  Longest turn: {longest_turn}s")
        current_streak = stats.get("currentStreakDays")
        longest_streak = stats.get("longestStreakDays")
        if (
            isinstance(current_streak, int)
            and not isinstance(current_streak, bool)
            and isinstance(longest_streak, int)
            and not isinstance(longest_streak, bool)
        ):
            lines.append(f"  Streak: {current_streak}d current, {longest_streak}d longest")

    buckets = usage_data.get("dailyUsageBuckets")
    if isinstance(buckets, list):
        bucket_lines: list[str] = []
        for bucket in buckets[-_MAX_DAILY_BUCKETS:]:
            if not isinstance(bucket, dict):
                continue
            start_date = bucket.get("startDate")
            tokens = bucket.get("tokens")
            if isinstance(start_date, str) and isinstance(tokens, int) and not isinstance(tokens, bool):
                bucket_lines.append(f"    {start_date}: {tokens:,} tokens")
        if bucket_lines:
            lines.append("  Daily usage:")
            lines.extend(bucket_lines)

    if not lines:
        return []
    return ["Usage:", *lines]


def format_usage(data: dict[str, Any]) -> str:
    """Render collected Codex usage data as a concise human-readable summary."""
    sections: list[str] = []
    account = data.get("account")
    if isinstance(account, dict):
        account_lines = _format_account(account)
        if account_lines:
            sections.append("\n".join(account_lines))
    rate_limits = data.get("rate_limits")
    if isinstance(rate_limits, dict):
        rate_limit_lines = _format_rate_limits(rate_limits)
        if rate_limit_lines:
            sections.append("\n".join(rate_limit_lines))
    usage = data.get("usage")
    if isinstance(usage, dict):
        usage_lines = _format_usage_section(usage)
        if usage_lines:
            sections.append("\n".join(usage_lines))
    return "\n\n".join(sections)


def main(
    *,
    json_output: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    cmd: Sequence[str] = DEFAULT_CMD,
) -> int:
    data = collect_usage(cmd=cmd, timeout=timeout)
    if json_output:
        print(json.dumps(data, indent=2))
        return 0 if data["ok"] else 1

    formatted = format_usage(data)
    if formatted:
        print(formatted)
    for key, message in data["errors"].items():
        print(f"repoutils codex-usage: {key}: {message}", file=sys.stderr)
    return 0 if data["ok"] else 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="repoutils codex-usage",
        description=summary(__doc__),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Print the collected Codex usage data as pretty-printed JSON.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help="Per-request timeout in seconds for codex app-server (default: %(default)s).",
    )
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        print("repoutils codex-usage: --timeout must be a positive finite number", file=sys.stderr)
        return 1
    return main(json_output=args.json_output, timeout=args.timeout)
