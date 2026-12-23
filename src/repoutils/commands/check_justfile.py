"""Check that the justfile has the standard recipes, and that check, fix, ci and patch-coverage reach the standard ones.

It reads the justfile in the current directory (or the one ``--justfile``
names) with ``just --dump --dump-format json``, which evaluates no assignment,
not even ``shell()`` or an ``eager`` one, so it runs nothing from the
justfile. That output includes the recipes of any ``import``. The settings
always come from the current directory's ``pyproject.toml``, even with
``--justfile``. It checks that:

- every standard recipe exists, as a recipe or an alias.
- ``check``, ``fix``, ``ci`` and ``patch-coverage`` reach their standard
  dependencies, directly or through other recipes.
- if ``fix`` reaches a recipe that fixes something, such as ``fmt``,
  ``check`` reaches the recipe that checks it, such as ``fmt-check``.
- a ``repoutils`` variable exists, whatever its value.
- an ``eager`` assignment runs ``repoutils git-config-setup`` with ``shell()``,
  so every recipe run sets up the repository's local Git config.
- no such assignment runs ``uv run`` without ``--frozen``, ``--locked``,
  ``--no-project`` or ``--no-sync``, through the ``repoutils`` variable or
  not, as just evaluates it before any recipe, and ``uv run`` would update a
  stale ``uv.lock`` before ``lock-check`` checks it.
- ``.git-blame-ignore-revs`` exists next to the justfile, as
  ``git-config-setup`` points ``git blame`` at it and the
  ``blame-ignore-revs-check`` recipe checks it.
- ``actions-lock`` (unless omitted) runs ``repoutils actions-lock``, so it
  relocks when an incremental ``gh actions-lock`` fails ``--verify``.

It doesn't compare any other recipe's body or doc comment with the standard
one, as a project may have a reason to change them. For each missing recipe,
and for an ``actions-lock`` that doesn't run ``repoutils actions-lock``, it
prints the standard text, ready to paste, and the same for a missing eager
assignment or one that can update ``uv.lock``.

Which recipes are standard depends on the features in ``[tool.repoutils]
features``: ``pypi-publication`` adds ``build``, ``check-attestations``,
``smoke`` and ``check-release`` (and ``ci``'s dependencies on ``build`` and
``smoke``), and ``screenshots`` adds ``screenshots-dir-check`` (and
``check``'s dependency on it), ``screenshots-post`` and ``screenshots``, and
``djlint`` adds ``templates-lint`` and ``templates-fmt-check`` (and ``check``'s
dependencies on them) and ``templates-fmt`` (and ``fix``'s dependency on it). A
table in ``[tool.repoutils.github-releases]`` adds ``github-releases-check``
and ``github-releases-bump``.
``[tool.repoutils.justfile]`` lists the standard recipes (``omit``) and
dependencies (``omit-dependencies``) the project leaves out on purpose.
Omitting ``blame-ignore-revs-check`` also skips the checks of the eager
assignment and of ``.git-blame-ignore-revs``, as ``git-config-setup`` only
points ``git blame`` at that file.

With ``--extras``, it also lists what the justfile has beyond the standard:
each recipe that isn't standard for the project (a module's by its path, such
as ``tools::list``), and each alias whose own name isn't standard. A recipe
that a standard alias surely names counts as standard, and one that it may
name is listed as such. The list never fails the command.

With ``--exit-zero``, it reports what breaks the standard but exits 0. It
still exits 1 if it can't run ``just`` or read its output, or if a setting is
bad.
"""

import argparse
import itertools
import json
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from repoutils import config
from repoutils.docstrings import summary
from repoutils.justfile_standard import (
    BASE,
    BY_NAME,
    FIX_CHECK_PAIRS,
    IGNORE_REVS,
    RECIPES,
    SETUP,
    VARIABLE,
    Recipe,
)

WHERE = "[tool.repoutils.justfile]"


