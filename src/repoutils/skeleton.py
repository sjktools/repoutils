"""The files of a new project that uses repoutils, which ``repoutils create`` writes.

The files come from the templates in ``templates/``, which have a ``.tmpl``
suffix so that this repository's own checks don't read them as Markdown, YAML
or Python. A template's lines between ``# @if <flag>`` (or ``# @if !<flag>``)
and ``# @endif`` stay only if the project has the flag (or lacks it). The flags
are the project's features, its kind (``app``, ``library`` or ``django``),
``app`` for a Django project too, ``author`` if it has one, and ``private``
if its repository will be private. ``@name@``
stands for a value, such as ``@module@`` for the import name, and a line that
is only a value that is empty is dropped. A ``uses: <action>@@ref@`` line in
a workflow gets the ref: for repoutils' own actions, the ref of the repoutils
that the project depends on, and for any other action, the ref that repoutils' own workflows use, which Dependabot
keeps current.

The justfile isn't a template: it's the standard recipes of
``justfile_standard`` for the project's features.

The versions of uv and just, Python's latest version, the dev group's
minimums and the other actions' refs all come from repoutils' own files: its
``pyproject.toml``, ``justfile`` and workflows. A build has copies of them in
``_repo/`` (see ``[tool.hatch.build.targets.wheel.force-include]``), and a
source checkout reads them where they are. So a new project starts with the
pins of the repoutils that made it, which Bump uv, Bump just and Dependabot
keep current in repoutils.
"""

import html
import keyword
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

from repoutils import config, justfile_standard, text_files, workflows_standard
from repoutils.commands import check_pins
from repoutils.commands.requirements_min_versions import normalize_package_name
from repoutils.downstream_pins import TEST_INDEX, TEST_INDEX_URL

PYPI_PUBLICATION = workflows_standard.PYPI_PUBLICATION
SCREENSHOTS = workflows_standard.SCREENSHOTS
DJLINT = "djlint"
# The features a new project can have.
FEATURES = (PYPI_PUBLICATION, SCREENSHOTS, DJLINT)
APP = "app"
LIBRARY = "library"
# A Django project, which is an app too. It's a kind rather than a
# `[tool.repoutils] features` value, as no check needs to know a project uses Django.
DJANGO = "django"
KINDS = (APP, LIBRARY, DJANGO)
# The flag of a project whose repository will be private.
PRIVATE = "private"
# The features a Django project has, as well as being an app.
DJANGO_FEATURES = frozenset({SCREENSHOTS, DJLINT})
# A Django project's runtime dependencies, and the dev group's packages for
# Django. Each starts at `>=0`, which `just requirements-fix` moves to the
# version the first lock locks.
DJANGO_DEPENDENCIES = ("django", "django-ninja", "django-stubs-ext", "gunicorn", "pyjwt", "whitenoise")
DJANGO_DEV_PACKAGES = ("django-stubs", "pytest-django")
# The check recipe's dependency a Django project leaves out: pyright doesn't
# understand Django's model and manager types the way django-stubs' mypy plugin does.
DJANGO_OMIT_DEPENDENCIES = {"check": frozenset({"pyright"})}
LICENSES = ("MIT-0", "MIT", "Apache-2.0", "BSD-3-Clause")
DEFAULT_LICENSE = "MIT-0"
# A description that the prose checks accept, until the project has its own.
# Where a new project can get repoutils from (see RepoutilsSource).
SOURCES = ("pypi", "testpypi", "git", "path")
DESCRIPTION = "Replace this sentence with a one-line description of the project."

