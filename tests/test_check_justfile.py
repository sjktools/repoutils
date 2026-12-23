import json
import re
import subprocess
from pathlib import Path

import pytest

from repoutils import config
from repoutils.commands.check_justfile import (
    Justfile,
    Settings,
    extras,
    main,
    parse_dump,
    problems,
    read_justfile,
    runs_actions_lock,
    runs_setup,
    setup_problems,
    updates_lock,
)
from repoutils.justfile_standard import BY_NAME, FIX_CHECK_PAIRS, RECIPES, SETUP, SETUP_COMMENT

ROOT = Path(__file__).resolve().parent.parent
ALL_FEATURES = Settings(features=frozenset({*config.FEATURES, config.GITHUB_RELEASES}))
# How just --dump gives the standard eager assignment's value.
SETUP_VALUE = ["call", "shell", ["concatenate", ["variable", "repoutils"], " git-config-setup"]]


def dump(
    recipes: dict[str, list[str]],
    aliases: dict[str, str] | None = None,
    variables: tuple[str, ...] = ("repoutils",),
    eager: tuple[object, ...] = (SETUP_VALUE,),
    source: Path = ROOT / "justfile",
    bodies: dict[str, object] | None = None,
) -> str:
    """JSON shaped like the parts of `just --dump --dump-format json` the command reads."""
    assignments: dict[str, object] = {name: {"name": name, "eager": False} for name in variables}
    assignments.update({f"_{index}": {"eager": True, "value": value} for index, value in enumerate(eager)})
    default_bodies: dict[str, object] = {"actions-lock": [["uv run repoutils actions-lock"]]}
    if bodies is not None:
        default_bodies.update(bodies)
    return json.dumps(
        {
            "recipes": {
                name: {
                    "name": name,
                    "dependencies": [{"recipe": d, "arguments": []} for d in deps],
                    "body": default_bodies.get(name, []),
                }
                for name, deps in recipes.items()
            },
            "aliases": {name: {"name": name, "target": target} for name, target in (aliases or {}).items()},
            "assignments": assignments,
            "source": str(source),
        }
    )


def standard_recipes() -> dict[str, list[str]]:
    return {recipe.name: list(recipe.dependencies) for recipe in RECIPES}


def test_standard_justfile_passes() -> None:
    assert problems(parse_dump(dump(standard_recipes())), ALL_FEATURES) == ([], [])


def test_standard_names_are_consistent() -> None:
    assert len(BY_NAME) == len(RECIPES)
    for recipe in RECIPES:
        assert recipe.feature is None or recipe.feature in {*config.FEATURES, config.GITHUB_RELEASES}
        assert set(recipe.dependencies) <= set(BY_NAME)
    for fixer, checker in FIX_CHECK_PAIRS:
        assert {fixer, checker} <= set(BY_NAME)


# A line that starts with a name, but isn't an assignment or a setting, is a recipe's header.
HEADER_RE = re.compile(r"[A-Za-z0-9_-]+")
ASSIGNMENT_RE = re.compile(r"[A-Za-z0-9_-]+\s*:=|(set|alias|eager|export|unexport|import|mod)\s")


def recipe_blocks(text: str) -> list[str]:
    """Each recipe of a justfile, with the comments and attributes right above it."""
    blocks = []
    for block in text.split("\n\n"):
        start = 0
        lines = block.strip("\n").split("\n")
        for index, line in enumerate(lines):
            if HEADER_RE.match(line) and not ASSIGNMENT_RE.match(line):
                end = index + 1
                while end < len(lines) and lines[end].startswith(" "):
                    end += 1
                blocks.append("\n".join(lines[start:end]) + "\n")
                start = end
    return blocks


def test_repoutils_justfile_has_the_standard_text() -> None:
    # Keeps the standard in step with repoutils' own justfile.
    blocks = recipe_blocks((ROOT / "justfile").read_text(encoding="utf-8"))
    settings = Settings.from_config(ROOT)
    for recipe in settings.standard():
        text = settings.text(recipe)
        if recipe.name == "smoke":
            # repoutils' own smoke adds options that run some of its commands.
            assert any(block.startswith(text.rstrip("\n") + " ") for block in blocks)
        else:
            assert text in blocks, recipe.name


def test_repoutils_justfile_has_the_standard_setup() -> None:
    text = (ROOT / "justfile").read_text(encoding="utf-8")
    # repoutils has no repoutils group, so it runs the repoutils variable, which uses --no-project.
    assert f"\n\n{SETUP_COMMENT}eager _ := shell(repoutils + ' git-config-setup')\n\n" in text
    justfile = read_justfile("just", str(ROOT / "justfile"))
    assert setup_problems(justfile, Settings.from_config(ROOT)) == ([], False)


def test_recipe_blocks() -> None:
    text = "x := 'a: b'\nset quiet\n\n# Doc\n[private]\na y='c=d': b\n    echo\n# Other\nb:\n    echo\n"
    assert recipe_blocks(text) == ["# Doc\n[private]\na y='c=d': b\n    echo\n", "# Other\nb:\n    echo\n"]


