"""Run Antigravity's `/usage` command on the host or inside `agy-sandbox`.

In default mode, runs `agy -p /usage` (or `agy-sandbox -- agy -p /usage` with
`--sandbox`, which takes `--microsandbox-version` as `agy-sandbox` does). With
`--json`, passes `--output-format json`, validates that standard output parses
as JSON, and pretty-prints it.
"""

import argparse
import json
import subprocess
import sys
from collections.abc import Sequence

from repoutils.commands import agy_sandbox
from repoutils.docstrings import summary


def build_command(*, sandbox: bool, json_output: bool, msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD) -> list[str]:
    agy_cmd = ["agy", "--output-format", "json", "-p", "/usage"] if json_output else ["agy", "-p", "/usage"]
    if sandbox:
        # JSON mode captures stdout, so run without a PTY, which would merge stderr into it.
        msb_args = ["--no-tty"] if json_output else []
        return agy_sandbox.build_run_command([*msb_args, "--", *agy_cmd], msb_cmd=msb_cmd)
    return agy_cmd


def main(*, sandbox: bool = False, json_output: bool = False, msb_cmd: Sequence[str] = agy_sandbox.MSB_CMD) -> int:
    cmd = build_command(sandbox=sandbox, json_output=json_output, msb_cmd=msb_cmd)
    try:
        if sandbox:
            agy_sandbox.ensure_volume(msb_cmd=msb_cmd)
        if not json_output:
            result = subprocess.run(cmd, check=False)
            return result.returncode
        captured = subprocess.run(cmd, stdout=subprocess.PIPE, text=True, check=False)
    except FileNotFoundError as error:
        print(f"repoutils agy-usage: can't run {cmd[0]}: {error}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        if error.stderr:
            sys.stderr.write(error.stderr)
        print(f"repoutils agy-usage: command failed with exit code {error.returncode}", file=sys.stderr)
        return error.returncode or 1

    if captured.returncode != 0:
        if captured.stdout:
            sys.stderr.write(captured.stdout)
        return captured.returncode

    try:
        data = json.loads(captured.stdout)
    except json.JSONDecodeError as error:
        print(f"repoutils agy-usage: output is not valid JSON: {error}", file=sys.stderr)
        return 1

    print(json.dumps(data, indent=2))
    return 0


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="repoutils agy-usage",
        description=summary(__doc__),
    )
    parser.add_argument(
        "--sandbox",
        action="store_true",
        help="Run `/usage` inside the `agy-sandbox` microsandbox VM instead of on the host.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Request JSON output from `agy`, validate it, and pretty-print it.",
    )
    agy_sandbox.add_microsandbox_version_argument(parser, needs="--sandbox")
    args = parser.parse_args(argv)
    try:
        agy_sandbox.validate_microsandbox_version(args.microsandbox_version, isolate=args.sandbox, needs="--sandbox")
    except ValueError as error:
        print(f"repoutils agy-usage: {error}", file=sys.stderr)
        return 1
    return main(
        sandbox=args.sandbox,
        json_output=args.json_output,
        msb_cmd=agy_sandbox.microsandbox_command(args.microsandbox_version),
    )