REPOSITORY = workflows_standard.REPOSITORY
REPOSITORY_URL = f"https://github.com/{REPOSITORY}"
ACTIONS = f"{REPOSITORY}/.github/actions/"
# The packages of repoutils' own dev group that a new project's dev group has too.
DEV_PACKAGES = (
    "coverage",
    "diff-cover",
    "jactionlint",
    "mypy",
    "pylint",
    "pyright",
    "pytest",
    "pytest-cov",
    "ruff",
)
# Where the screenshots recipe's placeholder script is.
SCREENSHOTS_SCRIPT = "scripts/screenshots.py"
# The recipes whose standard text a new project changes. The screenshots
# recipe runs the placeholder script, and smoke and check-release don't ask for
# `--version-line`, as the new project's command (if it has one) has no
# `--version` that prints its commit.
RECIPE_TEXTS = {
    "screenshots": f"""\
# CI's take-screenshots action runs this with the commit the screenshots are
# of in SCREENSHOTS_COMMIT_ID, which {SCREENSHOTS_SCRIPT} reads.
# Take the screenshots that `screenshots-post` posts, into the screenshots directory
screenshots:
    uv run --group screenshots python {SCREENSHOTS_SCRIPT}
""",
    "smoke": """\
# Install the wheel `just build` built into a fresh environment and check that it records this checkout's commit
smoke:
    {{ repoutils }} check-install --wheel dist
""",
    "check-release": """\
# Retries while the index catches up with a new upload.
# Check that a released version installs from PyPI (or the index given)
[positional-arguments]
check-release version index="https://pypi.org/simple/":
    {{ repoutils }} check-install --version "$1" --index "$2"
""",
}
# A Django project's own files, by their path in the project (with `module`
# for the import name) and in templates/django/.
DJANGO_FILES = (
    "manage.py",
    "src/module/settings.py",
    "src/module/urls.py",
    "src/module/wsgi.py",
    "src/module/api.py",
    "src/module/core/__init__.py",
    "src/module/core/apps.py",
    "src/module/core/views.py",
    "src/module/core/templates/core/index.html",
    "tests/conftest.py",
    "tests/test_django.py",
)
# The file that CLAUDE.md links to, and where write() copies it instead if it can't make the link.
AGENTS_MD = "AGENTS.md"
CLAUDE_MD = "CLAUDE.md"

_TEMPLATES = files("repoutils") / "templates"
_NAME_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
_DIRECTIVE_RE = re.compile(r"^\s*# @(?:if (?P<negate>!?)(?P<flag>[a-z-]+)|(?P<end>endif))\s*$")
_VALUE_RE = re.compile(r"@(?P<key>[a-z][a-z-]*)@")
_REF_RE = re.compile(r"(?P<head>uses:\s*)(?P<action>[^@\s]+)@@ref@")
# A remote action, as repoutils' own workflows use it, and the ref they give it.
_USES_RE = re.compile(r"^\s*(?:-\s+)?uses:\s*(?P<action>[A-Za-z0-9][^@\s]*)@(?P<ref>\S+)\s*$", re.MULTILINE)
_MATRIX_RE = re.compile(r"^\s*python-version:\s*\[(?P<versions>[^\]]*)\]", re.MULTILINE)
_REQUIRES_RE = re.compile(r"^>=\s*3\.(?P<minor>\d+)$")


@dataclass(frozen=True)
class RepoutilsSource:
    """Where the new project gets repoutils from, and the ref of its actions.

    ``kind`` is ``pypi`` for a release, ``testpypi`` for a dev build on
    TestPyPI, ``git`` for a build of a commit, or ``path`` for a checkout.
    A release's actions are at its ``v<version>`` tag, and anything else's at
    ``commit``, as it has no tag.
    """

    kind: str
    version: str
    commit: str | None = None
    path: Path | None = None

    def __post_init__(self) -> None:
        if self.kind not in SOURCES:
            raise ValueError(f"repoutils source {self.kind!r} isn't one of {', '.join(SOURCES)}")
        if self.kind != "pypi" and not (self.commit and re.fullmatch(r"[0-9a-f]{40}", self.commit)):
            raise ValueError(f"a {self.kind} source of repoutils needs the full commit its actions are at")
        if self.kind == "path" and self.path is None:
            raise ValueError("a path source of repoutils needs its path")

    @property
    def actions_ref(self) -> str:
        return f"v{self.version}" if self.kind == "pypi" else str(self.commit)

    @property
    def requirement(self) -> str:
        return f"repoutils>={self.version}"

    @property
    def build_requirement(self) -> str:
        return f"repoutils=={self.version}"

    def uv_sources(self) -> str:
        """The TOML that tells uv where to get repoutils, if not from PyPI."""
        if self.kind == "testpypi":
            return (
                f'[[tool.uv.index]]\nname = "{TEST_INDEX}"\nurl = "{TEST_INDEX_URL}"\nexplicit = true\n'
                f'\n[tool.uv.sources]\nrepoutils = {{ index = "{TEST_INDEX}" }}\n'
            )
        if self.kind == "git":
            return f'[tool.uv.sources]\nrepoutils = {{ git = "{REPOSITORY_URL}", rev = "{self.commit}" }}\n'
        if self.kind == "path":
            path = Path(str(self.path)).as_posix()
            return f"[tool.uv.sources]\nrepoutils = {{ path = {config.toml_string(path)} }}\n"
        return ""