def test_missing_recipe_is_reported_with_its_text() -> None:
    recipes = standard_recipes()
    del recipes["prose-check"]
    recipes["check"].remove("prose-check")
    found, missing = problems(parse_dump(dump(recipes)), ALL_FEATURES)
    assert found == ["There's no `prose-check` recipe or alias.", "`check` doesn't reach `prose-check`."]
    assert missing == [BY_NAME["prose-check"]]


def test_alias_counts_as_the_recipe() -> None:
    recipes = standard_recipes()
    recipes["format-check"] = recipes.pop("fmt-check")
    recipes["check"] = ["format-check" if name == "fmt-check" else name for name in recipes["check"]]
    justfile = parse_dump(dump(recipes, aliases={"fmt-check": "format-check"}))
    assert problems(justfile, ALL_FEATURES) == ([], [])


def test_alias_to_a_module_recipe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "justfile").write_text("mod tools\n\nalias default := tools::list\n\ncheck: tools::list\n")
    (tmp_path / "tools.just").write_text("list: other\n    echo\n\nother:\n    echo\n\nmod deeper\n")
    (tmp_path / "deeper.just").write_text("list:\n    echo\n")
    justfile = read_justfile("just")
    # The dump doesn't say which list the alias means, so it may be either.
    assert justfile.resolve("default") == {"tools::list", "tools::deeper::list"}
    assert justfile.reached("check") == {"tools::list", "tools::other"}
    assert justfile.reaches("check", "default")


def test_alias_whose_target_name_is_also_at_the_top() -> None:
    # alias fmt-check := tools::list, with a top-level list too: check reaches fmt-check
    # through tools::list, and lint-only reaches it through list.
    recipes = {"list": (), "tools::list": (), "check": ("tools::list",), "lint-only": ("list",), "other": ()}
    justfile = Justfile(recipes, {"fmt-check": "list"}, frozenset())
    assert justfile.resolve("fmt-check") == {"list", "tools::list"}
    assert justfile.reaches("check", "fmt-check")
    assert justfile.reaches("lint-only", "fmt-check")
    assert not justfile.reaches("other", "fmt-check")
    assert not justfile.reaches("check", "fmt-check", definite=True)
    assert justfile.reaches("check", "tools::list", definite=True)


def test_pair_rule_needs_fix_to_surely_run_the_fixer() -> None:
    # fix may be tools::run, which runs nothing, or other::run, which runs the
    # requirements-fix alias; only a fix that surely runs it needs the pair.
    recipes = standard_recipes()
    standard_fix = recipes["fix"]
    recipes["check"].remove("requirements-check")
    del recipes["requirements-fix"]
    recipes.update({"tools::run": [], "other::run": ["other::minfix"], "other::minfix": []})
    aliases = {"fix-all": "run", "requirements-fix": "minfix"}
    settings = Settings(
        features=frozenset(config.FEATURES), omit_dependencies=(("check", frozenset({"requirements-check"})),)
    )
    recipes["fix"] = [*standard_fix, "fix-all"]
    assert problems(parse_dump(dump(recipes, aliases=aliases)), settings)[0] == []
    recipes["fix"] = [*standard_fix, "other::run"]
    assert problems(parse_dump(dump(recipes, aliases=aliases)), settings)[0] == [
        "`fix` reaches `requirements-fix`, so `check` must reach `requirements-check`."
    ]


def test_pair_rule_counts_fix_itself() -> None:
    # fix is an alias of requirements-fix, which has the standard fix's dependencies.
    recipes = standard_recipes()
    recipes["requirements-fix"] = recipes.pop("fix")
    recipes["check"].remove("requirements-check")
    settings = Settings(
        features=frozenset(config.FEATURES), omit_dependencies=(("check", frozenset({"requirements-check"})),)
    )
    assert problems(parse_dump(dump(recipes, aliases={"fix": "requirements-fix"})), settings)[0] == [
        "`fix` reaches `requirements-fix`, so `check` must reach `requirements-check`."
    ]


def test_pair_rule_without_check() -> None:
    # Omitting check doesn't excuse the pairs, as fix still fixes.
    recipes = standard_recipes()
    del recipes["check"]
    recipes["ci"].remove("check")
    settings = Settings(
        features=frozenset(config.FEATURES),
        omit=frozenset({"check"}),
        omit_dependencies=(("ci", frozenset({"check"})),),
    )
    assert problems(parse_dump(dump(recipes)), settings)[0] == [
        f"`fix` reaches `{fixer}`, so `check` must reach `{checker}`."
        for fixer, checker in FIX_CHECK_PAIRS
        if fixer in recipes["fix"]
    ]


def test_alias_to_nothing_is_missing() -> None:
    recipes = standard_recipes()
    del recipes["default"]
    justfile = parse_dump(dump(recipes, aliases={"default": "nothing"}))
    assert problems(justfile, ALL_FEATURES)[0] == ["There's no `default` recipe or alias."]


