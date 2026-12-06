"""A hatchling metadata hook that makes a project's README its long
description, with its relative links pointed at the project's GitHub
repository.

PyPI shows the long description with no repository to resolve a relative link
against, so a link such as ``[AGENTS.md](AGENTS.md)`` that works on GitHub is
broken on PyPI. The hook points each one at the files of the build:

- at the tag of the version (the hook's ``tag-prefix`` option, default ``v``,
  then the version), if the build is of the commit that tag names, with no
  uncommitted changes, as a release's build is.
- at the commit of the build otherwise, as a dev version has no tag. The
  commit must be on GitHub for the links to work, as it is for a build that CI
  publishes.
- at the tag of the version if the project isn't in a Git repository with a
  commit.

A relative link goes to ``https://github.com/<owner>/<repo>/blob/<ref>/<path>``,
and a relative image to ``raw.githubusercontent.com``, as a blob URL serves a
page rather than the image. That covers inline links and images, and
reference definitions (``[name]: path``), which become blob URLs. A leading
``/`` (the repository's root on GitHub) is dropped. The hook leaves alone a
link to a heading in the README (``#...``), which PyPI resolves itself, a link
with a scheme (such as ``https:`` or ``mailto:``), and fenced code blocks.

The README is the project's ``README.md``, and the links are resolved against
the root of the repository, so the project must be at that root. Set
``readme`` in ``[project] dynamic`` and remove ``[project] readme``. The hook's
options are:

- ``repository``: the repository's URL, such as
  ``https://github.com/owner/repo``. By default, the ``Repository`` or
  ``Source`` entry of ``[project.urls]``.
- ``tag-prefix``: the prefix of the version's tag (default ``v``).

A wheel built from an sdist gets the sdist's description, as hatchling reads
it from the sdist's ``PKG-INFO`` and runs no hook for it.

repoutils runs this file by path (``[tool.hatch.metadata.hooks.custom]``), as
building repoutils can't need repoutils. Another project enables it as the
``repoutils-readme`` hook, with a pinned ``repoutils`` in its
``build-system.requires``::

    [tool.hatch.metadata.hooks.repoutils-readme]

Only hatchling imports this module, so repoutils itself still needs nothing
outside the standard library to run.
"""

import re
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType
from typing import Any, override

from hatchling.metadata.plugin.interface import MetadataHookInterface
from hatchling.plugin import hookimpl

PLUGIN_NAME = "repoutils-readme"

# A link target that has a scheme (https:, mailto:), points at a heading (#)
# or names a host (//) stays as it is.
_KEEP = r"(?![a-zA-Z][a-zA-Z0-9+.-]*:|#|//)/?"
_IMAGE = re.compile(r"(!\[[^\]]*\]\(\s*+<?+)" + _KEEP)
# An image's target has been made absolute by the time this runs.
_LINK = re.compile(r"(\]\(\s*+<?+)" + _KEEP)
# Not a footnote's definition ([^1]: text), whose text isn't a link.
_DEFINITION = re.compile(r"^( {0,3}\[(?!\^)[^\]]+\]:[ \t]*+<?+)" + _KEEP)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_GITHUB = re.compile(r"https://github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?")


def _build_info() -> ModuleType:
    """``repoutils.build_info_hook``, loaded from the file beside this one, as
    hatchling runs this file by path to build repoutils itself, where the
    ``repoutils`` package can't be imported."""
    spec = spec_from_file_location("_repoutils_readme_build_info", Path(__file__).with_name("build_info_hook.py"))
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def link_ref(project: Path, version: str, tag_prefix: str = "v") -> str:
    """The tag or commit that the links of a build of the project in that
    directory point at."""
    tag = tag_prefix + version
    info: dict[str, Any] = _build_info().build_info(project, tag_prefix)
    if info["commit"] is None or (info["tag"] == tag and info["distance"] == 0 and not info["dirty"]):
        return tag
    commit: str = info["commit"]
    return commit


def rewrite(text: str, owner: str, repo: str, ref: str) -> str:
    """The Markdown text, with its relative links pointed at that ref of the
    GitHub repository."""
    blob_url = f"https://github.com/{owner}/{repo}/blob/{ref}/"
    raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/"

    def blob(match: re.Match[str]) -> str:
        return match.group(1) + blob_url

    def raw(match: re.Match[str]) -> str:
        return match.group(1) + raw_url

    lines: list[str] = []
    fence: str | None = None
    for line in text.splitlines(keepends=True):
        opening = _FENCE.match(line)
        if fence is not None:
            if opening is not None and opening.group(1)[0] == fence[0] and len(opening.group(1)) >= len(fence):
                fence = None
        elif opening is not None:
            fence = opening.group(1)
        else:
            line = _DEFINITION.sub(blob, _LINK.sub(blob, _IMAGE.sub(raw, line)))
        lines.append(line)
    return "".join(lines)


def _repository(config: dict[str, Any], metadata: dict[str, Any]) -> tuple[str, str]:
    url = config.get("repository")
    if url is None:
        urls: dict[str, Any] = metadata.get("urls") or {}
        url = next((value for key, value in urls.items() if key.lower() in {"repository", "source"}), None)
    match = _GITHUB.fullmatch(url) if isinstance(url, str) else None
    if match is None:
        raise ValueError(
            f"[tool.hatch.metadata.hooks.{PLUGIN_NAME}] repository must be a URL such as https://github.com/owner/repo,"
            " if [project.urls] has no such Repository or Source entry"
        )
    return match.group(1), match.group(2)


class ReadmeHook(MetadataHookInterface):
    PLUGIN_NAME = PLUGIN_NAME

    @override
    def update(self, metadata: dict[str, Any]) -> None:
        name = f"[tool.hatch.metadata.hooks.{self.PLUGIN_NAME}]"
        tag_prefix = self.config.get("tag-prefix", "v")
        if not isinstance(tag_prefix, str):
            raise ValueError(f"{name} tag-prefix must be a string")
        owner, repo = _repository(self.config, metadata)
        root = Path(self.root)
        text = (root / "README.md").read_text(encoding="utf-8")
        metadata["readme"] = {
            "content-type": "text/markdown",
            "text": rewrite(text, owner, repo, link_ref(root, str(metadata["version"]), tag_prefix)),
        }


def get_metadata_hook() -> type[ReadmeHook]:
    """The hook, for hatchling to find when it runs this file by path."""
    return ReadmeHook


@hookimpl
def hatch_register_metadata_hook() -> type[ReadmeHook]:
    """The hook, for hatchling to find through the ``hatch`` entry point."""
    return ReadmeHook
