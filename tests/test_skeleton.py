import dataclasses
import itertools
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from repoutils import cli, justfile_standard, skeleton, workflows_standard
from repoutils.commands import actions_settings, check_pins, security_settings
from repoutils.skeleton import (
    APP,
    LIBRARY,
    Options,
    Pins,
    RepoutilsSource,
    apply_conditions,
    default_python,
    module_name,
    read_pins,
    render,
    substitute,
    write,
)

ROOT = Path(__file__).resolve().parent.parent
COMMIT = "0123456789abcdef0123456789abcdef01234567"
RELEASE = RepoutilsSource("pypi", "1.2.3")
# Every combination of the features a new project can have.
FEATURE_SETS = [
    frozenset(combination)
    for size in range(len(skeleton.FEATURES) + 1)
    for combination in itertools.combinations(skeleton.FEATURES, size)
]
# The checks that need nothing but the project's files and Git, which every new project must pass.
OFFLINE_CHECKS = [
    ["check-workflows"],
    ["check-dependabot"],
    ["check-labels"],
    ["check-build-hooks"],
    ["check-repoutils-group"],
    ["check-prose"],
    ["check-links"],
    ["check-sentence-per-line"],
    ["check-doubled-spaces"],
    ["check-whitespace"],
    ["check-checkout-credentials"],
    ["check-agents-md"],
    ["check-blame-ignore-revs"],
    ["check-pins"],
    ["secrets", "check-workflows"],
    ["variables", "check-workflows"],
]
JUST = shutil.which("just")


def git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def make(root: Path, options: Options) -> dict[str, str]:
    """Write the project that options make into root, and stage it in a new Git repository."""
    rendered = render(options)
    write(root, rendered)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    return rendered


