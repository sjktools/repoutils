"""The project's ``[tool.repoutils]`` table in ``pyproject.toml``.

Every setting has a default, so a project with no table (or no
``pyproject.toml``) still works; command-line options override both.
"""

import base64
import binascii
import glob
import json
import math
import os
import re
import tomllib
import urllib.parse
from pathlib import Path
from typing import Any

from repoutils import github

PYPROJECT = "pyproject.toml"
DEFAULT_COMMENT_PREFIX = "repoutils"
# The optional features a project can list in [tool.repoutils] features:
# pypi-publication for a package published to PyPI, screenshots for a
# project whose CI posts screenshots to its pull requests, downstreams for
# a package that opens bump pull requests in the projects that depend on it,
# and djlint for a project whose Django or Jinja templates djlint lints and formats.
FEATURES = ("pypi-publication", "screenshots", "downstreams", "djlint")
# The features that each feature needs: a downstream bump follows a release
# that Publish makes, and checks its provenance on PyPI.
FEATURE_NEEDS = {"downstreams": "pypi-publication"}
# A feature that isn't listed in features: a project has it when
# [tool.repoutils.github-releases] has a table.
GITHUB_RELEASES = "github-releases"
# A key TOML allows unquoted.
_BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")


class ConfigError(ValueError):
    """``pyproject.toml`` can't be parsed, or ``[tool.repoutils]`` has a setting
    of the wrong type; the message says which."""