def test_dependencies_are_reached_through_other_recipes() -> None:
    recipes = standard_recipes()
    recipes["types"] = ["mypy", "pyright"]
    recipes["check"] = [name for name in recipes["check"] if name not in ("mypy", "pyright")] + ["types"]
    # A cycle doesn't stop the search.
    recipes["mypy"] = ["types"]
    assert problems(parse_dump(dump(recipes)), ALL_FEATURES) == ([], [])


def test_dependency_through_an_alias() -> None:
    justfile = Justfile({"a": ("x",), "b": ()}, {"x": "b"}, frozenset())
    assert justfile.reached("a") == {"b"}
    assert justfile.resolve("missing") == frozenset()
    assert justfile.reaches("a", "x")
    assert not justfile.reaches("missing", "b")


def test_omitted_recipes_and_dependencies() -> None:
    recipes = standard_recipes()
    del recipes["prose-check"]
    recipes["check"] = [name for name in recipes["check"] if name not in ("prose-check", "pyright")]
    settings = Settings(
        features=frozenset(config.FEATURES),
        omit=frozenset({"prose-check"}),
        omit_dependencies=(("check", frozenset({"pyright"})),),
    )
    assert problems(parse_dump(dump(recipes)), settings) == ([], [])


def test_features_decide_the_standard() -> None:
    recipes = standard_recipes()
    for name in (
        "build",
        "check-attestations",
        "smoke",
        "check-release",
        "screenshots",
        "screenshots-dir-check",
        "screenshots-post",
        "github-releases-check",
        "github-releases-bump",
        "templates-lint",
        "templates-fmt",
        "templates-fmt-check",
    ):
        del recipes[name]
    recipes["ci"] = ["lock-check", "sync", "check", "coverage"]
    for name in ("screenshots-dir-check", "templates-lint", "templates-fmt-check"):
        recipes["check"].remove(name)
    recipes["fix"].remove("templates-fmt")
    justfile = parse_dump(dump(recipes))
    assert problems(justfile, Settings()) == ([], [])
    found, missing = problems(justfile, Settings(features=frozenset({"pypi-publication"})))
    assert [recipe.name for recipe in missing] == ["build", "check-attestations", "smoke", "check-release"]
    assert "`ci` doesn't reach `smoke`." in found
    found, missing = problems(justfile, Settings(features=frozenset({"screenshots"})))
    assert [recipe.name for recipe in missing] == ["screenshots", "screenshots-dir-check", "screenshots-post"]
    assert found == [
        "There's no `screenshots` recipe or alias.",
        "There's no `screenshots-dir-check` recipe or alias.",
        "There's no `screenshots-post` recipe or alias.",
        "`check` doesn't reach `screenshots-dir-check`.",
    ]
    found, missing = problems(justfile, Settings(features=frozenset({config.GITHUB_RELEASES})))
    assert [recipe.name for recipe in missing] == ["github-releases-check", "github-releases-bump"]
    found, missing = problems(justfile, Settings(features=frozenset({"djlint"})))
    assert [recipe.name for recipe in missing] == ["templates-lint", "templates-fmt", "templates-fmt-check"]
    assert found == [
        "There's no `templates-lint` recipe or alias.",
        "There's no `templates-fmt` recipe or alias.",
        "There's no `templates-fmt-check` recipe or alias.",
        "`check` doesn't reach `templates-lint`.",
        "`check` doesn't reach `templates-fmt-check`.",
        "`fix` doesn't reach `templates-fmt`.",
    ]


def test_djlint_fix_needs_its_check() -> None:
    recipes = standard_recipes()
    recipes["check"].remove("templates-fmt-check")
    found, _ = problems(parse_dump(dump(recipes)), Settings())
    assert found == ["`fix` reaches `templates-fmt`, so `check` must reach `templates-fmt-check`."]


def test_github_releases_table_adds_its_recipes(tmp_path: Path) -> None:
    assert Settings.from_config(tmp_path).features == frozenset()
    (tmp_path / "pyproject.toml").write_text("[tool.repoutils.github-releases.tool]\nrepo = 'o/r'\n")
    assert Settings.from_config(tmp_path).features == {config.GITHUB_RELEASES}


def test_check_must_check_what_fix_fixes() -> None:
    recipes = standard_recipes()
    recipes["fix"].append("requirements-fix")
    recipes["check"].remove("requirements-check")
    # Omitting the dependency doesn't excuse it, as fix reaches requirements-fix.
    settings = Settings(
        features=frozenset(config.FEATURES), omit_dependencies=(("check", frozenset({"requirements-check"})),)
    )
    assert problems(parse_dump(dump(recipes)), settings)[0] == [
        "`fix` reaches `requirements-fix`, so `check` must reach `requirements-check`."
    ]
    # Without the omission, it's reported once.
    assert problems(parse_dump(dump(recipes)), ALL_FEATURES)[0] == ["`check` doesn't reach `requirements-check`."]