@dataclass(frozen=True)
class Justfile:
    """What the command reads from ``just --dump``: each recipe's dependencies, the aliases and the variables.

    A module's recipes are under their path, such as ``tools::list``, with
    their dependencies given by path too. eager is the value of each
    ``eager`` assignment, as an expression in the dump's JSON, and path is
    the justfile's own path. values is each assignment's value, by name.
    """

    recipes: dict[str, tuple[str, ...]]
    aliases: dict[str, str]
    variables: frozenset[str]
    eager: tuple[Any, ...] = ()
    path: Path = Path("justfile")
    bodies: dict[str, Any] = field(default_factory=dict)
    # The aliases of modules, by path (such as ``tools::d``), each with its target's path.
    module_aliases: dict[str, str] = field(default_factory=dict)
    values: dict[str, Any] = field(default_factory=dict)

    def resolve(self, name: str) -> frozenset[str]:
        """The recipes that name may be, as a recipe or an alias, which is none if it's neither.

        just gives an alias's target as only the recipe's own name, without its
        module's path, so an alias may be any recipe of that name, at the top
        or in a module. The check counts it as each of them, rather than fail
        a justfile for an alias it can't place.
        """
        if name in self.recipes:
            return frozenset({name})
        target = self.aliases.get(name)
        if target is None:
            return frozenset()
        return frozenset(path for path in self.recipes if path == target or path.endswith(f"::{target}"))

    def _resolve(self, name: str, definite: bool) -> frozenset[str]:
        """As resolve, but none for an alias that may be more than one recipe if definite."""
        recipes = self.resolve(name)
        return frozenset() if definite and len(recipes) > 1 else recipes

    def reached(self, name: str, definite: bool = False) -> set[str]:
        """The recipes that the recipe name runs first or after, directly or through others.

        If definite, only those it surely runs, not through an alias that may be more than one recipe.
        """
        seen: set[str] = set()
        todo = [dependency for start in self._resolve(name, definite) for dependency in self.recipes[start]]
        while todo:
            for recipe in self._resolve(todo.pop(), definite) - seen:
                seen.add(recipe)
                todo.extend(self.recipes[recipe])
        return seen

    def reaches(self, name: str, dependency: str, definite: bool = False) -> bool:
        """Whether running name runs dependency, as name itself (if name is an alias) or before or after it."""
        runs = self._resolve(name, definite) | self.reached(name, definite)
        return bool(self._resolve(dependency, definite) & runs)


# The rest of a string that follows the repoutils variable to run git-config-setup,
# and a string that runs it all by itself.
_SETUP_ARGS_RE = re.compile(r"\s+git-config-setup(\s|$)")
_SETUP_COMMAND_RE = re.compile(r"\brepoutils\s+git-config-setup(\s|$)")
# The options that stop `uv run` updating uv.lock, each with the option that undoes it, if any.
_NO_LOCK_UPDATE = {"--frozen": "--no-frozen", "--locked": "--no-locked", "--no-project": None, "--no-sync": None}
# The commands that run the command that follows them.
_WRAPPERS = frozenset({"command", "env", "exec", "nice", "nohup", "time"})
# The characters that end a shell command, for shlex, which also splits on them.
_COMMAND_ENDS = "();<>|&\n"
_ACTIONS_LOCK_ARGS_RE = re.compile(r"\s+actions-lock(\s|$)")
_ACTIONS_LOCK_COMMAND_RE = re.compile(r"\brepoutils\s+actions-lock(\s|$)")
# A recipe line that is a shell comment, after any of just's `@` and `-` prefixes.
_COMMENT_RE = re.compile(r"[@\-\s]*#")


def _parts(expression: Any) -> list[Any]:
    """The expressions that expression concatenates, in order, or just expression if it's no concatenation."""
    if isinstance(expression, list) and len(expression) == 3 and expression[0] == "concatenate":
        return [*_parts(expression[1]), *_parts(expression[2])]
    return [expression]


def _runs_command(parts: list[Any], command_re: re.Pattern[str], args_re: re.Pattern[str]) -> bool:
    if any(isinstance(part, str) and command_re.search(part) for part in parts):
        return True
    return any(
        first == ["variable", VARIABLE] and isinstance(second, str) and args_re.match(second)
        for first, second in itertools.pairwise(parts)
    )


def runs_setup(value: Any) -> bool:
    """Whether an assignment's value, as the dump gives it, runs ``repoutils git-config-setup`` with ``shell()``.

    It matches loosely: the command may be the ``repoutils`` variable followed
    by a string that starts with `` git-config-setup``, or a string of its own,
    such as ``'uv run repoutils git-config-setup'``, and options may follow.
    """
    if not (isinstance(value, list) and len(value) >= 3 and value[:2] == ["call", "shell"]):
        return False
    return _runs_command(_parts(value[2]), _SETUP_COMMAND_RE, _SETUP_ARGS_RE)


# The most text that _text gives, so that variables that each use another twice can't make it huge.
_MAX_TEXT = 65536


