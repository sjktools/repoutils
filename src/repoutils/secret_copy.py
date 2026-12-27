"""``repoutils secrets copy SOURCE-REPO DEST-REPO``: fill in the secrets that
DEST-REPO's ``[tool.repoutils.secrets]`` lists and DEST-REPO lacks, with the
values that ``secrets export-remote`` exports from SOURCE-REPO. Kept apart from
the secrets command for length.

A secret matches by name and kind only: an Actions secret fills only an Actions
secret, and an environment's secret fills only the secret of the same name in
the environment of the same name. A secret DEST-REPO already has is left alone.
Dependabot secrets are skipped, as ``export-remote`` can't export them, and so
are ``other`` secrets, which no repository holds.
If DEST-REPO lacks an environment it lists secrets for, ``copy`` creates it
before it sets the environment's secrets, with the settings that DEST-REPO's
``[tool.repoutils.environments]`` gives it, if any, as ``environments ensure``
would.

It reads DEST-REPO's ``pyproject.toml`` from its default branch, unless
``--dest-ref`` names another, and SOURCE-REPO's from its default branch, as the
export runs there. Before it exports, it lists the secrets SOURCE-REPO has, so
it knows which the export will hold: those SOURCE-REPO's ``pyproject.toml``
lists and SOURCE-REPO has (an environment's, only if the environment sets it).
If none of them is one DEST-REPO lacks, it exports nothing. ``--dry-run``
never exports, and prints what it would copy.
Values are set with ``gh secret set``, passed on its standard input. They stay
in memory, and are never printed or written to disk.
Stdlib-only, like every repoutils module."""

import argparse
import re
import shutil
import tempfile
import tomllib
import urllib.parse
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from repoutils import config, github, secret_export_remote, secret_lists, workflow_summaries
from repoutils.commands import deploy_keys
from repoutils.commands import environments as environments_command

# A repository as a URL on github.com, or as OWNER/NAME.
_REPOSITORY_RE = re.compile(
    r"(?:https?://(?:www\.)?github\.com/)?(?P<owner>[A-Za-z0-9][A-Za-z0-9-]*)/(?P<name>[A-Za-z0-9._-]+?)(?:\.git)?/?",
    re.IGNORECASE,
)


def repository(text: str) -> str:
    """The OWNER/NAME of a repository's URL on github.com, or of OWNER/NAME itself, for argparse."""
    match = _REPOSITORY_RE.fullmatch(text.strip())
    if match is None or match["name"] in {".", ".."}:
        raise argparse.ArgumentTypeError(
            f"{text!r} isn't a repository's URL, such as https://github.com/OWNER/NAME, or OWNER/NAME"
        )
    return f"{match['owner']}/{match['name']}"


@dataclass(frozen=True)
class Declared:
    """What a repository's ``pyproject.toml`` lists."""

    secrets: secret_lists.Listed
    environments: list[environments_command.Environment]


def load_remote(repo: str, token: str, ref: str | None) -> Declared:
    """What ``pyproject.toml`` on repo's ref (default: its default branch) lists,
    raising config.ConfigError, which names the file, if it's missing or malformed."""
    where = f"{repo}'s {config.PYPROJECT}" + (f" on {ref}" if ref else "")
    text = config.repo_pyproject(repo, token, ref)
    if text is None:
        # GitHub answers 404 for a repository that doesn't exist, or that the token can't see, and for a missing ref.
        if not github.exists(f"{github.API_URL}/repos/{repo}", token):
            raise ValueError(f"{repo} doesn't exist, or the token can't see it")
        if ref and not github.exists(
            f"{github.API_URL}/repos/{repo}/commits/{urllib.parse.quote(ref, safe='')}", token
        ):
            raise ValueError(f"{repo} has no branch, tag or commit {ref}")
        raise config.ConfigError(f"{repo} has no {config.PYPROJECT}" + (f" on {ref}" if ref else ""))
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise config.ConfigError(f"{where}: {error}") from error
    with tempfile.TemporaryDirectory(prefix="repoutils-secrets-copy-") as directory:
        root = Path(directory)
        (root / config.PYPROJECT).write_text(text, encoding="utf-8", newline="")
        try:
            return Declared(secret_lists.load(root), environments_command.load_environments(root))
        except config.ConfigError as error:
            raise config.ConfigError(f"{where}: {error}") from error


