"""Which authors' text goes into agy's prompt, for ``plan-issue``, ``implement-issue`` and ``review-pr``.

Only the repository's owner, members and collaborators are trusted, and the bots that
``[tool.repoutils.agy] trusted-bots`` names on the default branch (by default ``github-actions[bot]``,
or the caller's ``default``). A bot can pass on text from anyone, such as a summary of an outside
contributor's pull request, or a dependency's release notes, so only the bots a project names
(or a command's defaults) are trusted."""

import base64
import binascii
import sys
import tomllib
import urllib.error
from collections.abc import Collection, Sequence
from typing import Any
from urllib.parse import quote

from repoutils import config, github

# The author associations whose issues and comments go into the prompt.
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
# The bots whose comments go into the prompt, unless [tool.repoutils.agy] trusted-bots names others.
DEFAULT_TRUSTED_BOTS = ("github-actions[bot]",)


def is_trusted(item: dict[str, Any]) -> bool:
    """Whether an issue, pull request, comment or review's author is an owner, member or collaborator."""
    return item.get("author_association") in TRUSTED_ASSOCIATIONS


def is_bot(item: dict[str, Any]) -> bool:
    """Whether an issue, pull request, comment or review's author is a GitHub bot."""
    return (item.get("user") or {}).get("type") == "Bot"


def login(item: dict[str, Any]) -> str:
    """The login of an issue, pull request, comment or review's author, or ``unknown``."""
    return str((item.get("user") or {}).get("login") or "unknown")


def is_trusted_comment(item: dict[str, Any], trusted_bots: Collection[str] = DEFAULT_TRUSTED_BOTS) -> bool:
    """Whether a comment or review's author is an owner, member or collaborator, or one of ``trusted_bots``."""
    return is_trusted(item) or (is_bot(item) and login(item) in trusted_bots)


def filter_trusted_comments(
    items: Sequence[dict[str, Any]],
    *,
    include_untrusted: bool,
    trusted_bots: Collection[str] = DEFAULT_TRUSTED_BOTS,
    label: str = "comment",
) -> list[dict[str, Any]]:
    """Return all ``items`` when ``include_untrusted`` is true, else only those from
    trusted authors or ``trusted_bots``, printing a warning to stderr for each skipped item."""
    if include_untrusted:
        return list(items)
    trusted: list[dict[str, Any]] = []
    for item in items:
        if is_trusted_comment(item, trusted_bots):
            trusted.append(item)
        else:
            print(f"Warning: skipping {label} by @{login(item)} because the author is untrusted.", file=sys.stderr)
    return trusted


def repo_trusted_bots(
    repo: str,
    token: str,
    *,
    default: Sequence[str] = DEFAULT_TRUSTED_BOTS,
) -> tuple[str, ...]:
    """``[tool.repoutils.agy] trusted-bots`` from ``pyproject.toml`` on ``repo``'s default branch,
    or ``default`` (``DEFAULT_TRUSTED_BOTS``) if the file or setting is missing.

    It reads the default branch, never a pull request's head, so a pull request can't trust a bot itself."""
    url = f"{github.API_URL}/repos/{repo}/contents/{quote(config.PYPROJECT)}"
    try:
        content = github.request("GET", url, token)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        github.close_error(error)
        return tuple(default)
    where = f"{repo}'s {config.PYPROJECT}"
    encoded = content.get("content") if isinstance(content, dict) else None
    # GitHub gives a file over 1 MB with encoding "none" and empty content.
    if not isinstance(encoded, str) or content.get("encoding") != "base64":
        raise config.ConfigError(f"{where}: GitHub didn't give its content, as for a file")
    try:
        pyproject = tomllib.loads(base64.b64decode("".join(encoded.split()), validate=True).decode())
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, binascii.Error) as error:
        raise config.ConfigError(f"{where}: {error}") from error
    table: dict[str, Any] = pyproject
    for name, key in (("[tool]", "tool"), ("[tool.repoutils]", "repoutils"), ("[tool.repoutils.agy]", "agy")):
        value = table.get(key, {})
        if not isinstance(value, dict):
            raise config.ConfigError(f"{where}: {name} must be a table")
        table = value
    return tuple(config.string_list(table, "trusted-bots", list(default), f"{where}: [tool.repoutils.agy]"))


def prompt_comments(
    repo: str,
    number: int,
    issue: dict[str, Any],
    comments: list[dict[str, Any]],
    *,
    include_untrusted: bool,
    verb: str,
    trusted_bots: Collection[str] = DEFAULT_TRUSTED_BOTS,
) -> list[dict[str, Any]]:
    """The comments whose text goes into the prompt: every one with ``include_untrusted``,
    else only those of trusted authors and ``trusted_bots``. Without ``include_untrusted``, raises
    RuntimeError if the issue or pull request's own author isn't trusted, saying that
    --include-untrusted would ``verb`` it anyway."""
    if include_untrusted:
        return comments
    if not is_trusted(issue):
        author = (issue.get("user") or {}).get("login") or "unknown"
        raise RuntimeError(
            f"{repo}#{number} was opened by @{author}, who isn't an owner, member or collaborator "
            f"of the repository (pass --include-untrusted to {verb} it anyway)."
        )
    return filter_trusted_comments(comments, include_untrusted=False, trusted_bots=trusted_bots)
