"""Initialize the agy-auth microsandbox volume and launch Antigravity.

Creates and seeds the named `agy-auth` microsandbox volume (with settings,
onboarding state, and the host Antigravity OAuth token if available) on first
run, then execs `uvx microsandbox run` with the volume mounted, and with
`[tool.repoutils.agy] memory` (default 4G) unless given microsandbox's own
`--memory`.

It runs the unpinned `uvx microsandbox` unless `--microsandbox-version` or the
`REPOUTILS_MICROSANDBOX_VERSION` environment variable gives a version, as some
machines can run only an older microsandbox.

With `--project`, it also mounts the current directory, runs the same setup
commands as `plan-issue --isolate` there, and runs the command after `--` (by
default `agy`) with the project's environment on `PATH`, so `-- bash` gives a
shell in the configured VM.
"""

import argparse
import base64
import contextlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from repoutils import config
from repoutils.commands import check_pins
from repoutils.docstrings import summary

MSB_CMD = ["uvx", "microsandbox"]
# A version of microsandbox for every command that runs it, for a machine
# that can run only some versions. It isn't in pyproject.toml, as it depends
# on the machine rather than the project.
MSB_VERSION_ENV_VAR = "REPOUTILS_MICROSANDBOX_VERSION"
IMAGE = "sbx/antigravity-image:latest"
# microsandbox gives a VM 512 MiB by default, too little for agy alongside a
# project's checks, such as mypy and pyright, so its out-of-memory killer can kill agy.
DEFAULT_MEMORY = "4G"
VOLUME_NAME = "agy-auth"
GUEST_UID_GID = "uid=1000,gid=1000"
GUEST_HOME_DIR = "/home/agent"
GUEST_AUTH_DIR = f"{GUEST_HOME_DIR}/.gemini/antigravity-cli"
GUEST_REPO_DIR = f"{GUEST_HOME_DIR}/repo"
GUEST_VENV_DIR = f"{GUEST_HOME_DIR}/.venv"
# Where `uv tool install` puts executables, such as the setup commands' just and uv.
GUEST_TOOL_BIN_DIR = f"{GUEST_HOME_DIR}/.local/bin"
# Set for the setup commands and the command after them, so `uv sync` installs the
# project's environment outside the mounted repository, and its tools, then the
# installed just and uv, come before the image's on PATH.
GUEST_ENV_EXPORT = (
    f'export UV_PROJECT_ENVIRONMENT={GUEST_VENV_DIR} PATH="{GUEST_VENV_DIR}/bin:{GUEST_TOOL_BIN_DIR}:$PATH"'
)

# The guest gets this variable as a placeholder, which microsandbox swaps for
# the host's token only in the headers of requests to api.github.com. Not
# github.com, so Git can't push over HTTPS with it, and a placeholder sent
# anywhere else is blocked and logged.
GUEST_GITHUB_TOKEN_VAR = "GH_TOKEN"
GITHUB_TOKEN_OPTIONS = [
    "--secret",
    f"{GUEST_GITHUB_TOKEN_VAR}@api.github.com",
    "--secret-violation-action",
    "block-and-log",
]
# The gh release that the default setup installs when the image has no gh, checked
# against the release's own checksums file.
GH_VERSION = "2.89.0"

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


def volume_exists(name: str, *, msb_cmd: Sequence[str] = MSB_CMD) -> bool:
    result = subprocess.run(
        [*msb_cmd, "volume", "list", "--format=json"],
        capture_output=True,
        text=True,
        check=True,
    )
    entries = json.loads(result.stdout or "[]")
    if not isinstance(entries, list):
        return False
    return any(isinstance(entry, dict) and entry.get("name") == name for entry in entries)