def test_missing_variable() -> None:
    justfile = parse_dump(dump(standard_recipes(), variables=("other",)))
    assert problems(justfile, ALL_FEATURES)[0] == ["There's no `repoutils` variable."]


@pytest.mark.parametrize(
    ("value", "runs"),
    [
        (SETUP_VALUE, True),
        # Options may follow, in the same string or another.
        (["call", "shell", ["concatenate", ["variable", "repoutils"], " git-config-setup --x"]], True),
        (
            [
                "call",
                "shell",
                ["concatenate", ["concatenate", ["variable", "repoutils"], " git-config-setup"], " --x"],
                "arg",
            ],
            True,
        ),
        (
            [
                "call",
                "shell",
                ["concatenate", "cd x && ", ["concatenate", ["variable", "repoutils"], "  git-config-setup"]],
            ],
            True,
        ),
        (["call", "shell", "uv run repoutils git-config-setup"], True),
        (["call", "shell", "uv run --only-group repoutils repoutils git-config-setup\n"], True),
        (["call", "shell", ["concatenate", ["variable", "repoutils"], " git-config-setups"]], False),
        (["call", "shell", ["concatenate", ["variable", "other"], " git-config-setup"]], False),
        (["call", "shell", ["concatenate", " git-config-setup", ["variable", "repoutils"]]], False),
        (["call", "shell", "uv run repoutils check-whitespace"], False),
        (["call", "env", "uv run repoutils git-config-setup"], False),
        (["call", "shell"], False),
        ("uv run repoutils git-config-setup", False),
        (None, False),
    ],
)
def test_runs_setup(value: object, runs: bool) -> None:
    assert runs_setup(value) is runs


def _shell(*parts: object) -> list[object]:
    expression = parts[0]
    for part in parts[1:]:
        expression = ["concatenate", expression, part]
    return ["call", "shell", expression]


@pytest.mark.parametrize(
    ("value", "values", "updates"),
    [
        (_shell("uv run repoutils git-config-setup"), {}, True),
        (_shell("uv  run --only-group repoutils repoutils git-config-setup"), {}, True),
        (_shell("uv run --frozen --only-group repoutils repoutils git-config-setup"), {}, False),
        (_shell("uv run --locked repoutils git-config-setup"), {}, False),
        (_shell("uv run --no-sync repoutils git-config-setup"), {}, False),
        (_shell("uv run --no-project python -m repoutils git-config-setup"), {}, False),
        # An option must be a word of its own.
        (_shell("uv run --frozen-x repoutils git-config-setup"), {}, True),
        (_shell("uv run repoutils git-config-setup --no-frozen"), {}, True),
        (_shell("uv run --frozen=x repoutils git-config-setup"), {}, True),
        (_shell("repoutils git-config-setup"), {}, False),
        # Each `uv run` needs its own option, before the next shell command.
        (_shell("echo --frozen; uv run repoutils git-config-setup"), {}, True),
        (_shell("uv run --frozen true && uv run repoutils git-config-setup"), {}, True),
        (_shell("uv run --frozen true || uv run --locked repoutils git-config-setup"), {}, False),
        (_shell("uv run --frozen true | uv run repoutils git-config-setup"), {}, True),
        (_shell("uv run\nuv run --frozen repoutils git-config-setup"), {}, True),
        (_shell("uv run"), {}, True),
        # Words as the shell splits them: quotes, comments, global options, variables set, overrides.
        (_shell('uv run "--frozen" repoutils git-config-setup'), {}, False),
        (_shell("uv run repoutils git-config-setup # add --frozen"), {}, True),
        (_shell("uv --quiet run repoutils git-config-setup"), {}, True),
        (_shell("uv --quiet run --frozen repoutils git-config-setup"), {}, False),
        (_shell("/usr/bin/uv run repoutils git-config-setup"), {}, True),
        (_shell("PYTHONPATH=src uv run repoutils git-config-setup"), {}, True),
        (_shell("uv run --frozen --no-frozen repoutils git-config-setup"), {}, True),
        (_shell("uv run --no-frozen --frozen repoutils git-config-setup"), {}, False),
        (_shell("uv run --locked --no-locked --no-sync repoutils git-config-setup"), {}, False),
        (_shell("uv run -- --frozen git-config-setup"), {}, True),
        (_shell("(uv run repoutils git-config-setup)"), {}, True),
        (_shell("uvx repoutils git-config-setup --frozen"), {}, False),
        (_shell("uv tool run repoutils git-config-setup"), {}, False),
        (_shell("env uv run repoutils git-config-setup"), {}, True),
        (_shell("env -u X Y=1 uv run repoutils git-config-setup"), {}, True),
        (_shell("command uv run --frozen repoutils git-config-setup"), {}, False),
        (_shell("env"), {}, False),
        (_shell("time -p /usr/bin/uv run repoutils git-config-setup"), {}, True),
        (_shell("uv --directory d run repoutils git-config-setup"), {}, True),
        (_shell("uv --quiet"), {}, False),
        (_shell("uv tool install x; uv run --frozen repoutils git-config-setup"), {}, False),
        # It can't split an unclosed quote.
        (_shell("uv run 'repoutils git-config-setup"), {}, False),
        (_shell("uvx run repoutils git-config-setup"), {}, False),
        # Through the repoutils variable, and a variable that it uses.
        (SETUP_VALUE, {"repoutils": "uv run --only-group repoutils repoutils"}, True),
        (SETUP_VALUE, {"repoutils": "uv run --frozen --only-group repoutils repoutils"}, False),
        (SETUP_VALUE, {"repoutils": "PYTHONPATH=src uv run --no-project python -m repoutils"}, False),
        (SETUP_VALUE, {"repoutils": ["concatenate", ["variable", "uv"], " repoutils"], "uv": "uv run"}, True),
        (_shell("uv run ", ["variable", "flags"], " repoutils git-config-setup"), {"flags": "--frozen"}, False),
        # A part it can't tell is a space, so it neither joins nor adds words.
        (SETUP_VALUE, {}, False),
        (_shell("uv", ["call", "env", "X"], "run repoutils git-config-setup"), {}, True),
        (SETUP_VALUE, {"repoutils": ["variable", "repoutils"]}, False),
        (_shell(["variable", 3], " uv run repoutils git-config-setup"), {}, True),
        (["call", "env", "uv run repoutils git-config-setup"], {}, False),
        ("uv run repoutils git-config-setup", {}, False),
    ],
)
def test_updates_lock(value: object, values: dict[str, object], updates: bool) -> None:
    assert updates_lock(value, values) is updates