def _text(expression: Any, values: dict[str, Any], seen: frozenset[str] = frozenset()) -> str:
    """The text of expression, with each variable's value, and a space for each part it can't tell.

    It stops once the text is longer than _MAX_TEXT characters, which
    updates_lock counts as a command that can update the lock.
    """
    if isinstance(expression, str):
        return expression
    if isinstance(expression, list) and len(expression) == 2 and expression[0] == "variable":
        name = expression[1]
        if isinstance(name, str) and name in values and name not in seen:
            return _text(values[name], values, seen | {name})
        return " "
    parts = _parts(expression)
    if len(parts) > 1:
        text = ""
        for part in parts:
            text += _text(part, values, seen)
            if len(text) > _MAX_TEXT:
                break
        return text
    return " "


def updates_lock(value: Any, values: dict[str, Any]) -> bool:
    """Whether an assignment's value that runs ``shell()`` runs ``uv run`` in a way that can update ``uv.lock``.

    It reads the command, with the value of each variable it uses, as the
    shell would split it into words, without comments. Each shell command
    that runs ``uv run`` can update it, unless
    one of its words after ``uv`` is ``--frozen``, ``--locked``,
    ``--no-project`` or ``--no-sync``, and no later ``--no-frozen`` or
    ``--no-locked`` undoes it. A command may start with variables it sets and
    with ``env`` or another command that runs it. A command it can't split
    counts as running no ``uv run``, and one too long to read as running one.
    """
    if not (isinstance(value, list) and len(value) >= 3 and value[:2] == ["call", "shell"]):
        return False
    command = _text(value[2], values)
    if len(command) > _MAX_TEXT:
        return True
    return any(_run_updates_lock(words) for words in _shell_commands(command))


def _shell_commands(text: str) -> list[list[str]]:
    """The words of each shell command in text, as the shell splits it, or none if it can't be split."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=_COMMAND_ENDS)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    commands: list[list[str]] = [[]]
    try:
        for token in lexer:
            if token and all(char in _COMMAND_ENDS for char in token):
                commands.append([])
            else:
                commands[-1].append(token)
    except ValueError:
        return []
    return commands


def _is_uv(word: str) -> bool:
    return word.rsplit("/", 1)[-1] == "uv"


def _is_run(words: list[str]) -> bool:
    """Whether uv's subcommand, in the words that follow ``uv``, is ``run``.

    A word that follows an option may be the option's value, such as the
    directory in ``uv --directory d run``, so it is skipped.
    """
    previous = ""
    for word in words:
        if word == "run":
            return True
        if not word.startswith("-") and not previous.startswith("-"):
            return False
        previous = word
    return False


def _run_updates_lock(words: list[str]) -> bool:
    """Whether a shell command's words run ``uv run`` without an option that stops it updating uv.lock."""
    # Skip the variables the command sets, such as PYTHONPATH=src.
    while words and "=" in words[0] and not words[0].startswith("-"):
        words = words[1:]
    # After a command that runs the rest, such as `env -u X`, uv may follow any options.
    if words and words[0] in _WRAPPERS:
        words = next((words[i:] for i, word in enumerate(words) if _is_uv(word)), [])
    if not words or not _is_uv(words[0]) or not _is_run(words[1:]):
        return False
    safe: set[str] = set()
    for word in words[1:]:
        if word == "--":
            break
        if word in _NO_LOCK_UPDATE:
            safe.add(word)
        safe -= {option for option, undo in _NO_LOCK_UPDATE.items() if undo == word}
    return not safe


def runs_actions_lock(body: Any) -> bool:
    """Whether a recipe's body, as the dump gives it, runs ``repoutils actions-lock``.

    Matches loosely, like ``runs_setup``: a line may contain ``repoutils
    actions-lock`` as text (such as ``uv run repoutils actions-lock``) or the
    ``repoutils`` variable followed by `` actions-lock``, and options may
    follow. A line that is only a shell comment doesn't count.
    """
    if not isinstance(body, list):
        return False
    for line in body:
        if not isinstance(line, list) or (line and isinstance(line[0], str) and _COMMENT_RE.match(line[0])):
            continue
        parts: list[Any] = []
        for fragment in line:
            if isinstance(fragment, list) and len(fragment) == 1:
                parts.extend(_parts(fragment[0]))
            else:
                parts.append(fragment)
        if _runs_command(parts, _ACTIONS_LOCK_COMMAND_RE, _ACTIONS_LOCK_ARGS_RE):
            return True
    return False


def _table(dump: dict[str, Any], key: str, default: dict[str, Any] | None = None) -> dict[str, Any]:
    value = dump.get(key, default)
    if not isinstance(value, dict):
        raise ValueError(f"{key!r} isn't an object")
    return value