@pytest.mark.parametrize("kind", [APP, LIBRARY])
@pytest.mark.parametrize("features", FEATURE_SETS, ids=lambda features: "+".join(sorted(features)) or "none")
def test_a_new_project_passes_the_offline_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, features: frozenset[str]
) -> None:
    make(tmp_path, Options("new-project", "owner", RELEASE, kind=kind, features=features))
    monkeypatch.chdir(tmp_path)
    checks = list(OFFLINE_CHECKS)
    if skeleton.SCREENSHOTS in features:
        checks.append(["check-screenshots-dir"])
    if JUST is not None:
        checks.append(["check-justfile", "--just", JUST])
    failed = [" ".join(check) for check in checks if cli.main(check) != 0]
    assert failed == []
    pyproject = tomllib.loads((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["tool"]["repoutils"]["features"] == [
        feature for feature in skeleton.FEATURES if feature in features
    ]
    assert ("scripts" in pyproject["project"]) == (kind == APP)


DJANGO = Options(
    "new-project", "owner", RELEASE, kind=skeleton.DJANGO, features=skeleton.DJANGO_FEATURES | {"pypi-publication"}
)


def test_a_django_project_passes_the_offline_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rendered = make(tmp_path, DJANGO)
    monkeypatch.chdir(tmp_path)
    checks = [*OFFLINE_CHECKS, ["check-screenshots-dir"]]
    if JUST is not None:
        checks.append(["check-justfile", "--just", JUST])
    failed = [" ".join(check) for check in checks if cli.main(check) != 0]
    assert failed == []
    pyproject = tomllib.loads(rendered["pyproject.toml"])
    # django is no feature, as no check needs to know a project uses Django.
    assert pyproject["tool"]["repoutils"]["features"] == ["pypi-publication", "screenshots", "djlint"]
    assert pyproject["project"]["dependencies"] == [f"{package}>=0" for package in skeleton.DJANGO_DEPENDENCIES]
    assert pyproject["dependency-groups"]["dev"][-2:] == ["django-stubs>=0", "pytest-django>=0"]
    assert pyproject["tool"]["mypy"]["plugins"] == ["mypy_django_plugin.main"]
    assert pyproject["tool"]["django-stubs"] == {"django_settings_module": "new_project.settings"}
    assert pyproject["tool"]["pytest"]["ini_options"]["DJANGO_SETTINGS_MODULE"] == "new_project.settings"
    assert pyproject["tool"]["repoutils"]["justfile"] == {"omit-dependencies": {"check": ["pyright"]}}
    assert pyproject["tool"]["djlint"]["profile"] == "django"
    check = rendered["justfile"].split("\ncheck: ")[1].split("\n")[0].split()
    assert "mypy" in check
    assert "pyright" not in check
    assert "\npyright:\n" in rendered["justfile"]
    for path in skeleton.DJANGO_FILES:
        assert path.replace("src/module/", "src/new_project/") in rendered
    assert "tests/test_module.py" not in rendered
    assert "greeting" not in rendered["src/new_project/__init__.py"]
    assert "execute_from_command_line" in rendered["src/new_project/cli.py"]
    assert '"new_project.core",' in rendered["src/new_project/settings.py"]
    assert 'name = "new_project.core"' in rendered["src/new_project/core/apps.py"]
    # No secret is committed.
    assert 'SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")' in rendered["src/new_project/settings.py"]


def test_other_projects_have_no_django() -> None:
    rendered = render(Options("new-project", "owner", RELEASE, kind=APP, features=frozenset(skeleton.FEATURES)))
    text = "".join(rendered.values())
    assert "django" not in text.lower().replace("djlint", "")
    assert "pyright" in rendered["justfile"].split("\ncheck: ")[1].split("\n")[0]


@pytest.mark.parametrize("kind", skeleton.KINDS)
def test_only_django_projects_ignore_ruff_ruf012(kind: str) -> None:
    options = DJANGO if kind == skeleton.DJANGO else Options("new-project", "owner", RELEASE, kind=kind)
    lint = tomllib.loads(render(options, read_pins(ROOT))["pyproject.toml"])["tool"]["ruff"]["lint"]
    assert "RUF" in lint["select"]
    assert ("RUF012" in lint.get("ignore", [])) == (kind == skeleton.DJANGO)


def test_the_django_home_page_escapes_the_description() -> None:
    rendered = render(dataclasses.replace(DJANGO, description="Fish & <chips>."), read_pins(ROOT))
    assert "<p>Fish &amp; &lt;chips&gt;.</p>" in rendered["src/new_project/core/templates/core/index.html"]


@pytest.mark.skipif(JUST is None, reason="needs just")
@pytest.mark.parametrize("features", FEATURE_SETS, ids=lambda features: "+".join(sorted(features)) or "none")
def test_the_justfile_is_formatted(tmp_path: Path, features: frozenset[str]) -> None:
    justfile = tmp_path / "justfile"
    justfile.write_text(skeleton.justfile(features, "1.58.0"), encoding="utf-8")
    result = subprocess.run(
        [str(JUST), "--justfile", str(justfile), "--fmt", "--check"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(shutil.which("jactionlint") is None, reason="needs jactionlint, from the dev group")
def test_the_workflows_pass_jactionlint(tmp_path: Path) -> None:
    make(tmp_path, Options("new-project", "owner", RELEASE, kind=APP, features=frozenset(skeleton.FEATURES)))
    result = subprocess.run(["jactionlint"], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_pins_are_repoutils_own() -> None:
    pins = read_pins(ROOT)
    assert pins.uv == check_pins.uv_minimum(ROOT)
    assert pins.just == check_pins.just_minimum(ROOT)
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert f'python-version: ["3.{pins.oldest_python}"' in ci
    assert f'"3.{pins.latest_python}"]' in ci
    assert pins.actions["actions/checkout"] in re.findall(r"actions/checkout@(\S+)", ci)
    dev = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["dependency-groups"]["dev"]
    assert set(pins.dev) <= set(dev)
    # Run from this checkout, repoutils reads its own files.
    assert read_pins() == pins


def test_a_new_project_takes_repoutils_pins(tmp_path: Path) -> None:
    pins = read_pins(ROOT)
    rendered = render(Options("new-project", "owner", RELEASE, features=frozenset(skeleton.FEATURES)), pins)
    write(tmp_path, rendered)
    assert check_pins.uv_minimum(tmp_path) == pins.uv
    assert check_pins.just_minimum(tmp_path) == pins.just
    # Every action but repoutils' own is at the ref repoutils' own workflows use.
    for path, text in rendered.items():
        for action, ref in re.findall(r"uses:\s*(\S+?)@(\S+)", text):
            expected = RELEASE.actions_ref if action.startswith(skeleton.ACTIONS) else pins.actions[action]
            assert ref == expected, (path, action)
    pyproject = tomllib.loads(rendered["pyproject.toml"])
    assert pyproject["dependency-groups"]["dev"][1:] == [*pins.dev, "djlint"]
    assert pyproject["project"]["requires-python"] == f">=3.{default_python(pins)}"
    # 0.0.0 means not released yet, so the first push of main tags nothing.
    assert pyproject["project"]["version"] == "0.0.0"


def test_every_template_has_the_suffix_that_keeps_repoutils_checks_off_it() -> None:
    templates = [path for path in (ROOT / "src/repoutils/templates").rglob("*") if path.is_file()]
    assert templates
    assert [path for path in templates if path.suffix != ".tmpl"] == []


def test_each_standard_workflow_has_a_template() -> None:
    for workflow in workflows_standard.WORKFLOWS:
        has = (ROOT / "src/repoutils/templates/github/workflows" / f"{workflow.file}.tmpl").is_file()
        assert has == (workflow.feature in (None, *skeleton.FEATURES)), workflow.file


@pytest.mark.parametrize(
    ("source", "sources", "ref"),
    [
        (RELEASE, None, "v1.2.3"),
        (
            RepoutilsSource("testpypi", "1.2.4.dev5", commit=COMMIT),
            {"repoutils": {"index": "testpypi"}},
            COMMIT,
        ),
        (
            RepoutilsSource("git", "1.2.3", commit=COMMIT),
            {"repoutils": {"git": "https://github.com/sjktools/repoutils", "rev": COMMIT}},
            COMMIT,
        ),
        (
            RepoutilsSource("path", "1.2.3", commit=COMMIT, path=Path("/src/repo utils")),
            {"repoutils": {"path": "/src/repo utils"}},
            COMMIT,
        ),
    ],
)
def test_repoutils_comes_from_its_source(source: RepoutilsSource, sources: object, ref: str) -> None:
    rendered = render(Options("new-project", "owner", source, features=frozenset({skeleton.PYPI_PUBLICATION})))
    pyproject = tomllib.loads(rendered["pyproject.toml"])
    assert pyproject["dependency-groups"]["repoutils"] == [f"repoutils>={source.version}"]
    assert pyproject["build-system"]["requires"] == ["hatchling", f"repoutils=={source.version}"]
    assert pyproject["tool"]["uv"].get("sources") == sources
    if source.kind == "testpypi":
        assert pyproject["tool"]["uv"]["index"] == [
            {"name": "testpypi", "url": "https://test.pypi.org/simple/", "explicit": True}
        ]
    assert f"sjktools/repoutils/.github/actions/setup-uv-just@{ref}\n" in rendered[".github/workflows/ci.yml"]
    # The pyproject.toml stays tidy: one blank line between tables.
    assert "\n\n\n" not in rendered["pyproject.toml"]


def test_a_library_without_publication_has_no_build_hooks() -> None:
    rendered = render(Options("new-project", "owner", RELEASE, kind=LIBRARY))
    pyproject = tomllib.loads(rendered["pyproject.toml"])
    assert pyproject["build-system"]["requires"] == ["hatchling"]
    assert pyproject["project"]["readme"] == "README.md"
    assert pyproject["tool"]["hatch"] == {"build": {"targets": {"wheel": {"packages": ["src/new_project"]}}}}
    assert "authors" not in pyproject["project"]
    assert "build" not in rendered["justfile"].split("\nci: ")[1]
    assert ".github/workflows/publish-pypi.yml" not in rendered


def test_the_options_fill_the_files() -> None:
    options = Options(
        "my-tool",
        "someone",
        RELEASE,
        license="MIT",
        description="Does one thing well.",
        python=13,
        author_name="A. Person",
        author_email="a@example.com",
        year=2030,
    )
    rendered = render(options, read_pins(ROOT))
    pyproject = tomllib.loads(rendered["pyproject.toml"])
    assert pyproject["project"]["authors"] == [{"name": "A. Person", "email": "a@example.com"}]
    assert pyproject["project"]["description"] == "Does one thing well."
    assert pyproject["project"]["license"] == "MIT"
    assert pyproject["project"]["urls"]["Repository"] == "https://github.com/someone/my-tool"
    assert pyproject["tool"]["ruff"]["target-version"] == "py313"
    assert "Copyright (c) 2030 A. Person\n" in rendered["LICENSE"]
    assert rendered[".python-version"] == "3.13\n"
    assert "src/my_tool/__init__.py" in rendered
    assert '"3.13", "3.14"' in rendered[".github/workflows/ci.yml"]
    assert "Copyright 2030 someone\n" in render(Options("my-tool", "someone", RELEASE, year=2030))["LICENSE"]


PRIVATE_ONLY_WITH_ADVANCED_SECURITY = {
    "private-vulnerability-reporting",
    "codeql-default-setup",
    "secret-protection",
    "push-protection",
}


@pytest.mark.parametrize("private", [False, True])
def test_the_github_settings_are_repoutils_own(tmp_path: Path, private: bool) -> None:
    rendered = render(Options("new-project", "owner", RELEASE, private=private), read_pins(ROOT))
    (tmp_path / "pyproject.toml").write_text(rendered["pyproject.toml"], encoding="utf-8")
    security = {setting.key: value for setting, value in security_settings.load_settings(tmp_path).items()}
    actions = {setting.key: value for setting, value in actions_settings.load_settings(tmp_path).items()}
    own = {setting.key: value for setting, value in security_settings.load_settings(ROOT).items()}
    expected = {
        key: value for key, value in own.items() if not (private and key in PRIVATE_ONLY_WITH_ADVANCED_SECURITY)
    }
    assert security == expected
    assert len(own) == 7
    assert all(own.values())
    assert actions["retention-days"] == 30
    assert actions["oidc.immutable-subject"] is True
    comments = rendered["pyproject.toml"].split("[tool.repoutils.security-settings]")[0].rsplit("\n\n", 1)[1]
    assert ("free for a public repository" in comments) is not private
    assert ("GitHub Advanced Security" in comments) is private


@pytest.mark.parametrize("license", skeleton.LICENSES)
def test_each_licence_renders(license: str) -> None:
    text = render(Options("new-project", "owner", RELEASE, license=license))["LICENSE"]
    assert "@" not in text
    assert text.endswith("\n")


def pins(oldest: int = 12, latest: int = 15) -> Pins:
    return Pins("0.1.0", "1.0.0", oldest, latest, {}, ())


@pytest.mark.parametrize(("oldest", "latest", "expected"), [(12, 15, 14), (12, 13, 12), (14, 14, 14)])
def test_the_default_python_is_the_one_before_the_latest(oldest: int, latest: int, expected: int) -> None:
    assert default_python(pins(oldest, latest)) == expected


@pytest.mark.parametrize("name", ["", "-x", "x-", "x.y", "class", "1x", "x y", "x_y_"])
def test_a_name_without_an_import_name_is_refused(name: str) -> None:
    with pytest.raises(ValueError):
        module_name(name)


def test_quotes_in_the_author_stay_valid_toml() -> None:
    rendered = render(options(author_name='A "Quoted" \\ Person', author_email="a@example.com"), read_pins(ROOT))
    authors = tomllib.loads(rendered["pyproject.toml"])["project"]["authors"]
    assert authors == [{"name": 'A "Quoted" \\ Person', "email": "a@example.com"}]
    assert 'A "Quoted" \\ Person\n' in rendered["LICENSE"]


@pytest.mark.parametrize("name", ["my--tool", "parser"])
def test_awkward_names_run(tmp_path: Path, name: str) -> None:
    rendered = render(options(name=name, kind=APP), read_pins(ROOT))
    module = module_name(name)
    packages = tomllib.loads(rendered["pyproject.toml"])["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    assert packages == [f"src/{module}"]
    write(tmp_path, rendered)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            f"import sys; sys.path.insert(0, 'src'); from {module}.cli import main; main(['x'])",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == "Hello, x!\n"


def test_the_import_name_turns_dashes_into_underscores() -> None:
    assert module_name("My-Project_2") == "My_Project_2"


def options(**changes: Any) -> Options:
    """A new project's options, with changes."""
    return dataclasses.replace(Options("new-project", "owner", RELEASE), **changes)


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (options(kind="plugin"), "kind"),
        (options(features=frozenset({"downstreams"})), "unknown features downstreams"),
        (options(license="GPL-3.0"), "licence"),
        (options(python=11), "oldest Python"),
        (options(python=16), "oldest Python"),
        (options(author_name="A. Person"), "both"),
        (options(description='A "quoted" word.'), "double quote"),
        (
            options(kind=skeleton.DJANGO, features=frozenset({"djlint"})),
            "a Django project must have djlint, screenshots",
        ),
    ],
)
def test_bad_options_are_refused(bad: Options, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        render(bad, pins())


@pytest.mark.parametrize(
    ("kind", "commit", "path", "message"),
    [
        ("wheel", None, None, "isn't one of"),
        ("git", None, None, "full commit"),
        ("testpypi", "abc123", None, "full commit"),
        ("path", COMMIT, None, "needs its path"),
    ],
)
def test_a_bad_source_is_refused(kind: str, commit: str | None, path: Path | None, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        RepoutilsSource(kind, "1.2.3", commit, path)


def test_conditions_keep_the_lines_whose_flags_hold() -> None:
    text = "a\n# @if x\nb\n  # @if !y\nc\n  # @endif\n# @endif\n# @if y\nd\n# @endif\ne\n"
    assert apply_conditions(text, frozenset({"x"})) == "a\nb\nc\ne\n"
    assert apply_conditions(text, frozenset({"x", "y"})) == "a\nb\nd\ne\n"
    assert apply_conditions(text, frozenset()) == "a\ne\n"


@pytest.mark.parametrize("text", ["# @if x\n", "# @endif\n"])
def test_unbalanced_conditions_are_an_error(text: str) -> None:
    with pytest.raises(ValueError):
        apply_conditions(text, frozenset())


def test_substitute_fills_values_and_refs() -> None:
    text = "name = @name@\n  @empty@\n  @full@\n- uses: a/b@@ref@\n"
    values = {"name": "x", "empty": "", "full": "y"}
    assert substitute(text, values, lambda action: action.upper()) == "name = x\n  y\n- uses: a/b@A/B\n"


def test_an_unknown_value_is_an_error() -> None:
    with pytest.raises(ValueError, match="@nope@"):
        substitute("@nope@ here\n", {}, str)


def test_an_action_repoutils_does_not_use_is_an_error() -> None:
    no_actions = Pins("0.1.0", "1.0.0", 12, 15, {}, ())
    with pytest.raises(ValueError, match="don't use actions/checkout"):
        render(Options("new-project", "owner", RELEASE), no_actions)


def test_claude_md_links_to_agents_md(tmp_path: Path) -> None:
    rendered = {"AGENTS.md": "# AGENTS.md\n", "src/x/py.typed": ""}
    write(tmp_path, rendered)
    claude = tmp_path / "CLAUDE.md"
    assert claude.is_symlink()
    assert claude.readlink() == Path("AGENTS.md")
    assert (tmp_path / "src/x/py.typed").read_text(encoding="utf-8") == ""


def test_claude_md_is_a_copy_without_a_link(tmp_path: Path) -> None:
    write(tmp_path, {"AGENTS.md": "# AGENTS.md\n"}, link=False)
    claude = tmp_path / "CLAUDE.md"
    assert not claude.is_symlink()
    assert claude.read_text(encoding="utf-8") == "# AGENTS.md\n"


def test_claude_md_is_a_copy_where_links_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: Path, target: str) -> None:
        raise OSError("no symlinks here")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    write(tmp_path, {"AGENTS.md": "# AGENTS.md\n"})
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == "# AGENTS.md\n"


def copy_repoutils_files(root: Path) -> None:
    shutil.copy(ROOT / "pyproject.toml", root)
    shutil.copy(ROOT / "justfile", root)
    shutil.copytree(ROOT / ".github/workflows", root / ".github/workflows")


def replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


@pytest.mark.parametrize(
    ("file", "old", "new", "message"),
    [
        ("justfile", "set minimum-version", "# set minimum-version", "no minimum-version"),
        ("pyproject.toml", 'requires-python = ">=3.12"', 'requires-python = "~=3.12"', "isn't >=3.N"),
        ("pyproject.toml", '"pylint>=', '"pylint-x>=', "dev group has no pylint"),
        (".github/workflows/ci.yml", "python-version: [", "python-versions: [", "no python-version matrix"),
        (".github/workflows/fix.yml", "actions/checkout@v", "actions/checkout@v0", "more than one ref"),
    ],
)
def test_bad_repoutils_files_are_an_error(tmp_path: Path, file: str, old: str, new: str, message: str) -> None:
    copy_repoutils_files(tmp_path)
    replace(tmp_path / file, old, new)
    with pytest.raises(ValueError, match=message):
        read_pins(tmp_path)


def test_builds_read_their_copies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    package = tmp_path / "repoutils"
    (package / "_repo").mkdir(parents=True)
    monkeypatch.setattr(skeleton, "__file__", str(package / "skeleton.py"))
    assert skeleton.repoutils_files() == package / "_repo"


def test_the_standard_recipes_are_all_there() -> None:
    text = skeleton.justfile(frozenset(skeleton.FEATURES), "1.58.0")
    names = re.findall(r"^([a-z][a-z-]*)(?: [^\n]*?)?:(?:[ ]|$)", text, re.MULTILINE)
    expected = [
        recipe.name
        for recipe in justfile_standard.RECIPES
        if recipe.feature is None or recipe.feature in skeleton.FEATURES
    ]
    assert names == expected


def test_the_screenshots_placeholder_saves_a_png(tmp_path: Path) -> None:
    rendered = render(Options("new-project", "owner", RELEASE, features=frozenset({skeleton.SCREENSHOTS})))
    write(tmp_path, rendered)
    subprocess.run([sys.executable, "-I", skeleton.SCREENSHOTS_SCRIPT], cwd=tmp_path, check=True, capture_output=True)
    png = (tmp_path / "screenshots/placeholder.png").read_bytes()
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert png[12:24] == b"IHDR" + (320).to_bytes(4) + (200).to_bytes(4)
    assert png.endswith(b"IEND\xaeB`\x82")
