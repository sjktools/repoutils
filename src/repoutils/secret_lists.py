"""The secret names that ``[tool.repoutils.secrets]`` lists, and the ones a
repository has on GitHub, for the secrets command and ``secrets copy``
(repoutils.secret_copy), which the command imports. ``repoutils variables``
shares the table format. Kept apart from the secrets command so that
``secrets copy`` can use them without an import cycle.
Stdlib-only, like every repoutils module."""

import re
import urllib.parse
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repoutils import config, github, secret_levels, workflow_summaries
from repoutils.commands import environments as environments_command

TABLE = "[tool.repoutils.secrets]"
# Secrets per page of the list (GitHub's most).
PER_PAGE = 100
# GitHub's rule for a secret's name: letters, digits and underscores, not
# starting with a digit, nor with GITHUB_ (which it reserves).
_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# The key in TABLE for secrets that workflows use but the repository doesn't hold.
OTHER = "other"
# The key in TABLE for the sub-table of each environment's secrets.
ENVIRONMENTS = "environments"


@dataclass(frozen=True)
class Kind:
    # Its key in TABLE.
    key: str
    # The API path under /repos/{repo}/ that lists them.
    path: str
    # What GitHub calls them.
    title: str


ACTIONS = Kind("actions", "actions/secrets", "Actions")
KINDS = (ACTIONS, Kind("dependabot", "dependabot/secrets", "Dependabot"))


@dataclass(frozen=True)
class Listed:
    """What ``[tool.repoutils.secrets]`` lists."""

    # The names of each kind it lists, by its key (``other`` among them).
    lists: dict[str, list[str]]
    # The names each environment holds, by its name, or None without ``environments``.
    environments: dict[str, list[str]] | None

    def all_names(self) -> list[str]:
        """Every name listed, in any list."""
        return [
            *(name for names in self.lists.values() for name in names),
            *(name for names in (self.environments or {}).values() for name in names),
        ]


def _names(table: dict[str, Any], key: str, where: str, noun: str) -> list[str]:
    """``table[key]``, checked to be a list of distinct secret (or variable, as noun says) names."""
    names = config.string_list(table, key, [], where)
    seen: set[str] = set()
    for name in names:
        where_name = f"{where} {key} {name!r}"
        if not _NAME_RE.fullmatch(name) or name.upper().startswith("GITHUB_"):
            raise config.ConfigError(
                f"{where_name} isn't a valid {noun} name: use letters, digits and underscores, "
                "not starting with a digit or GITHUB_"
            )
        if name.upper() in seen:
            raise config.ConfigError(f"{where_name} is listed twice ({noun} names ignore case)")
        seen.add(name.upper())
    return names


def load_listed(section: str, keys: Iterable[str], noun: str, root: Path = Path()) -> Listed:
    """What ``[tool.repoutils.<section>]`` in ``root/pyproject.toml`` lists: a
    list of names under each of keys it has, and ``environments``. noun is what
    the names are (secret or variable), for errors. `repoutils variables` shares this."""
    table = config.section(section, root)
    name = f"[tool.repoutils.{section}]"
    keys = list(keys)
    unknown = sorted(set(table) - {*keys, ENVIRONMENTS})
    if unknown:
        raise config.ConfigError(f"{name} has unknown setting(s): {', '.join(unknown)}")
    lists = {key: _names(table, key, name, noun) for key in keys if key in table}
    if ENVIRONMENTS not in table:
        return Listed(lists, None)
    where = f"{name[:-1]}.{ENVIRONMENTS}]"
    by_environment = table[ENVIRONMENTS]
    if not isinstance(by_environment, dict):
        raise config.ConfigError(f"{name} {ENVIRONMENTS} must be a table of each environment's {noun}s")
    environments: dict[str, list[str]] = {}
    seen: set[str] = set()
    for environment in by_environment:
        if not environment:
            # GitHub has no such environment, and "" means none to a workflow's environment key.
            raise config.ConfigError(f"{where} has an environment with an empty name")
        if environment.lower() in seen:
            raise config.ConfigError(
                f"{where} {config.toml_key(environment)} is listed twice (environment names ignore case)"
            )
        seen.add(environment.lower())
        environments[environment] = _names(by_environment, environment, where, noun)
    return Listed(lists, environments)


def load(root: Path = Path()) -> Listed:
    """What ``[tool.repoutils.secrets]`` in ``root/pyproject.toml`` lists."""
    return load_listed("secrets", [*(kind.key for kind in KINDS), OTHER], "secret", root)


def load_secrets(root: Path = Path()) -> dict[str, list[str]]:
    """The repository secret names ``root/pyproject.toml`` lists, by kind, for
    each kind it lists; raising config.ConfigError (a ValueError) if they're malformed."""
    return {key: names for key, names in load(root).lists.items() if key != OTHER}


def load_environment_secrets(root: Path = Path()) -> dict[str, list[str]] | None:
    """The secret names ``root/pyproject.toml`` lists for each environment, or
    None if it has no ``environments``; raising config.ConfigError if they're malformed."""
    return load(root).environments


def _secrets(url: str, token: str) -> list[dict[str, Any]]:
    """Every secret the list at url gives, as the API describes it (never its value)."""
    return list(github.paginate(url, token, "secrets", per_page=PER_PAGE))


def _secret_names(url: str, token: str) -> list[str]:
    """The names of every secret the list at url gives."""
    return [secret["name"] for secret in _secrets(url, token)]


def repo_secrets(repo: str, token: str, kind: Kind) -> list[str]:
    """The names of every secret of kind the repository has."""
    return _secret_names(f"{github.API_URL}/repos/{repo}/{kind.path}", token)


def _environment_url(repo: str, environment: str) -> str:
    return f"{github.API_URL}/repos/{repo}/environments/{urllib.parse.quote(environment, safe='')}/secrets"


def environment_secrets(repo: str, token: str, environment: str) -> list[str]:
    """The names of every secret the repository's environment has."""
    return _secret_names(_environment_url(repo, environment), token)


def environment_secret_times(repo: str, token: str) -> dict[str, str]:
    """When each environment secret was last set, by ``ENVIRONMENT/NAME``: a
    secret deleted and set again, or updated, has a new time."""
    return {
        f"{environment}/{secret['name']}": str(secret["updated_at"])
        for environment in repo_environments(repo, token)
        for secret in _secrets(_environment_url(repo, environment), token)
    }


def repo_environments(repo: str, token: str) -> list[str]:
    """The name of every environment the repository has."""
    return [env["name"] for env in environments_command.repo_environments(repo, token)]


def secret_names_input(repo: str, token: str) -> dict[str, str]:
    """The workflow inputs that tell its jobs the secret names set at each level."""
    environments = {name: environment_secrets(repo, token, name) for name in repo_environments(repo, token)}
    names = secret_levels.names_json(repo_secrets(repo, token, ACTIONS), environments)
    return {workflow_summaries.SECRET_NAMES_INPUT: names}
