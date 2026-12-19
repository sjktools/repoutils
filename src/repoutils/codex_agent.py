"""Run a single headless Codex turn on the host."""

import json
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path


def run(repo_dir: Path, prompt: str, *, model: str | None, effort: str, read_only: bool) -> str:
    """Stream progress, keeping only the last message of a successful turn."""
    with tempfile.TemporaryDirectory(prefix="repoutils-codex-") as tmp:
        answer = Path(tmp) / "answer.md"
        cmd = [
            "codex",
            "exec",
            "--json",
            "--ephemeral",
            "--output-last-message",
            str(answer),
            "--sandbox",
            "read-only" if read_only else "workspace-write",
            "-c",
            f'model_reasoning_effort="{effort}"',
        ]
        if not read_only:
            # implement-issue exports the working files without .git.
            cmd.append("--skip-git-repo-check")
        if model:
            cmd.extend(["--model", model])
        # Keep the prompt out of argv and avoid blocking on a full stdin pipe while reading progress.
        with tempfile.TemporaryFile() as source:
            source.write(prompt.encode())
            source.seek(0)
            with subprocess.Popen([*cmd, "-"], cwd=repo_dir, stdin=source, stdout=subprocess.PIPE) as proc:
                assert proc.stdout is not None
                try:
                    _progress(proc.stdout)
                    status = proc.wait()
                except BaseException:
                    proc.kill()
                    raise
        if status:
            raise RuntimeError(f"Codex exited with code {status}.")
        response = answer.read_text(encoding="utf-8") if answer.is_file() else ""
        if not response.strip():
            raise RuntimeError("Codex returned no final message.")
        return response


def _progress(lines: Iterable[bytes]) -> None:
    completed = False
    for line in lines:
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError("Invalid Codex event.")
        kind = event.get("type")
        if kind == "turn.failed":
            raise RuntimeError(f"Codex turn failed: {event.get('error')}")
        if kind == "turn.completed":
            completed = True
        elif kind == "turn.started":
            completed = False
            print("Codex started a turn.", file=sys.stderr)
        elif kind in ("item.started", "item.completed"):
            item = event.get("item")
            if isinstance(item, dict):
                print(f"Codex {kind}: {item.get('type')}", file=sys.stderr)
    if not completed:
        raise RuntimeError("Codex did not complete its turn.")