@dataclass(frozen=True)
class Pins:
    """What a new project takes from repoutils' own files."""

    uv: str
    just: str
    # Python's oldest version that repoutils supports, and its latest, as minor versions of 3.
    oldest_python: int
    latest_python: int
    # Each remote action that repoutils' own workflows use, but its own, and the ref they give it.
    actions: dict[str, str]
    # The requirements of the dev group, with repoutils' own minimums.
    dev: tuple[str, ...]


def repoutils_files() -> Path:
    """Where repoutils' own pyproject.toml, justfile and workflows are: the
    copies in a build, or else the source checkout repoutils runs from."""
    built = Path(__file__).with_name("_repo")
    return built if built.is_dir() else Path(__file__).resolve().parents[2]


def read_pins(root: Path | None = None) -> Pins:
    """The pins in repoutils' own files under root (default: repoutils_files())."""
    root = repoutils_files() if root is None else root
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    just = check_pins.just_minimum(root)
    if just is None:
        raise ValueError(f"{root / 'justfile'} has no minimum-version")
    requires = _REQUIRES_RE.match(pyproject["project"]["requires-python"])
    if requires is None:
        raise ValueError(f"repoutils' requires-python {pyproject['project']['requires-python']!r} isn't >=3.N")
    workflows = sorted((root / ".github" / "workflows").glob("*.yml"))
    actions: dict[str, str] = {}
    latest: int | None = None
    for workflow in workflows:
        text = workflow.read_text(encoding="utf-8")
        for match in _USES_RE.finditer(text):
            if actions.setdefault(match["action"], match["ref"]) != match["ref"]:
                raise ValueError(f"repoutils' workflows use {match['action']} at more than one ref")
        if workflow.name == "ci.yml" and (matrix := _MATRIX_RE.search(text)):
            latest = max(int(version.strip(" \"'").split(".")[1]) for version in matrix["versions"].split(","))
    if latest is None:
        raise ValueError(f"{root / '.github/workflows/ci.yml'} has no python-version matrix")
    dev = {
        normalize_package_name(str(re.split(r"[\s<>=!~;\[]", entry, maxsplit=1)[0])): entry
        for entry in pyproject["dependency-groups"]["dev"]
        if isinstance(entry, str)
    }
    missing = [package for package in DEV_PACKAGES if package not in dev]
    if missing:
        raise ValueError(f"repoutils' dev group has no {', '.join(missing)}")
    return Pins(
        uv=check_pins.uv_minimum(root),
        just=just,
        oldest_python=int(requires["minor"]),
        latest_python=latest,
        actions=actions,
        dev=tuple(dev[package] for package in DEV_PACKAGES),
    )


def default_python(pins: Pins) -> int:
    """The minor version before Python's latest, but never one older than repoutils supports."""
    return max(pins.latest_python - 1, pins.oldest_python)


def module_name(name: str) -> str:
    """The import name of the project name, or ValueError if it isn't a
    distribution name that makes one."""
    if not _NAME_RE.fullmatch(name):
        raise ValueError(f"{name!r} isn't a valid distribution name")
    module = name.replace("-", "_")
    if not module.isidentifier() or keyword.iskeyword(module):
        raise ValueError(f"{name!r} makes the import name {module!r}, which isn't a valid Python identifier")
    return module


@dataclass(frozen=True)
class Options:
    name: str
    # The GitHub user or organization the repository will be under.
    owner: str
    repoutils: RepoutilsSource
    kind: str = LIBRARY
    features: frozenset[str] = field(default_factory=frozenset[str])
    license: str = DEFAULT_LICENSE
    description: str = DESCRIPTION
    # The oldest Python the project supports, as a minor version of 3, or None for default_python().
    python: int | None = None
    author_name: str | None = None
    author_email: str | None = None
    # The year in the licence's copyright line.
    year: int = field(default_factory=lambda: date.today().year)
    # Whether the repository will be private, which leaves out the security
    # settings that GitHub offers a private repository only with GitHub
    # Advanced Security, or not at all.
    private: bool = False


def _template(path: str) -> str:
    resource: Traversable = _TEMPLATES
    for part in path.split("/"):
        resource = resource / part
    return resource.read_text(encoding="utf-8")