@dataclass(frozen=True)
class Secret:
    """A secret DEST-REPO lists: an Actions secret, or an environment's."""

    name: str
    # Its environment, as the table names it, or None for an Actions secret.
    environment: str | None = None

    @property
    def key(self) -> tuple[str, str | None]:
        """What it matches by, as GitHub's names ignore case."""
        return self.name.upper(), None if self.environment is None else self.environment.lower()

    def describe(self) -> str:
        if self.environment is None:
            return f"Actions secret {self.name}"
        return f"Environment {self.environment} secret {self.name}"


def listed_secrets(listed: secret_lists.Listed) -> list[Secret]:
    """Every Actions and environment secret listed, in the table's order."""
    return [
        *(Secret(name) for name in listed.lists.get(secret_lists.ACTIONS.key, [])),
        *(Secret(name, env) for env, names in (listed.environments or {}).items() for name in names),
    ]


@dataclass(frozen=True)
class Existing:
    """The secrets a repository has, of the kinds ``copy`` fills."""

    # Each environment's name on GitHub, by its name in lower case.
    environments: dict[str, str]
    # The key (see Secret.key) of each secret.
    secrets: frozenset[tuple[str, str | None]]


def existing(repo: str, token: str, environments: Iterable[str]) -> Existing:
    """repo's Actions secrets, and the secrets of those of environments it has."""
    names = {name.lower(): name for name in secret_lists.repo_environments(repo, token)}
    keys: set[tuple[str, str | None]] = {
        (name.upper(), None) for name in secret_lists.repo_secrets(repo, token, secret_lists.ACTIONS)
    }
    for environment in {env.lower() for env in environments} & names.keys():
        keys |= {
            (name.upper(), environment) for name in secret_lists.environment_secrets(repo, token, names[environment])
        }
    return Existing(names, frozenset(keys))


def parse_exports(files: Iterable[bytes]) -> dict[tuple[str, str | None], str]:
    """The value of each secret in the decrypted files that ``secrets export``
    writes, by its key (see Secret.key). An error never quotes a file, which holds secrets."""
    values: dict[tuple[str, str | None], str] = {}
    for number, data in enumerate(files, 1):
        try:
            exported = tomllib.loads(data.decode())
        except (UnicodeDecodeError, tomllib.TOMLDecodeError):
            raise RuntimeError(f"exported file {number} isn't TOML, as `secrets export` writes") from None
        tables: list[tuple[str | None, object]] = [(None, exported.get(secret_lists.ACTIONS.key, {}))]
        environments = exported.get(secret_lists.ENVIRONMENTS, {})
        if not isinstance(environments, dict):
            raise RuntimeError(f"exported file {number} has an {secret_lists.ENVIRONMENTS} that isn't a table")
        tables += list(environments.items())
        for environment, table in tables:
            if not isinstance(table, dict) or not all(isinstance(value, str) for value in table.values()):
                raise RuntimeError(f"exported file {number} has a table that isn't of secrets' names and values")
            for name, value in table.items():
                values[str(name).upper(), None if environment is None else str(environment).lower()] = str(value)
    return values


def _environment(declared: Declared, name: str) -> environments_command.Environment:
    """The settings DEST-REPO's ``[tool.repoutils.environments]`` gives the environment, else none."""
    for environment in declared.environments:
        if environment.name.lower() == name.lower():
            return environments_command.Environment(name, environment.settings)
    return environments_command.Environment(name)


def _settings_note(declared: Declared, name: str) -> str:
    if _environment(declared, name).settings:
        return f"with the settings {environments_command.TABLE} gives it"
    return "with GitHub's default settings, as it isn't in " + environments_command.TABLE