def test_updates_lock_stops_on_huge_text() -> None:
    # Each variable uses the next twice, which would make text of 2**60 characters.
    values: dict[str, object] = {
        f"v{n}": ["concatenate", ["variable", f"v{n + 1}"], ["variable", f"v{n + 1}"]] for n in range(60)
    }
    values["v60"] = "uv run --frozen x; "
    # It can't read it all, so a `uv run` past the part it read could update the lock.
    assert updates_lock(_shell(["variable", "v0"], " repoutils git-config-setup"), values) is True


def test_the_standard_setup_never_updates_the_lock(tmp_path: Path) -> None:
    # The standard assignment, as just gives it, with a repoutils variable that would update the lock.
    (tmp_path / "justfile").write_text(f'repoutils := "uv run repoutils"\n\n{SETUP}', encoding="utf-8")
    (tmp_path / ".git-blame-ignore-revs").write_text("", encoding="utf-8")
    justfile = read_justfile("just", str(tmp_path / "justfile"))
    assert setup_problems(justfile, Settings()) == ([], False)
    assert justfile.values["repoutils"] == "uv run repoutils"


@pytest.mark.parametrize(
    ("body", "runs"),
    [
        ([["uv run repoutils actions-lock"]], True),
        ([["uv run repoutils actions-lock --allow-moved"]], True),
        ([[[["variable", "repoutils"]], " actions-lock"]], True),
        ([[[["variable", "repoutils"]], "  actions-lock --allow-moved"]], True),
        ([[[["concatenate", ["variable", "repoutils"], " actions-lock"]]]], True),
        ([["echo locking"], ["uv run repoutils actions-lock"]], True),
        ([["gh actions-lock"]], False),
        ([["uv run repoutils actions-lock-check"]], False),
        ([[[["variable", "other"]], " actions-lock"]], False),
        ([], False),
        (["not a line"], False),
        (None, False),
    ],
)
def test_runs_actions_lock(body: object, runs: bool) -> None:
    assert runs_actions_lock(body) is runs


def test_actions_lock_body_check() -> None:
    recipes = standard_recipes()
    bad = parse_dump(dump(recipes, bodies={"actions-lock": [["gh actions-lock"]]}))
    assert problems(bad, ALL_FEATURES) == (
        ["`actions-lock` doesn't run `repoutils actions-lock`."],
        [BY_NAME["actions-lock"]],
    )
    # A comment that names the command doesn't run it.
    commented = parse_dump(
        dump(recipes, bodies={"actions-lock": [["# uv run repoutils actions-lock"], ["@-  # repoutils actions-lock"]]})
    )
    assert problems(commented, ALL_FEATURES)[0] == ["`actions-lock` doesn't run `repoutils actions-lock`."]
    # Omitting actions-lock skips the body check too.
    omitted = Settings(
        features=frozenset(config.FEATURES),
        omit=frozenset({"actions-lock"}),
        omit_dependencies=(("fix", frozenset({"actions-lock"})),),
    )
    assert problems(bad, omitted) == ([], [])
    # Reaching a helper recipe that runs repoutils actions-lock counts.
    recipes["actions-lock"] = ["lock-helper"]
    recipes["lock-helper"] = []
    delegated = parse_dump(
        dump(recipes, bodies={"actions-lock": [], "lock-helper": [["uv run repoutils actions-lock"]]})
    )
    assert problems(delegated, ALL_FEATURES) == ([], [])