def _aliases(module: dict[str, Any], prefix: str = "") -> dict[str, str]:
    """The aliases of module, by name, each with its target, raising ValueError if one has none."""
    aliases: dict[str, str] = {}
    # The justfile itself always has the table, and only a module may leave it out.
    for name, alias in _table(module, "aliases", {} if prefix else None).items():
        target = alias.get("target") if isinstance(alias, dict) else None
        if not isinstance(target, str):
            raise ValueError(f"alias {prefix + name!r} has no target")
        aliases[name] = target
    return aliases


def _add_recipes(
    module: Any,
    prefix: str,
    recipes: dict[str, tuple[str, ...]],
    bodies: dict[str, Any],
    module_aliases: dict[str, str] | None = None,
) -> None:
    """Add the recipes of module, and of the modules it has, to recipes and bodies, by path,
    and the aliases of the modules it has to module_aliases.

    prefix is the module's path and ``::``, or empty for the justfile itself.
    """
    if not isinstance(module, dict):
        raise ValueError(f"module {prefix.removesuffix('::')!r} isn't an object")
    for name, recipe in _table(module, "recipes").items():
        dependencies = recipe.get("dependencies") if isinstance(recipe, dict) else None
        if not isinstance(dependencies, list) or not all(
            isinstance(dependency, dict) and isinstance(dependency.get("recipe"), str) for dependency in dependencies
        ):
            raise ValueError(f"recipe {prefix + name!r} has no list of dependencies")
        # A dependency's path is relative to the module the recipe is in.
        recipes[prefix + name] = tuple(prefix + dependency["recipe"] for dependency in dependencies)
        bodies[prefix + name] = recipe.get("body", [])
    if prefix and module_aliases is not None:
        # An alias's target is relative to the module the alias is in.
        module_aliases.update({prefix + name: prefix + target for name, target in _aliases(module, prefix).items()})
    for name, submodule in _table(module, "modules", {}).items():
        _add_recipes(submodule, f"{prefix}{name}::", recipes, bodies, module_aliases)


def parse_dump(text: str) -> Justfile:
    """The Justfile in the JSON of ``just --dump --dump-format json``, raising ValueError if it isn't that."""
    try:
        dump = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"not JSON: {error}") from None
    if not isinstance(dump, dict):
        raise ValueError("not a JSON object")
    recipes: dict[str, tuple[str, ...]] = {}
    bodies: dict[str, Any] = {}
    module_aliases: dict[str, str] = {}
    _add_recipes(dump, "", recipes, bodies, module_aliases)
    aliases = _aliases(dump)
    assignments = _table(dump, "assignments")
    eager = tuple(
        assignment.get("value")
        for assignment in assignments.values()
        if isinstance(assignment, dict) and assignment.get("eager") is True
    )
    values = {name: assignment.get("value") for name, assignment in assignments.items() if isinstance(assignment, dict)}
    source = dump.get("source")
    if not isinstance(source, str):
        raise ValueError("'source' isn't a string")
    return Justfile(recipes, aliases, frozenset(assignments), eager, Path(source), bodies, module_aliases, values)


def read_justfile(just: str, path: str | None = None) -> Justfile:
    """The justfile at path, or else the one ``just`` finds from the current directory, as ``just --dump`` gives it,
    raising RuntimeError if that fails."""
    command = [just, *(["--justfile", path] if path else []), "--dump", "--dump-format", "json"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as error:
        raise RuntimeError(f"can't run {just}: {error}") from None
    if result.returncode != 0:
        raise RuntimeError(f"`{' '.join(command)}` failed (exit {result.returncode}): {result.stderr.strip()}")
    try:
        return parse_dump(result.stdout)
    except ValueError as error:
        raise RuntimeError(f"can't read the output of `{' '.join(command)}`: {error}") from None


def just_string(value: str) -> str:
    """value as a just string: in single quotes, which take no escapes, unless value has a quote or line break."""
    if not any(char in value for char in "'\n\r"):
        return f"'{value}'"
    escapes = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}
    return '"' + "".join(escapes.get(char, char) for char in value) + '"'