def copy(
    source: str,
    dest: str,
    token: str,
    *,
    dest_ref: str | None = None,
    dry_run: bool = False,
    workflow: str = secret_export_remote.DEFAULT_WORKFLOW,
    interval: float = 10,
    timeout: float = 30 * 60,
    identities: list[Path] | None = None,
    age: str = "age",
) -> int:
    """Copy the secrets dest lists and lacks from source's export, or with dry_run, say which it would."""
    if source.lower() == dest.lower():
        raise ValueError(f"SOURCE-REPO and DEST-REPO are both {dest}")
    declared = load_remote(dest, token, dest_ref)
    # The export runs on source's default branch, so its pyproject.toml says what the export holds.
    source_declared = load_remote(source, token, None)
    wanted = listed_secrets(declared.secrets)
    for name in declared.secrets.lists.get("dependabot", []):
        print(f"Dependabot secret {name}: skipped, as `secrets export-remote` can't export Dependabot secrets")
    if not wanted:
        raise config.ConfigError(f"{dest}'s {secret_lists.TABLE} lists no Actions or environment secrets to copy")
    environments = list(declared.secrets.environments or {})
    have = existing(dest, token, environments)
    missing = [secret for secret in wanted if secret.key not in have.secrets]
    if len(missing) < len(wanted):
        print(
            f"{len(wanted) - len(missing)} of the {len(wanted)} secret(s) {dest} lists exist there, "
            "so they're left alone."
        )
    if not missing:
        print(f"{dest} has every secret it lists, so there's nothing to copy.")
        return 0
    unavailable = _unavailable(source, token, source_declared, missing)
    copying = [secret for secret in missing if secret.key not in unavailable]
    for secret in missing:
        if secret.key in unavailable:
            print(f"{secret.describe()}: {'wouldn' if dry_run else 'won'}'t copy, as {unavailable[secret.key]}")
    if dry_run:
        return _report_dry_run(source, dest, declared, have, missing, copying)
    if not copying:
        print(f"{source} has none of the {len(missing)} secret(s) {dest} lacks, so nothing was exported or copied.")
        return 0
    if shutil.which("gh") is None:
        raise ValueError("setting a secret needs gh on PATH")
    if identities is None:
        identities = secret_export_remote.default_identities(Path.home())
    if not identities:
        raise ValueError(
            "found no SSH private key to decrypt the export with (~/.ssh/id_ed25519 or ~/.ssh/id_rsa): "
            "give one with --identity"
        )
    files: list[bytes] = []
    exported = secret_export_remote.export_remote(
        source,
        token,
        workflow=workflow,
        ref=None,
        run_id=None,
        interval=interval,
        timeout=timeout,
        identities=identities,
        age=age,
        inputs=lambda: secret_lists.secret_names_input(source, token),
        secret_times=lambda: secret_lists.environment_secret_times(source, token),
        emit=files.extend,
    )
    values = parse_exports(files)
    # Again, as the export can take minutes, and a secret set meanwhile is left alone too.
    have = existing(dest, token, environments)
    copied = 0
    skipped = len(missing) - len(copying)
    created: set[str] = set()
    for secret in copying:
        if secret.key in have.secrets:
            print(f"{secret.describe()}: set in {dest} while the export ran, so left alone")
            continue
        value = values.get(secret.key)
        if value is None:
            print(f"{secret.describe()}: not copied, as {source}'s export doesn't hold it")
            skipped += 1
            continue
        environment = secret.environment
        if environment is not None:
            environment = have.environments.get(environment.lower(), environment)
            if environment.lower() not in have.environments and environment.lower() not in created:
                if environments_command.ensure(dest, token, [_environment(declared, environment)]):
                    raise RuntimeError(f"couldn't create environment {environment} in {dest}")
                print(f"Environment {environment}: created in {dest}, {_settings_note(declared, environment)}")
                created.add(environment.lower())
        deploy_keys.set_secret(dest, token, deploy_keys.Secret(secret.name, environment), value.encode())
        print(f"{secret.describe()}: copied from {source}")
        copied += 1
    print(
        f"Copied {copied} secret(s) from {source} to {dest}"
        + (f", and created {len(created)} environment(s)" if created else "")
        + (f"; {skipped} secret(s) {dest} lacks weren't copied." if skipped else ".")
    )
    return exported


def _unavailable(
    source: str, token: str, declared: Declared, missing: list[Secret]
) -> dict[tuple[str, str | None], str]:
    """Why source's export can't hold each of missing that it can't, by its key: the
    export holds only the secrets source's pyproject.toml lists and source has
    (an environment's, only if the environment sets it itself)."""
    listed = {secret.key for secret in listed_secrets(declared.secrets)}
    have = existing(source, token, declared.secrets.environments or {})
    reasons: dict[tuple[str, str | None], str] = {}
    for secret in missing:
        if secret.key not in listed:
            reasons[secret.key] = f"{source}'s {secret_lists.TABLE} doesn't list it"
        elif secret.key not in have.secrets:
            where = "" if secret.environment is None else f"'s environment {secret.environment}"
            reasons[secret.key] = f"{source}{where} doesn't have it"
    return reasons


