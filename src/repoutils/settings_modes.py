"""The ``check``, ``ensure`` and ``dump`` subcommands, and their shared
options, of the commands that manage a repository's GitHub settings, so that
their help reads the same in each. Stdlib-only, like every repoutils command."""

import argparse
import os
from collections.abc import Sequence
from dataclasses import dataclass

CHECK_HELP = "fail if ensure would change anything"


@dataclass(frozen=True)
class Modes:
    subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]"  # pyright: ignore[reportPrivateUsage]
    check: argparse.ArgumentParser
    ensure: argparse.ArgumentParser | None
    dump: argparse.ArgumentParser


def _sentence(text: str) -> str:
    return f"{text[0].upper()}{text[1:]}."


def add_modes(
    parser: argparse.ArgumentParser,
    *,
    ensure: str | None,
    dump: str,
    dump_description: str,
    exit_zero_when: str,
    check: str = CHECK_HELP,
    check_description: str | None = None,
    ensure_description: str | None = None,
    fail_on_unexpected: str | None = None,
    others: Sequence[str] = (),
) -> Modes:
    """Add the check, ensure (unless ensure, its help, is None) and dump
    subcommands to parser, each with --repo, and check with --exit-zero
    (whose help says it exits 0 even if exit_zero_when) and, if its help is
    given, --fail-on-unexpected. A description defaults to its help as a
    sentence. others names the subcommands the caller adds after these, for
    the usage line."""
    names = ["check", *(["ensure"] if ensure is not None else []), "dump", *others]
    subparsers = parser.add_subparsers(dest="mode", required=True, metavar=f"{{{','.join(names)}}}")
    check_parser = subparsers.add_parser("check", help=check, description=check_description or _sentence(check))
    ensure_parser = None
    if ensure is not None:
        ensure_parser = subparsers.add_parser(
            "ensure", help=ensure, description=ensure_description or _sentence(ensure)
        )
    dump_parser = subparsers.add_parser("dump", help=dump, description=dump_description)
    for sub in (check_parser, ensure_parser, dump_parser):
        if sub is not None:
            sub.add_argument(
                "--repo",
                default=os.environ.get("GITHUB_REPOSITORY"),
                help="owner/name (default: $GITHUB_REPOSITORY, else gh's current repo)",
            )
    check_parser.add_argument(
        "--exit-zero",
        action="store_true",
        help=f"exit 0 even if {exit_zero_when} (still exit 1 on an error, unlike `|| true`)",
    )
    if fail_on_unexpected is not None:
        check_parser.add_argument("--fail-on-unexpected", action="store_true", help=fail_on_unexpected)
    return Modes(subparsers, check_parser, ensure_parser, dump_parser)