def apply_conditions(text: str, flags: frozenset[str]) -> str:
    """text without its directive lines, or the lines whose conditions flags don't meet."""
    kept: list[str] = []
    # Whether each open block's condition holds.
    stack: list[bool] = []
    for line in text.splitlines(keepends=True):
        directive = _DIRECTIVE_RE.match(line)
        if directive is None:
            if all(stack):
                kept.append(line)
        elif directive["end"]:
            if not stack:
                raise ValueError("a template has `# @endif` with no `# @if`")
            stack.pop()
        else:
            stack.append((directive["flag"] in flags) != bool(directive["negate"]))
    if stack:
        raise ValueError("a template has `# @if` with no `# @endif`")
    return "".join(kept)


def substitute(text: str, values: dict[str, str], ref: Callable[[str], str]) -> str:
    """text with each ``uses: <action>@@ref@`` given ref(action), and each
    ``@key@`` given values[key], dropping a line that is only an empty value."""
    text = _REF_RE.sub(lambda match: f"{match['head']}{match['action']}@{ref(match['action'])}", text)
    lines: list[str] = []
    for line in text.splitlines(keepends=True):
        whole = _VALUE_RE.fullmatch(line.strip())
        if whole is not None and values.get(whole["key"]) == "":
            continue
        lines.append(_VALUE_RE.sub(lambda match: _value(values, match["key"]), line))
    return "".join(lines)


def _value(values: dict[str, str], key: str) -> str:
    try:
        return values[key]
    except KeyError:
        raise ValueError(f"a template has @{key}@, which has no value") from None


def justfile(
    features: frozenset[str],
    just: str,
    default_branch: str = "main",
    omit_dependencies: dict[str, frozenset[str]] | None = None,
) -> str:
    """The standard justfile for a project with features, which needs just,
    without the aggregate recipes' dependencies in omit_dependencies."""
    omit = omit_dependencies or {}
    included = [recipe for recipe in justfile_standard.RECIPES if recipe.feature is None or recipe.feature in features]
    names = {recipe.name for recipe in included}
    parts = [
        f"set minimum-version := '{just}'\n",
        justfile_standard.VARIABLE_TEXT,
        justfile_standard.SETUP,
    ]
    for recipe in included:
        if recipe.name in RECIPE_TEXTS:
            parts.append(RECIPE_TEXTS[recipe.name])
            continue
        text = recipe.text.replace(justfile_standard.BASE, f"'origin/{default_branch}'")
        if recipe.aggregate:
            calls = dict(recipe.calls)
            omitted = omit.get(recipe.name, frozenset())
            dependencies = " ".join(
                calls.get(name, name) for name in recipe.dependencies if name in names and name not in omitted
            )
            text += f"{recipe.name}{recipe.parameters}: {dependencies}\n"
        parts.append(text)
    return "\n".join(parts)


def _workflows(features: frozenset[str]) -> list[str]:
    """The standard workflows a new project with features has."""
    return [
        workflow.file
        for workflow in workflows_standard.WORKFLOWS
        if workflow.feature is None or workflow.feature in features
    ]