def _report_dry_run(
    source: str,
    dest: str,
    declared: Declared,
    have: Existing,
    missing: list[Secret],
    copying: list[Secret],
) -> int:
    for secret in copying:
        print(f"{secret.describe()}: would copy from {source}")
    creating = sorted(
        {
            secret.environment
            for secret in copying
            if secret.environment and secret.environment.lower() not in have.environments
        },
        key=str.lower,
    )
    for environment in creating:
        print(f"Environment {environment}: would create in {dest}, {_settings_note(declared, environment)}")
    print(
        f"Would copy {len(copying)} of the {len(missing)} secret(s) {dest} lacks from {source}"
        + (f", and create {len(creating)} environment(s)" if creating else "")
        + ". Exported and set nothing, as this is a dry run."
    )
    return 0


# argparse has no public name for the type add_subparsers() returns.
def add_parser(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:  # pyright: ignore[reportPrivateUsage]
    """Add the copy subcommand and its options."""
    parser = subparsers.add_parser(
        "copy",
        help="copy the secrets one repository lacks from another's export",
        description="Set each Actions and environment secret that DEST-REPO's pyproject.toml lists and "
        "DEST-REPO lacks to its value in SOURCE-REPO, which `secrets export-remote` exports and decrypts. "
        "A secret matches by name and kind (Actions, or the same environment) only. "
        "Leaves the secrets DEST-REPO has alone, and skips Dependabot and other secrets. "
        "Creates an environment DEST-REPO lacks before setting its secrets, with the settings "
        "DEST-REPO's [tool.repoutils.environments] gives it, if any. "
        "Sets each value with `gh secret set`, and never prints one. "
        "Uses $GITHUB_TOKEN, defaulting to `gh auth token`, for both repositories. "
        "For SOURCE-REPO it needs what `secrets export-remote` does, and Contents read, "
        "or only the Contents, Secrets, Actions and Environments read permissions with --dry-run. "
        "For DEST-REPO it needs the Contents, Secrets, Actions and Environments read permissions "
        "(all that --dry-run needs), Secrets write to set an Actions secret, "
        "Environments write to set an environment secret, and Administration write to create an environment.",
    )
    parser.add_argument(
        "source", type=repository, metavar="SOURCE-REPO", help="https://github.com/OWNER/NAME or OWNER/NAME"
    )
    parser.add_argument(
        "dest", type=repository, metavar="DEST-REPO", help="https://github.com/OWNER/NAME or OWNER/NAME"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="export and set nothing: print what it would copy and create"
    )
    parser.add_argument(
        "--dest-ref", help="read DEST-REPO's pyproject.toml from this branch (default: its default branch)"
    )
    parser.add_argument(
        "--workflow",
        default=secret_export_remote.DEFAULT_WORKFLOW,
        help=f"SOURCE-REPO's workflow that runs `secrets export` (default: {secret_export_remote.DEFAULT_WORKFLOW})",
    )
    parser.add_argument(
        "--identity",
        action="append",
        type=Path,
        default=[],
        metavar="FILE",
        help="decrypt the export with this SSH private key or age identity file (repeatable; "
        "default: ~/.ssh/id_ed25519 and ~/.ssh/id_rsa, whichever exist)",
    )
    parser.add_argument("--age", default="age", help="the age program to run (default: age)")
    parser.add_argument(
        "--timeout",
        type=workflow_summaries.positive,
        default=30,
        metavar="MINUTES",
        help="give up if the export hasn't finished after this long (default: 30)",
    )
    parser.add_argument(
        "--interval",
        type=workflow_summaries.positive,
        default=10,
        metavar="SECONDS",
        help="how often to check on the export (default: 10)",
    )


def run_args(args: argparse.Namespace) -> int:
    """Run copy as the parsed command line asks."""
    return copy(
        args.source,
        args.dest,
        github.token(),
        dest_ref=args.dest_ref,
        dry_run=args.dry_run,
        workflow=args.workflow,
        interval=args.interval,
        timeout=args.timeout * 60,
        identities=args.identity or None,
        age=args.age,
    )