@dataclass(frozen=True)
class Settings:
    features: frozenset[str] = frozenset()
    omit: frozenset[str] = frozenset()
    omit_dependencies: tuple[tuple[str, frozenset[str]], ...] = ()
    default_branch: str = "main"

    @classmethod
    def from_config(cls, root: Path = Path()) -> "Settings":
        table = config.section("justfile", root)
        omit = config.string_list(table, "omit", [], WHERE)
        unknown = sorted(set(omit) - set(BY_NAME))
        if unknown:
            raise config.ConfigError(f"{WHERE} omit has {', '.join(map(repr, unknown))}, which aren't standard recipes")
        value = table.get("omit-dependencies", {})
        if not isinstance(value, dict):
            raise config.ConfigError(f"{WHERE} omit-dependencies must be a table")
        omit_dependencies: list[tuple[str, frozenset[str]]] = []
        for name in value:
            where = f"{WHERE} omit-dependencies"
            recipe = BY_NAME.get(name)
            if recipe is None or not recipe.dependencies:
                raise config.ConfigError(f"{where} has {name!r}, which isn't a standard recipe with dependencies")
            dependencies = config.string_list(value, name, [], where)
            unknown = sorted(set(dependencies) - set(recipe.dependencies))
            if unknown:
                raise config.ConfigError(
                    f"{where} {name} has {', '.join(map(repr, unknown))}, which aren't standard dependencies of {name}"
                )
            omit_dependencies.append((name, frozenset(dependencies)))
        return cls(
            config.project_features(root), frozenset(omit), tuple(omit_dependencies), config.default_branch(root)
        )

    def standard(self) -> list[Recipe]:
        """The standard recipes for the project's features, but for those it omits."""
        return [
            recipe
            for recipe in RECIPES
            if (recipe.feature is None or recipe.feature in self.features) and recipe.name not in self.omit
        ]

    def dependencies(self, recipe: Recipe) -> list[str]:
        """The standard dependencies that recipe must reach in this project."""
        names = {standard.name for standard in self.standard()}
        omitted = dict(self.omit_dependencies).get(recipe.name, frozenset())
        return [name for name in recipe.dependencies if name in names and name not in omitted]

    def text(self, recipe: Recipe) -> str:
        """recipe's standard text, for this project."""
        text = recipe.text
        if recipe.aggregate:
            calls = dict(recipe.calls)
            dependencies = "".join(f" {calls.get(name, name)}" for name in self.dependencies(recipe))
            text += f"{recipe.name}{recipe.parameters}:{dependencies}\n"
        return text.replace(BASE, just_string(f"origin/{self.default_branch}"))


def problems(justfile: Justfile, settings: Settings) -> tuple[list[str], list[Recipe]]:
    """What in the justfile breaks the standard, and the standard recipes it lacks or must replace."""
    found: list[str] = []
    missing: list[Recipe] = []
    standard = settings.standard()
    for recipe in standard:
        if not justfile.resolve(recipe.name):
            found.append(f"There's no `{recipe.name}` recipe or alias.")
            missing.append(recipe)
    unreached: set[tuple[str, str]] = set()
    for recipe in standard:
        if not justfile.resolve(recipe.name):
            continue
        for dependency in settings.dependencies(recipe):
            if not justfile.reaches(recipe.name, dependency):
                found.append(f"`{recipe.name}` doesn't reach `{dependency}`.")
                unreached.add((recipe.name, dependency))
    # A check that's missing, even on purpose, reaches no checker.
    if justfile.resolve("fix"):
        for fixer, checker in FIX_CHECK_PAIRS:
            if (
                # A pair is only required when fix surely runs the fixer, so
                # an alias that just can't place never adds a requirement.
                justfile.reaches("fix", fixer, definite=True)
                and ("check", checker) not in unreached
                and not justfile.reaches("check", checker)
            ):
                found.append(f"`fix` reaches `{fixer}`, so `check` must reach `{checker}`.")
    if VARIABLE not in justfile.variables:
        found.append(f"There's no `{VARIABLE}` variable.")
    if "actions-lock" not in settings.omit and justfile.resolve("actions-lock"):
        targets = justfile.resolve("actions-lock") | justfile.reached("actions-lock")
        if not any(runs_actions_lock(justfile.bodies.get(name)) for name in targets):
            found.append("`actions-lock` doesn't run `repoutils actions-lock`.")
            missing.append(BY_NAME["actions-lock"])
    return found, missing