def render(options: Options, pins: Pins | None = None) -> dict[str, str]:
    """Each file of the new project, by its path in the project, as text.
    CLAUDE.md, which write() makes a link to AGENTS.md, isn't one of them."""
    pins = read_pins() if pins is None else pins
    module = module_name(options.name)
    if options.kind not in KINDS:
        raise ValueError(f"kind {options.kind!r} isn't one of {', '.join(KINDS)}")
    if unknown := sorted(options.features - set(FEATURES)):
        raise ValueError(f"unknown features {', '.join(unknown)} (known: {', '.join(FEATURES)})")
    if options.license not in LICENSES:
        raise ValueError(f"licence {options.license!r} isn't one of {', '.join(LICENSES)}")
    python = default_python(pins) if options.python is None else options.python
    if not pins.oldest_python <= python <= pins.latest_python:
        raise ValueError(
            f"the oldest Python must be from 3.{pins.oldest_python}, which repoutils needs,"
            f" to 3.{pins.latest_python}, the latest"
        )
    if (options.author_name is None) != (options.author_email is None):
        raise ValueError("give both the author's name and email, or neither")
    django = options.kind == DJANGO
    if django and not DJANGO_FEATURES <= options.features:
        raise ValueError(f"a Django project must have {', '.join(sorted(DJANGO_FEATURES))}")
    if '"' in options.description or "\\" in options.description or "\n" in options.description:
        raise ValueError("the description can't have a double quote, a backslash or a line break")

    flags = (
        options.features
        | {options.kind}
        | ({APP} if django else set())
        | ({"author"} if options.author_name else set())
        | ({PRIVATE} if options.private else set())
    )
    dev = list(pins.dev) + ([DJLINT] if DJLINT in options.features else [])
    dependencies = DJANGO_DEPENDENCIES if django else ()
    if django:
        dev += [f"{package}>=0" for package in DJANGO_DEV_PACKAGES]
    values = {
        "name": options.name,
        "module": module,
        "owner": options.owner,
        "description": options.description,
        "description-html": html.escape(options.description),
        "license": options.license,
        "author-name-toml": config.toml_string(options.author_name or ""),
        "author-email-toml": config.toml_string(options.author_email or ""),
        "copyright-holder": options.author_name or options.owner,
        "year": str(options.year),
        "requires-python": f"3.{python}",
        "ruff-target": f"py3{python}",
        "latest-python": f"3.{pins.latest_python}",
        "python-versions": ", ".join(f'"3.{minor}"' for minor in range(python, pins.latest_python + 1)),
        "features": ", ".join(f'"{feature}"' for feature in FEATURES if feature in options.features),
        "uv-version": pins.uv,
        "just-version": pins.just,
        "repoutils-requirement": options.repoutils.requirement,
        "repoutils-build-requirement": options.repoutils.build_requirement,
        "uv-sources": options.repoutils.uv_sources(),
        "dev-dependencies": "\n".join(f'    "{entry}",' for entry in dev),
        "dependencies": "\n".join(f'    "{package}>=0",' for package in dependencies),
    }

    def ref(action: str) -> str:
        if action.startswith(ACTIONS):
            return options.repoutils.actions_ref
        try:
            return pins.actions[action]
        except KeyError:
            raise ValueError(f"repoutils' own workflows don't use {action}, so it has no ref") from None

    templates = {
        "pyproject.toml": "pyproject.toml.tmpl",
        "README.md": "README.md.tmpl",
        AGENTS_MD: "AGENTS.md.tmpl",
        "LICENSE": f"licenses/{options.license}.tmpl",
        ".gitignore": "gitignore.tmpl",
        ".github/dependabot.yml": "github/dependabot.yml.tmpl",
        f"src/{module}/__init__.py": "src/module/__init__.py.tmpl",
    }
    if django:
        templates |= {path.replace("src/module/", f"src/{module}/"): f"django/{path}.tmpl" for path in DJANGO_FILES}
    else:
        templates["tests/test_module.py"] = "tests/test_module.py.tmpl"
    if APP in flags:
        templates[f"src/{module}/cli.py"] = "src/module/cli.py.tmpl"
        templates[f"src/{module}/__main__.py"] = "src/module/__main__.py.tmpl"
        templates["tests/test_cli.py"] = "tests/test_cli.py.tmpl"
    if SCREENSHOTS in options.features:
        templates["screenshots/.gitignore"] = "screenshots/gitignore.tmpl"
        templates[SCREENSHOTS_SCRIPT] = "screenshots.py.tmpl"
    for workflow in _workflows(options.features):
        templates[f".github/workflows/{workflow}"] = f"github/workflows/{workflow}.tmpl"

    rendered = {
        path: substitute(apply_conditions(_template(template), flags), values, ref)
        for path, template in templates.items()
    }
    rendered[f"src/{module}/py.typed"] = ""
    rendered[".python-version"] = f"3.{python}\n"
    rendered[justfile_standard.IGNORE_REVS] = ""
    rendered[workflows_standard.JACTIONLINT_FILE.as_posix()] = workflows_standard.JACTIONLINT
    rendered["justfile"] = justfile(
        options.features, pins.just, omit_dependencies=DJANGO_OMIT_DEPENDENCIES if django else None
    )
    return rendered


def write(directory: Path, rendered: dict[str, str], *, link: bool = True) -> None:
    """Write the rendered files into directory, and CLAUDE.md as a link to
    AGENTS.md, or a copy if link is false or the link can't be made (as on
    Windows without Developer Mode)."""
    for path, text in rendered.items():
        target = directory / path
        target.parent.mkdir(parents=True, exist_ok=True)
        text_files.write(target, text)
    claude = directory / CLAUDE_MD
    if link:
        try:
            claude.symlink_to(AGENTS_MD)
            return
        except OSError:
            pass
    text_files.write(claude, rendered[AGENTS_MD])
