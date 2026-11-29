"""Initialize the agy-auth microsandbox volume and launch Antigravity.

Creates and seeds the named `agy-auth` microsandbox volume (with settings,
onboarding state, and the host Antigravity OAuth token if available) on first
run, then execs `uvx microsandbox run` with the volume mounted.
"""

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from repoutils.docstrings import summary

MSB_CMD = ["uvx", "microsandbox"]
IMAGE = "sbx/antigravity-image:latest"
VOLUME_NAME = "agy-auth"
GUEST_UID_GID = "uid=1000,gid=1000"
GUEST_HOME_DIR = "/home/agent"
GUEST_AUTH_DIR = f"{GUEST_HOME_DIR}/.gemini/antigravity-cli"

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


def _host_token_path() -> Path:
    return Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"


def volume_exists(name: str) -> bool:
    result = subprocess.run(
        [*MSB_CMD, "volume", "list", "--format=json"],
        capture_output=True,
        text=True,
        check=True,
    )
    entries = json.loads(result.stdout or "[]")
    if not isinstance(entries, list):
        return False
    return any(isinstance(entry, dict) and entry.get("name") == name for entry in entries)


def remove_volume(name: str) -> None:
    result = subprocess.run(
        [*MSB_CMD, "volume", "remove", name],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(
            f"Warning: failed to remove partially created volume {name!r}. "
            f"Remove it with `{' '.join(MSB_CMD)} volume remove {name}` before you retry.",
            file=sys.stderr,
        )


def load_host_token() -> bytes | None:
    raw: bytes | None = None

    if sys.platform == "darwin":
        result = subprocess.run(
            ["security", "find-generic-password", "-s", "gemini", "-a", "antigravity", "-w"],
            capture_output=True,
            text=True,
            check=False,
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
        token_path = _host_token_path()
        if token_path.is_file():
            raw = token_path.read_bytes()

    if not raw:
        return None

    try:
        parsed = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None

    return raw if isinstance(parsed, dict) else None


def _write_temp_file(prefix: str, content: bytes) -> str:
    # mkstemp creates the file with mode 0600.
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=".json")
    with os.fdopen(fd, "wb") as f:
        f.write(content)
    return path


def seed_volume(name: str, token_bytes: bytes | None) -> None:
    subprocess.run([*MSB_CMD, "volume", "create", "--quiet", name], check=True)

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


def build_run_command(args: list[str]) -> list[str]:
    if "--" in args:
        sep = args.index("--")
        msb_args = args[:sep]
        cmd_args = args[sep:]
    else:
        msb_args = args
        cmd_args = []

    return [*MSB_CMD, "run", *_sandbox_options(), *msb_args, IMAGE, *cmd_args]


def build_create_command(name: str, args: list[str]) -> list[str]:
    """Build the command that boots the sandbox ``name`` in the background, idle.

    It has the same environment and mounts as ``build_run_command``, plus ``args``.
    """
    return [*MSB_CMD, "create", "--quiet", "--name", name, *_sandbox_options(), *args, IMAGE]


def _sandbox_options() -> list[str]:
    return [
        "-e",
        "TINI_SUBREAPER=1",
        "--mount-owned",
        f"{GUEST_HOME_DIR}/.gemini:{GUEST_UID_GID}",
        "--mount-named",
        f"{VOLUME_NAME}:{GUEST_AUTH_DIR}:{GUEST_UID_GID}",
    ]


def ensure_volume(name: str = VOLUME_NAME) -> None:
    if not volume_exists(name):
        token = load_host_token()
        if token is not None:
            print(
                f"Initializing named volume {name!r} with host token, settings.json, and onboarding.json...",
                file=sys.stderr,
            )
        else:
            print(
                f"No valid local token found; initializing {name!r} with settings.json and onboarding.json only.",
                file=sys.stderr,
            )
        seed_volume(name, token)


def main(args: list[str]) -> int:
    try:
        ensure_volume(VOLUME_NAME)
        cmd = build_run_command(args)
        os.execvp(cmd[0], cmd)
    except FileNotFoundError as error:
        print(f"repoutils agy-sandbox: can't run {MSB_CMD[0]}: {error}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        if error.stderr:
            sys.stderr.write(error.stderr)
        print(f"repoutils agy-sandbox: command failed with exit code {error.returncode}", file=sys.stderr)
        return error.returncode or 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="repoutils agy-sandbox",
        usage="%(prog)s [-h] [MICROSANDBOX_ARGS ...] [-- CMD_ARGS ...]",
        description=summary(__doc__),
        epilog=(
            "Arguments before -- go to `microsandbox run`, and -- with any later "
            "arguments goes to the container command, unless -h or --help comes before any --."
        ),
    )
    end = argv.index("--") if "--" in argv else len(argv)
    if any(argument in ("-h", "--help") for argument in argv[:end]):
        parser.parse_args(["--help"])
    return main(argv)