def test_setup_problems(tmp_path: Path) -> None:
    justfile = parse_dump(dump(standard_recipes(), eager=(["call", "shell", "true"],), source=tmp_path / "justfile"))
    assert setup_problems(justfile, ALL_FEATURES) == (
        [
            "There's no `eager` assignment that runs `repoutils git-config-setup`.",
            "There's no `.git-blame-ignore-revs` next to the justfile: create an empty one,"
            " which `check-blame-ignore-revs` accepts.",
        ],
        True,
    )
    # An empty file is enough.
    (tmp_path / ".git-blame-ignore-revs").write_text("")
    assert setup_problems(justfile, ALL_FEATURES)[0] == [
        "There's no `eager` assignment that runs `repoutils git-config-setup`."
    ]
    # Omitting the recipe that checks the file skips both checks.
    (tmp_path / ".git-blame-ignore-revs").unlink()
    assert setup_problems(justfile, Settings(omit=frozenset({"blame-ignore-revs-check"}))) == ([], False)


def test_setup_ignores_lazy_assignments() -> None:
    text = json.dumps(
        {
            "recipes": {},
            "aliases": {},
            "assignments": {"_": {"eager": False, "value": SETUP_VALUE}, "x": "not an object"},
            "source": str(ROOT / "justfile"),
        }
    )
    assert setup_problems(parse_dump(text), ALL_FEATURES)[1]


def test_text() -> None:
    settings = Settings(default_branch="master")
    header = "patch-coverage base='origin/master': coverage (diff-cover base)\n"
    assert header in settings.text(BY_NAME["patch-coverage"])
    assert settings.text(BY_NAME["ci"]).endswith("\nci: lock-check sync check coverage\n")
    assert ALL_FEATURES.text(BY_NAME["ci"]).endswith("\nci: lock-check sync check coverage build smoke\n")
    assert Settings(omit=frozenset({"pyright"})).text(BY_NAME["check"]).count("pyright") == 0
    # An omitted dependency isn't in the header, even one that's passed arguments.
    omitted = Settings(omit=frozenset({"coverage"}), omit_dependencies=(("patch-coverage", frozenset({"diff-cover"})),))
    assert omitted.text(BY_NAME["patch-coverage"]).endswith("\npatch-coverage base='origin/main':\n")


@pytest.mark.parametrize("branch", ["main", "release's", 'a"b\\c', "line\nbreak\ttab"])
def test_text_quotes_the_branch(tmp_path: Path, branch: str) -> None:
    # just reads the default back as origin/<branch>, whatever the branch has in it.
    path = tmp_path / "justfile"
    settings = Settings(default_branch=branch)
    path.write_text(f"coverage:\n\n{settings.text(BY_NAME['diff-cover'])}\n{settings.text(BY_NAME['patch-coverage'])}")
    command = ["just", "--justfile", str(path), "--dump", "--dump-format", "json"]
    recipes = json.loads(subprocess.run(command, capture_output=True, text=True, check=True).stdout)["recipes"]
    for name in ("diff-cover", "patch-coverage"):
        assert recipes[name]["parameters"][0]["default"] == f"origin/{branch}"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("{", "not JSON"),
        ("[]", "not a JSON object"),
        ('{"aliases": {}, "assignments": {}}', "'recipes' isn't an object"),
        ('{"recipes": {"a": {}}, "aliases": {}, "assignments": {}}', "recipe 'a' has no list of dependencies"),
        ('{"recipes": {"a": {"dependencies": [{}]}}}', "recipe 'a' has no list of dependencies"),
        ('{"recipes": {}, "aliases": {"a": 1}, "assignments": {}}', "alias 'a' has no target"),
        ('{"recipes": {}, "aliases": {}, "assignments": []}', "'assignments' isn't an object"),
        ('{"recipes": {}, "modules": {"m": 1}}', "module 'm' isn't an object"),
        ('{"recipes": {}, "modules": {"m": {"recipes": {"a": {}}}}}', "recipe 'm::a' has no list of dependencies"),
        ('{"recipes": {}, "aliases": {}, "assignments": {}}', "'source' isn't a string"),
        ('{"recipes": {}, "aliases": {}, "assignments": {}, "source": 1}', "'source' isn't a string"),
    ],
)
def test_parse_dump_rejects(text: str, message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        parse_dump(text)


@pytest.mark.parametrize(
    ("config_text", "message"),
    [
        ("[tool.repoutils]\nfeatures = ['pypi']\n", "[tool.repoutils] features has unknown 'pypi'"),
        ("[tool.repoutils]\nfeatures = 'pypi-publication'\n", "[tool.repoutils] features must be a list of strings"),
        ("[tool.repoutils.justfile]\nomit = ['nope']\n", "omit has 'nope', which aren't standard recipes"),
        ("[tool.repoutils.justfile]\nomit-dependencies = 1\n", "omit-dependencies must be a table"),
        (
            "[tool.repoutils.justfile]\nomit-dependencies = { lint = ['x'] }\n",
            "has 'lint', which isn't a standard recipe with dependencies",
        ),
        (
            "[tool.repoutils.justfile]\nomit-dependencies = { check = ['build'] }\n",
            "check has 'build', which aren't standard dependencies of check",
        ),
        (
            "[tool.repoutils.justfile]\nomit-dependencies = { check = 'pyright' }\n",
            "omit-dependencies check must be a list of strings",
        ),
    ],
)
def test_bad_settings(tmp_path: Path, config_text: str, message: str) -> None:
    (tmp_path / "pyproject.toml").write_text(config_text)
    with pytest.raises(config.ConfigError, match=re.escape(message)):
        Settings.from_config(tmp_path)


def test_settings_from_config(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.repoutils]\nfeatures = ['pypi-publication']\ndefault-branch = 'master'\n"
        "[tool.repoutils.justfile]\nomit = ['prose-check']\nomit-dependencies = { check = ['pyright'] }\n"
    )
    assert Settings.from_config(tmp_path) == Settings(
        frozenset({"pypi-publication"}),
        frozenset({"prose-check"}),
        (("check", frozenset({"pyright"})),),
        "master",
    )