def read_pyproject(path: Path) -> dict[str, Any]:
    """The whole of the ``pyproject.toml`` at path, raising ConfigError, which names it, if it can't be parsed."""
    try:
        with path.open("rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from error
    except UnicodeDecodeError as error:
        raise ConfigError(f"{path}: not valid UTF-8") from error


def repo_pyproject(repo: str, token: str, ref: str | None = None) -> str | None:
    """The text of ``pyproject.toml`` on repo's ref (default: its default branch),
    read through GitHub's API, or None if it has none; raising ConfigError, which
    names it, if GitHub doesn't give it as a file or it isn't valid UTF-8."""
    url = f"{github.API_URL}/repos/{repo}/contents/{urllib.parse.quote(PYPROJECT)}"
    if ref is not None:
        url += f"?ref={urllib.parse.quote(ref, safe='')}"
    content = github.get_or_none(url, token)
    if content is None:
        return None
    where = f"{repo}'s {PYPROJECT}"
    encoded = content.get("content") if isinstance(content, dict) else None
    # GitHub gives a file over 1 MB with encoding "none" and empty content.
    if not isinstance(encoded, str) or content.get("encoding") != "base64":
        raise ConfigError(f"{where}: GitHub didn't give its content, as for a file")
    try:
        return base64.b64decode("".join(encoded.split()), validate=True).decode()
    except (UnicodeDecodeError, binascii.Error) as error:
        raise ConfigError(f"{where}: {error}") from error


def load(root: Path = Path()) -> dict[str, Any]:
    """``[tool.repoutils]`` from ``root/pyproject.toml``, or ``{}`` if either is missing."""
    path = root / PYPROJECT
    if not path.is_file():
        return {}
    tool = read_pyproject(path).get("tool", {})
    if not isinstance(tool, dict):
        raise ConfigError(f"{path}: [tool] must be a table")
    table = tool.get("repoutils", {})
    if not isinstance(table, dict):
        raise ConfigError(f"{path}: [tool.repoutils] must be a table")
    return table


def section(name: str, root: Path = Path()) -> dict[str, Any]:
    """``[tool.repoutils.<name>]``, or ``{}`` if it's missing."""
    table = load(root).get(name, {})
    if not isinstance(table, dict):
        raise ConfigError(f"[tool.repoutils.{name}] must be a table")
    return table


def string_list(table: dict[str, Any], key: str, default: list[str], where: str) -> list[str]:
    """``table[key]`` as a list of strings, or ``default`` if it's missing."""
    value = table.get(key, default)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{where} {key} must be a list of strings")
    return list(value)


def expand_globs(patterns: list[str]) -> list[str]:
    """patterns, with each one that has a glob character (``*``, ``?`` or
    ``[``), and isn't itself a file, replaced by the files it matches, sorted.
    ``**`` matches any number of directories, so ``docs/**/*.md`` is every
    Markdown file under ``docs/``, and a pattern that matches nothing, such as
    one for a missing directory, adds nothing. A path that's given more than
    once is kept once."""
    paths: dict[str, None] = {}
    for pattern in patterns:
        if any(c in pattern for c in "*?[") and not Path(pattern).is_file():
            paths.update(dict.fromkeys(sorted(p for p in glob.glob(pattern, recursive=True) if Path(p).is_file())))
        else:
            paths[pattern] = None
    return list(paths)


def number(table: dict[str, Any], key: str, default: float, where: str) -> float:
    """``table[key]`` as a finite number that isn't negative, or ``default`` if it's missing."""
    value = table.get(key, default)
    # TOML has inf and nan, and no rate is ever over either, so they would turn a limit off unseen.
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
        raise ConfigError(f"{where} {key} must be a number, 0 or more")
    return value


def integer(table: dict[str, Any], key: str, default: int, where: str) -> int:
    """``table[key]`` as a whole number that isn't negative, or ``default`` if it's missing."""
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError(f"{where} {key} must be a whole number, 0 or more")
    return value


def boolean(table: dict[str, Any], key: str, default: bool, where: str) -> bool:
    """``table[key]`` as ``true`` or ``false``, or ``default`` if it's missing."""
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{where} {key} must be true or false")
    return value


def optional_number(table: dict[str, Any], key: str, default: float, where: str) -> float | None:
    """As ``number``, but ``None`` if ``table[key]`` is ``false``, which turns the setting off."""
    if table.get(key) is False:
        return None
    try:
        return number(table, key, default, where)
    except ConfigError as error:
        raise ConfigError(f"{error}, or false") from None


def comment_prefix(root: Path = Path()) -> str:
    """The prefix of the hidden markers that find this project's PR comments
    (``comment-prefix``, default ``repoutils``)."""
    value = load(root).get("comment-prefix", DEFAULT_COMMENT_PREFIX)
    if not isinstance(value, str) or not value or "-->" in value:
        raise ConfigError("[tool.repoutils] comment-prefix must be a non-empty string without '-->'")
    return value


def marker(name: str, root: Path = Path()) -> str:
    """The hidden HTML comment that marks this project's ``name`` PR comment,
    e.g. ``<!-- repoutils-patch-coverage -->``."""
    return f"<!-- {comment_prefix(root)}-{name} -->"


def features(root: Path = Path()) -> frozenset[str]:
    """The optional repoutils features the project uses (``features``, default none).

    A name that isn't one of FEATURES is an error, so a typo can't turn a feature off unseen,
    and so is a feature without the one that FEATURE_NEEDS says it needs.
    """
    names = string_list(load(root), "features", [], "[tool.repoutils]")
    unknown = sorted(set(names) - set(FEATURES))
    if unknown:
        raise ConfigError(
            f"[tool.repoutils] features has unknown {', '.join(map(repr, unknown))}"
            f" (known: {', '.join(map(repr, FEATURES))})"
        )
    for name in names:
        needed = FEATURE_NEEDS.get(name)
        if needed is not None and needed not in names:
            raise ConfigError(f"[tool.repoutils] features has {name!r}, which needs {needed!r} too")
    return frozenset(names)


def project_features(root: Path = Path()) -> frozenset[str]:
    """The project's features: those that ``features`` lists, and ``github-releases`` if its table has one."""
    found = features(root)
    return found | {GITHUB_RELEASES} if section(GITHUB_RELEASES, root) else found


def default_branch(root: Path = Path()) -> str:
    """The branch to compare with when there's no PR base (``default-branch``, default ``main``)."""
    value = load(root).get("default-branch", "main")
    if not isinstance(value, str) or not value:
        raise ConfigError("[tool.repoutils] default-branch must be a non-empty string")
    return value


def pull_request_base() -> str | None:
    """The pull request's base branch as ``origin/<branch>``, from ``$GITHUB_BASE_REF``, or None outside one.

    GitHub sets ``GITHUB_BASE_REF`` only for ``pull_request`` and
    ``pull_request_target`` events. Every command that defaults its base
    to the pull request's uses this, so they agree.
    """
    base_ref = os.environ.get("GITHUB_BASE_REF")
    return f"origin/{base_ref}" if base_ref else None


def compare_base(root: Path = Path()) -> str:
    """The ref to compare with: the pull request's base, else ``origin/`` and ``default-branch``."""
    return pull_request_base() or f"origin/{default_branch(root)}"


def toml_string(value: str) -> str:
    """value as a TOML basic string, quoted and escaped, for output to paste into pyproject.toml."""
    # JSON's escapes are all valid TOML, but JSON leaves DEL unescaped, which TOML forbids.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def toml_key(name: str) -> str:
    """name as a TOML key: bare if it can be, else quoted."""
    return name if _BARE_KEY_RE.fullmatch(name) else toml_string(name)


def toml_value(value: bool | int | str | list[str]) -> str:
    """value as TOML."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(map(toml_string, value)) + "]"
    return toml_string(value)
