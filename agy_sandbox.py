#!/usr/bin/env python3
"""Ensure the agy-auth microsandbox volume is initialized and launch Antigravity."""

import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

MSB_CMD = ["uvx", "microsandbox"]
IMAGE = "sbx/antigravity-image:latest"
VOLUME_NAME = "agy-auth"
GUEST_UID_GID = "uid=1000,gid=1000"
GUEST_HOME_DIR = "/home/agent"
GUEST_AUTH_DIR = f"{GUEST_HOME_DIR}/.gemini/antigravity-cli"
HOST_TOKEN_PATH = Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"

INITIAL_SETTINGS: dict[str, Any] = {
    "trustedWorkspaces": [
        GUEST_HOME_DIR,
    ]
}

INITIAL_ONBOARDING: dict[str, Any] = {
    "consumerOnboardingComplete": True,
    "enterpriseOnboardingComplete": False,
    "onboardingComplete": True,
}


def volume_exists(name: str) -> bool:
    result = subprocess.run(
        [*MSB_CMD, "volume", "list", "--format=json"],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(result.stdout or "[]")
    entries = data.get("volumes", []) if isinstance(data, dict) else data
    for entry in entries:
        if isinstance(entry, dict) and entry.get("name") == name:
            return True
        if entry == name:
            return True
    return False


def remove_volume(name: str) -> None:
    for subcmd in ("rm", "delete"):
        result = subprocess.run(
            [*MSB_CMD, "volume", subcmd, name],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return
    print(
        f"Warning: failed to remove partially created volume {name!r}.",
        file=sys.stderr,
    )


def load_host_token() -> bytes | None:
    raw: bytes | None = None

    if sys.platform == "darwin":
        result = subprocess.run(
            ["security", "find-generic-password", "-s", "gemini", "-a", "antigravity", "-w"],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            secret = result.stdout.strip()
            prefix = "go-keyring-base64:"
            if secret.startswith(prefix):
                try:
                    raw = base64.b64decode(secret.removeprefix(prefix))
                except ValueError:
                    return None
            else:
                raw = secret.encode("utf-8")
    else:
        if HOST_TOKEN_PATH.is_file():
            raw = HOST_TOKEN_PATH.read_bytes()

    if not raw:
        return None

    try:
        parsed = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None

    return raw if isinstance(parsed, dict) else None


def _write_temp_file(prefix: str, content: bytes) -> str:
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=".json")
    os.chmod(path, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(content)
    return path


def seed_volume(name: str, token_bytes: bytes | None) -> None:
    subprocess.run([*MSB_CMD, "volume", "create", name], check=True)

    tmp_paths: list[str] = []
    try:
        settings_bytes = (json.dumps(INITIAL_SETTINGS, indent=2) + "\n").encode("utf-8")
        settings_tmp = _write_temp_file("agy-settings-", settings_bytes)
        tmp_paths.append(settings_tmp)

        onboarding_bytes = (json.dumps(INITIAL_ONBOARDING, indent=2) + "\n").encode("utf-8")
        onboarding_tmp = _write_temp_file("agy-onboarding-", onboarding_bytes)
        tmp_paths.append(onboarding_tmp)

        run_cmd = [
            *MSB_CMD,
            "run",
            "--no-tty",
            "--mount-file",
            f"{settings_tmp}:/tmp/agy-settings.json:{GUEST_UID_GID}",
            "--mount-file",
            f"{onboarding_tmp}:/tmp/agy-onboarding.json:{GUEST_UID_GID}",
        ]
        shell_steps = [
            "cp /tmp/agy-settings.json /mnt/agy-auth/settings.json",
            "chmod 600 /mnt/agy-auth/settings.json",
            "mkdir -p /mnt/agy-auth/cache",
            "cp /tmp/agy-onboarding.json /mnt/agy-auth/cache/onboarding.json",
            "chmod 600 /mnt/agy-auth/cache/onboarding.json",
        ]

        if token_bytes is not None:
            token_tmp = _write_temp_file("agy-token-", token_bytes)
            tmp_paths.append(token_tmp)
            run_cmd.extend(["--mount-file", f"{token_tmp}:/tmp/agy-token.json:{GUEST_UID_GID}"])
            shell_steps.extend(
                [
                    "cp /tmp/agy-token.json /mnt/agy-auth/antigravity-oauth-token",
                    "chmod 600 /mnt/agy-auth/antigravity-oauth-token",
                ]
            )

        run_cmd.extend(
            [
                "--mount-named",
                f"{name}:/mnt/agy-auth:{GUEST_UID_GID}",
                "--entrypoint",
                "/bin/sh",
                IMAGE,
                "--",
                "-c",
                " && ".join(shell_steps),
            ]
        )
        subprocess.run(run_cmd, check=True)
    except BaseException:
        remove_volume(name)
        raise
    finally:
        for path in tmp_paths:
            Path(path).unlink(missing_ok=True)


def main() -> int:
    if not volume_exists(VOLUME_NAME):
        token = load_host_token()
        if token is not None:
            print(
                f"Initializing named volume {VOLUME_NAME!r} with host token, settings.json, and onboarding.json...",
                file=sys.stderr,
            )
        else:
            print(
                f"No valid local token found; initializing {VOLUME_NAME!r} with settings.json and onboarding.json only.",
                file=sys.stderr,
            )
        seed_volume(VOLUME_NAME, token)

    args = sys.argv[1:]
    if "--" in args:
        sep = args.index("--")
        msb_args = args[:sep]
        cmd_args = args[sep:]
    else:
        msb_args = args
        cmd_args = []

    cmd = [
        *MSB_CMD,
        "run",
        "-e",
        "TINI_SUBREAPER=1",
        "--mount-owned",
        f"{GUEST_HOME_DIR}/.gemini:{GUEST_UID_GID}",
        "--mount-named",
        f"{VOLUME_NAME}:{GUEST_AUTH_DIR}:{GUEST_UID_GID}",
        *msb_args,
        IMAGE,
        *cmd_args,
    ]
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    raise SystemExit(main())