def test_extras() -> None:
    recipes = standard_recipes()
    del recipes["sync"]
    recipes |= {"deploy": [], "tools::list": [], "install": []}
    justfile = parse_dump(dump(recipes, {"sync": "install", "d": "deploy", "fmt": "fmt"}))
    settings = Settings(omit=frozenset({"lint"}))
    assert extras(justfile, settings) == [
        "`build`, standard only with the `pypi-publication` feature",
        "`check-attestations`, standard only with the `pypi-publication` feature",
        "`check-release`, standard only with the `pypi-publication` feature",
        "`deploy`",
        "`github-releases-bump`, standard only with a table in [tool.repoutils.github-releases]",
        "`github-releases-check`, standard only with a table in [tool.repoutils.github-releases]",
        "`lint`, which [tool.repoutils.justfile] omit lists",
        "`screenshots`, standard only with the `screenshots` feature",
        "`screenshots-dir-check`, standard only with the `screenshots` feature",
        "`screenshots-post`, standard only with the `screenshots` feature",
        "`smoke`, standard only with the `pypi-publication` feature",
        "`templates-fmt`, standard only with the `djlint` feature",
        "`templates-fmt-check`, standard only with the `djlint` feature",
        "`templates-lint`, standard only with the `djlint` feature",
        "`tools::list`",
        "alias `d` of `deploy`",
    ]
    assert extras(justfile, ALL_FEATURES) == ["`deploy`", "`tools::list`", "alias `d` of `deploy`"]


def test_extras_with_ambiguous_and_module_aliases() -> None:
    recipes = standard_recipes()
    del recipes["sync"]
    recipes |= {"tools::install": [], "other::install": [], "tools::deploy": []}
    module = {
        "recipes": {"deploy": {"dependencies": []}},
        "aliases": {"d": {"target": "deploy"}},
    }
    data = json.loads(dump(recipes, {"sync": "install"}))
    data["modules"] = {"tools": module, "other": {"recipes": {}}}
    data["recipes"] = {name: recipe for name, recipe in data["recipes"].items() if "::" not in name}
    data["modules"]["tools"]["recipes"]["install"] = {"dependencies": []}
    data["modules"]["other"]["recipes"]["install"] = {"dependencies": []}
    justfile = parse_dump(json.dumps(data))
    assert justfile.module_aliases == {"tools::d": "tools::deploy"}
    assert extras(justfile, ALL_FEATURES) == [
        "`other::install`, which the alias `sync` may name",
        "`tools::deploy`",
        "`tools::install`, which the alias `sync` may name",
        "alias `tools::d` of `tools::deploy`",
    ]


@pytest.mark.parametrize("module", [{"recipes": {}, "aliases": {"d": {}}}, {"recipes": {}, "aliases": []}])
def test_bad_module_alias(module: dict[str, object]) -> None:
    data = json.loads(dump(standard_recipes()))
    data["modules"] = {"tools": module}
    with pytest.raises(ValueError, match="alias"):
        parse_dump(json.dumps(data))


def test_repoutils_own_justfile_has_nothing_beyond_the_standard() -> None:
    assert extras(read_justfile("just", str(ROOT / "justfile")), Settings.from_config(ROOT)) == []


@pytest.mark.parametrize("missing", [False, True])
def test_main_lists_extras(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], missing: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    recipes = standard_recipes()
    (tmp_path / "dump.json").write_text(dump(recipes))
    just = fake_just(tmp_path, f"cat {tmp_path / 'dump.json'}")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.repoutils]\nfeatures = ["pypi-publication", "screenshots", "djlint"]\n'
        "[tool.repoutils.github-releases.tool]\nrepo = 'o/r'\n"
    )
    assert main(just, show_extras=True) == 0
    assert capsys.readouterr().out.endswith("\nThe justfile has nothing beyond the standard.\n")
    if missing:
        del recipes["sync"]
    (tmp_path / "dump.json").write_text(dump(recipes | {"deploy": []}))
    assert main(just) == (1 if missing else 0)
    assert "deploy" not in capsys.readouterr().out
    # The extras never change the exit code, which the problems decide.
    assert main(just, show_extras=True) == (1 if missing else 0)
    assert capsys.readouterr().out.endswith("\nThe justfile has more than the standard:\n- `deploy`\n")