def remove_volume(name: str, *, msb_cmd: Sequence[str] = MSB_CMD) -> None:
    result = subprocess.run(
        [*msb_cmd, "volume", "remove", name],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(
            f"Warning: failed to remove partially created volume {name!r}. "
            f"Remove it with `{shlex.join([*msb_cmd, 'volume', 'remove', name])}` before you retry.",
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


def seed_volume(name: str, token_bytes: bytes | None, *, msb_cmd: Sequence[str] = MSB_CMD) -> None:
    subprocess.run([*msb_cmd, "volume", "create", "--quiet", name], check=True)

    tmp_paths: list[str] = []
    try:
        settings_bytes = (json.dumps(INITIAL_SETTINGS, indent=2) + "\n").encode("utf-8")
        settings_tmp = _write_temp_file("agy-settings-", settings_bytes)
        tmp_paths.append(settings_tmp)

        onboarding_bytes = (json.dumps(INITIAL_ONBOARDING, indent=2) + "\n").encode("utf-8")
        onboarding_tmp = _write_temp_file("agy-onboarding-", onboarding_bytes)
        tmp_paths.append(onboarding_tmp)

        run_cmd = [
            *msb_cmd,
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
        remove_volume(name, msb_cmd=msb_cmd)
        raise
    finally:
        for path in tmp_paths:
            Path(path).unlink(missing_ok=True)


def build_run_command(args: list[str], *, msb_cmd: Sequence[str] = MSB_CMD) -> list[str]:
    if "--" in args:
        sep = args.index("--")
        msb_args = args[:sep]
        cmd_args = args[sep:]
    else:
        msb_args = args
        cmd_args = []

    return [*msb_cmd, "run", *_sandbox_options(), *msb_args, IMAGE, *cmd_args]


def build_create_command(name: str, args: list[str], *, msb_cmd: Sequence[str] = MSB_CMD) -> list[str]:
    """Build the command that boots the sandbox ``name`` in the background, idle.

    It has the same environment and mounts as ``build_run_command``, plus ``args``.
    """
    return [*msb_cmd, "create", "--quiet", "--name", name, *_sandbox_options(), *args, IMAGE]


def _sandbox_options() -> list[str]:
    return [
        "-e",
        "TINI_SUBREAPER=1",
        "--mount-owned",
        f"{GUEST_HOME_DIR}/.gemini:{GUEST_UID_GID}",
        "--mount-named",
        f"{VOLUME_NAME}:{GUEST_AUTH_DIR}:{GUEST_UID_GID}",
    ]


def _has_dev_group(repo_dir: Path) -> bool:
    try:
        pyproject = config.read_pyproject(repo_dir / config.PYPROJECT)
    except (OSError, config.ConfigError):
        return False
    groups = pyproject.get("dependency-groups")
    return isinstance(groups, dict) and "dev" in groups


def install_gh_step(version: str = GH_VERSION, bin_dir: str = GUEST_TOOL_BIN_DIR) -> str:
    """The setup command that installs gh ``version`` into ``bin_dir``
    unless the image has gh, checked against the release's checksums file."""
    release = f"https://github.com/cli/cli/releases/download/v{version}"
    target = shlex.quote(bin_dir)
    # Joined with &&, as a caller such as project_command runs it in a list, where sh ignores set -e.
    return (
        "command -v gh >/dev/null 2>&1 || ("
        'case "$(uname -m)" in x86_64) arch=amd64;; aarch64|arm64) arch=arm64;; '
        '*) echo "No gh release for $(uname -m)" >&2; exit 1;; esac && '
        f'name="gh_{version}_linux_$arch" && dir="$(mktemp -d)" && cd "$dir" && '
        f'curl -fsSLO "{release}/$name.tar.gz" && curl -fsSLO "{release}/gh_{version}_checksums.txt" && '
        f'grep " $name.tar.gz$" gh_{version}_checksums.txt | sha256sum -c - && '
        f'tar -xzf "$name.tar.gz" && mkdir -p {target} && cp "$name/bin/gh" {target}/gh && '
        'cd / && rm -rf "$dir")'
    )


def default_setup(repo_dir: Path) -> list[str]:
    """The default setup commands for ``repo_dir`` in the microsandbox VM:
    gh, unless the image has it, and
    ``just`` at the ``justfile``'s minimum version (else latest), plus, if
    ``uv.lock`` and ``pyproject.toml`` are present, uv at ``[tool.uv]
    required-version``'s minimum (if it has one, as the image's uv may be older)
    and ``uv sync --locked`` (with ``--group dev`` when defined)."""
    just_version = check_pins.just_minimum(repo_dir)
    just_pkg = f"rust-just=={just_version}" if just_version else "rust-just"
    steps = [install_gh_step(), f"uv tool install {shlex.quote(just_pkg)}"]
    if (repo_dir / "uv.lock").is_file() and (repo_dir / config.PYPROJECT).is_file():
        with contextlib.suppress(config.ConfigError):
            steps.append(f"uv tool install {shlex.quote(f'uv=={check_pins.uv_minimum(repo_dir)}')}")
        steps.append("uv sync --locked --group dev" if _has_dev_group(repo_dir) else "uv sync --locked")
    return steps


def add_microsandbox_version_argument(parser: argparse.ArgumentParser, *, needs: str | None = "--isolate") -> None:
    """Add --microsandbox-version, which ``microsandbox_command`` reads. ``needs``
    is the option that runs the command in the microsandbox VM, if it has one."""
    with_needs = f" with {needs}" if needs else ""
    parser.add_argument(
        "--microsandbox-version",
        metavar="VERSION",
        help=f"Run this version of microsandbox{with_needs}, such as 0.7.14 "
        f"(default: ${MSB_VERSION_ENV_VAR}, else the latest)",
    )


def validate_microsandbox_version(version: str | None, *, isolate: bool = True, needs: str = "--isolate") -> None:
    """Reject an empty --microsandbox-version ``version``, or one without
    ``needs``, the option that runs the command in the microsandbox VM (which
    ``isolate`` says was given), before any network or clone work."""
    if version is not None and not isolate:
        raise ValueError(f"--microsandbox-version needs {needs}, as only the microsandbox VM uses it.")
    if version is not None and not version.strip():
        raise ValueError("--microsandbox-version must not be empty.")


def microsandbox_command(given: str | None) -> list[str]:
    """The command that runs microsandbox: ``uvx microsandbox==<version>`` for
    the version ``given`` (from --microsandbox-version), else the one that
    MSB_VERSION_ENV_VAR gives, else the unpinned MSB_CMD. An empty or blank
    environment variable counts as unset. uv checks the version's format."""
    version = (given if given is not None else os.environ.get(MSB_VERSION_ENV_VAR, "")).strip()
    return [*MSB_CMD[:-1], f"{MSB_CMD[-1]}=={version}"] if version else list(MSB_CMD)


def add_memory_argument(parser: argparse.ArgumentParser) -> None:
    """Add --memory, which ``memory`` reads, for a command that runs agy in the VM with --isolate."""
    parser.add_argument(
        "--memory",
        metavar="SIZE",
        help="Memory for the microsandbox VM with --isolate, such as 8G or 2048M "
        f"(default: [tool.repoutils.agy] memory, else {DEFAULT_MEMORY})",
    )


def validate_memory_args(args: argparse.Namespace) -> None:
    """Reject --memory without --isolate, or an empty one, before any network or clone work."""
    if args.memory is not None and not args.isolate:
        raise ValueError("--memory needs --isolate, as only the microsandbox VM takes it.")
    if args.memory is not None and not args.memory.strip():
        raise ValueError("--memory must not be empty.")


def memory(given: str | None, repo_dir: Path = Path()) -> str:
    """The VM's memory size: ``given`` (from --memory), else ``repo_dir``'s
    ``[tool.repoutils.agy] memory``, else DEFAULT_MEMORY. microsandbox checks its format."""
    if given is not None:
        return given.strip()
    value = config.section("agy", repo_dir).get("memory", DEFAULT_MEMORY)
    if not isinstance(value, str) or not value.strip():
        raise config.ConfigError('[tool.repoutils.agy] memory must be a size, such as "8G"')
    return value.strip()


def memory_option(size: str) -> str:
    """The ``microsandbox`` option that gives the VM ``size`` of memory, in one
    argument, so a size starting with ``-`` can't read as another option."""
    return f"--memory={size}"


def _names_memory(msb_args: Sequence[str]) -> bool:
    """Whether ``msb_args`` give microsandbox's own -m or --memory."""
    return any(arg == "--memory" or arg.startswith(("-m", "--memory=")) for arg in msb_args)


def has_synced_env(setup: Sequence[str]) -> bool:
    """Whether ``setup`` runs ``uv sync`` to install the project's environment."""
    return any(re.search(r"\buv\s+sync\b", step) for step in setup)


def add_setup_arguments(parser: argparse.ArgumentParser, *, needs: str = "--isolate") -> None:
    """Add --setup and --no-setup, which setup_steps reads. ``needs`` is the
    option that runs the command in the microsandbox VM."""
    parser.add_argument(
        "--setup",
        action="append",
        metavar="COMMAND",
        help="A shell command to run in the microsandbox VM before agy, with "
        f"{needs}; repeat for more "
        "(default: [tool.repoutils.agy] setup, else gh if the image lacks it, pinned rust-just and uv sync --locked)",
    )
    parser.add_argument("--no-setup", action="store_true", help="Run no setup commands before agy")


def validate_setup_args(args: argparse.Namespace, *, needs: str = "--isolate") -> None:
    """Reject invalid --setup / --no-setup combinations before any network or clone work.
    ``args.isolate`` says whether ``needs``, the option that runs the command in
    the microsandbox VM, was given."""
    if (args.setup is not None or args.no_setup) and not args.isolate:
        raise ValueError(f"--setup and --no-setup need {needs}, as setup commands run only in the microsandbox VM.")
    if args.setup is not None and args.no_setup:
        raise ValueError("--setup cannot be combined with --no-setup.")


def setup_steps(args: argparse.Namespace, repo_dir: Path = Path(), *, needs: str = "--isolate") -> list[str]:
    """The setup commands that --setup and --no-setup give, else ``repo_dir``'s
    ``[tool.repoutils.agy] setup``, else ``default_setup(repo_dir)``, and none
    without ``needs`` (``args.isolate``), as they run only in the VM. Raises
    ValueError if either option is given without ``needs``."""
    validate_setup_args(args, needs=needs)
    if args.no_setup or not args.isolate:
        return []
    if args.setup is not None:
        return list(args.setup)
    section = config.section("agy", repo_dir)
    if "setup" in section:
        return config.string_list(section, "setup", [], "[tool.repoutils.agy]")
    return default_setup(repo_dir)


def ensure_volume(name: str = VOLUME_NAME, *, msb_cmd: Sequence[str] = MSB_CMD) -> None:
    if not volume_exists(name, msb_cmd=msb_cmd):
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
        seed_volume(name, token, msb_cmd=msb_cmd)


def project_command(command: Sequence[str], setup: Sequence[str]) -> list[str]:
    """The arguments that ``--project`` adds to ``microsandbox run``: mount the
    current directory at GUEST_REPO_DIR, then, there, run each ``setup`` command
    and then ``command`` (default ``agy``), with GUEST_ENV_EXPORT's environment.
    A failing setup command stops the rest."""
    mount = f"{Path.cwd().resolve()}:{GUEST_REPO_DIR}:{GUEST_UID_GID}"
    lines = [f"cd {GUEST_REPO_DIR}", GUEST_ENV_EXPORT]
    for step in setup:
        lines.append(f"printf 'Running setup command: %s\\n' {shlex.quote(step)} >&2")
        lines.append(f"( {step}\n) || exit")
    lines.append('exec "$@"')
    return ["--mount-dir", mount, "--", "sh", "-c", "\n".join(lines), "_", *(command or ["agy"])]


def main(args: list[str], *, setup: Sequence[str] | None = None, msb_cmd: Sequence[str] = MSB_CMD) -> int:
    """Run ``microsandbox run`` with ``args``, using ``msb_cmd`` to run microsandbox.
    With ``setup``, as ``--project`` gives, run the command after ``--`` in the
    project with those setup commands."""
    if setup is not None:
        end = args.index("--") if "--" in args else len(args)
        args = [*args[:end], *project_command(args[end + 1 :], setup)]
    try:
        ensure_volume(VOLUME_NAME, msb_cmd=msb_cmd)
        cmd = build_run_command(args, msb_cmd=msb_cmd)
        os.execvp(cmd[0], cmd)
    except FileNotFoundError as error:
        print(f"repoutils agy-sandbox: can't run {msb_cmd[0]}: {error}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        if error.stderr:
            sys.stderr.write(error.stderr)
        print(f"repoutils agy-sandbox: command failed with exit code {error.returncode}", file=sys.stderr)
        return error.returncode or 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="repoutils agy-sandbox",
        allow_abbrev=False,
        usage=(
            "%(prog)s [-h] [--project] [--setup COMMAND] [--no-setup] [--microsandbox-version VERSION] "
            "[MICROSANDBOX_ARGS ...] [-- CMD_ARGS ...]"
        ),
        description=summary(__doc__),
        epilog=(
            "Arguments before -- that aren't this command's own options go to `microsandbox run`, "
            "and -- with any later arguments goes to the container command, unless -h or --help "
            "comes before any --."
        ),
    )
    parser.add_argument(
        "--project",
        dest="isolate",
        action="store_true",
        help=f"Mount the current directory at {GUEST_REPO_DIR}, run the setup commands there, then run the "
        "command after -- (default: agy) there, with the project's environment on PATH",
    )
    add_setup_arguments(parser, needs="--project")
    add_microsandbox_version_argument(parser, needs=None)
    end = argv.index("--") if "--" in argv else len(argv)
    if any(argument in ("-h", "--help") for argument in argv[:end]):
        parser.parse_args(["--help"])
    # The options that aren't agy-sandbox's own go to `microsandbox run`.
    args, msb_args = parser.parse_known_args(argv[:end])
    try:
        setup = setup_steps(args, needs="--project")
        validate_microsandbox_version(args.microsandbox_version)
        if not _names_memory(msb_args):
            msb_args = [memory_option(memory(None)), *msb_args]
    except (ValueError, config.ConfigError) as error:
        print(f"repoutils agy-sandbox: {error}", file=sys.stderr)
        return 1
    return main(
        [*msb_args, *argv[end:]],
        setup=setup if args.isolate else None,
        msb_cmd=microsandbox_command(args.microsandbox_version),
    )