def setup_problems(justfile: Justfile, settings: Settings) -> tuple[list[str], bool]:
    """What in the justfile's Git setup breaks the standard, and whether to print the standard eager assignment,
    as the justfile lacks one or has one that can update ``uv.lock``.

    Both checks are skipped if the project omits ``blame-ignore-revs-check``.
    """
    if "blame-ignore-revs-check" in settings.omit:
        return [], False
    found: list[str] = []
    setups = [value for value in justfile.eager if runs_setup(value)]
    if not setups:
        found.append(f"There's no `eager` assignment that runs `{VARIABLE} git-config-setup`.")
    updating = any(updates_lock(value, justfile.values) for value in setups)
    if updating:
        found.append(
            f"The `eager` assignment that runs `{VARIABLE} git-config-setup` runs `uv run` without `--frozen`,"
            " `--locked`, `--no-project` or `--no-sync`, so it can update a stale `uv.lock`"
            " before `just lock-check` checks it."
        )
    print_setup = not setups or updating
    if not (justfile.path.parent / IGNORE_REVS).is_file():
        found.append(
            f"There's no `{IGNORE_REVS}` next to the justfile: create an empty one,"
            " which `check-blame-ignore-revs` accepts."
        )
    return found, print_setup


def extras(justfile: Justfile, settings: Settings) -> list[str]:
    """What the justfile has beyond the standard: the recipes that aren't standard for the
    project, and the aliases whose own names aren't standard, a module's by path.

    A recipe that a standard name's alias surely names is standard. One that such an alias
    may name, as just gives an alias's target without its module's path, is listed as such.
    """
    standard = {recipe.name for recipe in settings.standard()}
    covered: set[str] = set()
    maybe: dict[str, str] = {}
    for name in standard:
        recipes = justfile.resolve(name)
        if len(recipes) == 1:
            covered |= recipes
        else:
            maybe.update(dict.fromkeys(recipes, name))
    found: list[str] = []
    for path in sorted(set(justfile.recipes) - covered):
        recipe = BY_NAME.get(path)
        if path in maybe:
            why = f", which the alias `{maybe[path]}` may name"
        elif recipe is None:
            why = ""
        elif recipe.name in settings.omit:
            why = f", which {WHERE} omit lists"
        elif recipe.feature == config.GITHUB_RELEASES:
            why = f", standard only with a table in [tool.repoutils.{config.GITHUB_RELEASES}]"
        else:
            why = f", standard only with the `{recipe.feature}` feature"
        found.append(f"`{path}`{why}")
    aliases = {name: target for name, target in justfile.aliases.items() if name not in standard}
    found += [
        f"alias `{name}` of `{target}`" for name, target in sorted({**aliases, **justfile.module_aliases}.items())
    ]
    return found


def _print_extras(found: list[str]) -> None:
    if not found:
        print("\nThe justfile has nothing beyond the standard.")
        return
    print("\nThe justfile has more than the standard:")
    for extra in found:
        print(f"- {extra}")


def main(
    just: str = "just", exit_zero: bool = False, justfile_path: str | None = None, show_extras: bool = False
) -> int:
    settings = Settings.from_config()
    try:
        justfile = read_justfile(just, justfile_path)
    except RuntimeError as error:
        print(f"repoutils check-justfile: {error}", file=sys.stderr)
        return 1
    found, missing = problems(justfile, settings)
    more, print_setup = setup_problems(justfile, settings)
    found += more
    if not found:
        print("The justfile has the standard recipes, dependencies and Git setup.")
        if show_extras:
            _print_extras(extras(justfile, settings))
        return 0
    print("The justfile breaks the standard:")
    for problem in found:
        print(f"- {problem}")
    if missing:
        print("\nThe standard text of the missing or outdated recipes, to paste into the justfile:")
        for recipe in missing:
            print(f"\n{settings.text(recipe)}", end="")
    if print_setup:
        print(f"\nThe standard eager assignment, to paste into the justfile:\n\n{SETUP}", end="")
    print(
        f"\nList a standard recipe the project leaves out on purpose in {WHERE} omit,"
        " and a standard dependency in omit-dependencies."
    )
    if show_extras:
        _print_extras(extras(justfile, settings))
    return 0 if exit_zero else 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-justfile", description=summary(__doc__))
    parser.add_argument("--just", default="just", help="the just to run (default: just, from the PATH)")
    parser.add_argument(
        "--justfile", help="the justfile to check (default: the one just finds from the current directory)"
    )
    parser.add_argument(
        "--exit-zero",
        action="store_true",
        help="report, but exit 0 even if the justfile breaks the standard (not if it can't be read)",
    )
    parser.add_argument(
        "--extras",
        action="store_true",
        help="also list the recipes and aliases that the justfile has beyond the standard",
    )
    args = parser.parse_args(argv)
    return main(args.just, args.exit_zero, args.justfile, args.extras)