def fake_just(tmp_path: Path, script: str) -> str:
    path = tmp_path / "just"
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(0o755)
    return str(path)


@pytest.mark.parametrize("exit_zero", [False, True])
def test_main_reports_and_prints_missing_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], exit_zero: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    recipes = standard_recipes()
    del recipes["sync"]
    (tmp_path / "dump.json").write_text(dump(recipes))
    just = fake_just(tmp_path, f"cat {tmp_path / 'dump.json'}")
    assert main(just, exit_zero) == (0 if exit_zero else 1)
    out = capsys.readouterr().out
    assert "- There's no `sync` recipe or alias.\n" in out
    assert "\n# Sync dependencies (including dev group)\nsync:\n    uv sync --group dev\n" in out
    assert "omit-dependencies" in out
    assert "eager" not in out


def test_main_prints_the_setup_for_one_that_updates_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    text = dump(standard_recipes())
    data = json.loads(text)
    data["assignments"]["repoutils"]["value"] = "uv run --only-group repoutils repoutils"
    (tmp_path / "dump.json").write_text(json.dumps(data))
    assert main(fake_just(tmp_path, f"cat {tmp_path / 'dump.json'}")) == 1
    out = capsys.readouterr().out
    assert (
        "- The `eager` assignment that runs `repoutils git-config-setup` runs `uv run` without `--frozen`,"
        " `--locked`, `--no-project` or `--no-sync`, so it can update a stale `uv.lock`"
        " before `just lock-check` checks it.\n"
    ) in out
    assert "no `eager` assignment" not in out
    assert f"\nThe standard eager assignment, to paste into the justfile:\n\n{SETUP}\nList " in out


def test_main_prints_the_missing_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "dump.json").write_text(dump(standard_recipes(), eager=()))
    assert main(fake_just(tmp_path, f"cat {tmp_path / 'dump.json'}")) == 1
    out = capsys.readouterr().out
    assert "- There's no `eager` assignment that runs `repoutils git-config-setup`.\n" in out
    assert f"\nThe standard eager assignment, to paste into the justfile:\n\n{SETUP}\nList " in out
    assert "missing recipes" not in out


@pytest.mark.parametrize("exit_zero", [False, True])
@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("echo oops >&2; exit 3", "failed (exit 3): oops"),
        ("echo '{'", "can't read the output of `"),
        (None, "can't run "),
    ],
)
def test_main_fails_when_just_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    script: str | None,
    message: str,
    exit_zero: bool,
) -> None:
    # --exit-zero doesn't forgive a justfile the command couldn't read.
    monkeypatch.chdir(tmp_path)
    just = str(tmp_path / "missing") if script is None else fake_just(tmp_path, script)
    assert main(just, exit_zero) == 1
    assert message in capsys.readouterr().err


def test_dump_runs_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # just --dump evaluates no assignment, eager and backtick ones included.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "justfile").write_text(
        "repoutils := 'x'\neager _ := shell('touch eager')\nlater := `touch backtick`\n\n"
        "# Check\ncheck: fmt-check\n\nfmt-check:\n    touch body\n\nalias c := check\n"
    )
    assert main() == 1
    assert sorted(path.name for path in tmp_path.iterdir()) == ["justfile"]


def test_main_prints_no_text_when_no_recipe_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "dump.json").write_text(dump(standard_recipes(), variables=()))
    assert main(fake_just(tmp_path, f"cat {tmp_path / 'dump.json'}")) == 1
    out = capsys.readouterr().out
    assert "- There's no `repoutils` variable.\n" in out
    assert "standard text" not in out


def test_main_checks_the_justfile_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Only the justfile given has a default recipe, and the current directory has no justfile.
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "my.just").write_text("repoutils := 'x'\n\ndefault:\n    echo\n")
    monkeypatch.chdir(tmp_path)
    # Not next to the justfile, so it doesn't count.
    (tmp_path / ".git-blame-ignore-revs").write_text("")
    assert main(justfile_path=str(tmp_path / "other" / "my.just"), exit_zero=True) == 0
    out = capsys.readouterr().out
    assert "There's no `default`" not in out
    assert "There's no `sync` recipe or alias." in out
    # .git-blame-ignore-revs must be next to the justfile, not in the current directory.
    assert "There's no `.git-blame-ignore-revs` next to the justfile" in out
    (tmp_path / "other" / ".git-blame-ignore-revs").write_text("")
    assert main(justfile_path=str(tmp_path / "other" / "my.just"), exit_zero=True) == 0
    assert "next to the justfile" not in capsys.readouterr().out
