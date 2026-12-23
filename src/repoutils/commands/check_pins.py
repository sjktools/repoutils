"""Check that every workflow or local composite action step that installs uv
or just pins the version the project requires: pyproject.toml's [tool.uv]
required-version minimum and the justfile's minimum-version. That covers a
step that uses repoutils' prepare-publish, setup-uv-just or take-screenshots
action, which install both, or its build-dist action, which installs uv, and a local
composite action's input that a step's version comes from, through its
default and any step that uses the action and sets the input. A Dockerfile's
ghcr.io/astral-sh/uv stage, if there is one, must use that uv too.

It also checks that every remote ``uses:`` reference to the same repository across
``.github/workflows/*.y*ml`` and ``.github/actions/**/action.y*ml`` uses the
same ref, and that the actions in .github/workflows/actions.lock from a
package's GitHub repository are at the commit that uv.lock's version of that
package was built from, as its wheel's build_info.json records. A package with
no build_info.json only needs its actions' refs to be v<version>, with a
warning. Pinned composite-action references in Markdown files are also checked
against uv.lock. With --fix, outdated Markdown action references are updated to
match uv.lock, and outdated version refs in local composite actions are moved to
the newest version ref (leaving workflow files untouched) and actions.lock is
regenerated."""

import argparse
import itertools
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

from repoutils import action_refs, config, locked_actions
from repoutils.action_refs import workflow_files
from repoutils.commands import actions_lock
from repoutils.docstrings import summary

# (action, the `with:` input that pins its version)
UV = ("astral-sh/setup-uv", "version")
JUST = ("extractions/setup-just", "just-version")

# repoutils' own actions that install uv (and, but for BUILD_DIST, just), at
# the versions their inputs give.
PREPARE_PUBLISH = "sjktools/repoutils/.github/actions/prepare-publish"
SETUP_UV_JUST = "sjktools/repoutils/.github/actions/setup-uv-just"
BUILD_DIST = "sjktools/repoutils/.github/actions/build-dist"
TAKE_SCREENSHOTS = "sjktools/repoutils/.github/actions/take-screenshots"
# Every step that pins uv's or just's version, by the action it uses and that
# action's input. A step that uses one of repoutils' actions without the input
# installs repoutils' own pin, which only matches the project's by chance.
PINS: dict[tuple[str, str], list[tuple[str, str]]] = {
    UV: [
        UV,
        (PREPARE_PUBLISH, "uv-version"),
        (SETUP_UV_JUST, "uv-version"),
        (BUILD_DIST, "uv-version"),
        (TAKE_SCREENSHOTS, "uv-version"),
    ],
    JUST: [
        JUST,
        (PREPARE_PUBLISH, "just-version"),
        (SETUP_UV_JUST, "just-version"),
        (TAKE_SCREENSHOTS, "just-version"),
    ],
}

_STEP_RE = re.compile(r"^(?P<indent>\s*)- ")
# A step's own `- ` marker, which YAML lets have more than one space.
_ITEM_RE = re.compile(r"^\s*-\s+")
_USES_RE = re.compile(r"^uses:\s*[\"']?(?P<action>[^@\s\"']+)@")
# A local action, by its path in the repository, which takes no @ref.
_LOCAL_USES_RE = re.compile(r"^uses:\s*[\"']?[.$]/(?P<path>[^@\s\"']+?)/?[\"']?\s*(?:#.*)?$")
_WITH_RE = re.compile(r"^with:\s*(?:#.*)?$")
# A value that's all of one of a composite action's inputs.
_INPUT_REF_RE = re.compile(r"^\$\{\{\s*inputs\.(?P<name>[\w-]+)\s*\}\}$")
# just takes the version in single or double quotes. The \r is for a justfile
# with CRLF line endings that `just-version bump` reads as it is.
JUST_MIN_RE = re.compile(r"""^set minimum-version := (['"])(?P<version>[^'"]+)\1\r?$""", re.MULTILINE)
# The tag, without any @sha256: digest.
# A FROM line's flags (e.g. --platform=$BUILDPLATFORM) come before the image.
DOCKER_UV_RE = re.compile(
    r"^FROM\s+(?:--\S+\s+)*ghcr\.io/astral-sh/uv:(?P<version>[^\s@]+)", re.MULTILINE | re.IGNORECASE
)


def steps(text: str) -> list[list[str]]:
    """The outermost YAML sequence items in a workflow (so each job step, but
    not a list nested in one), each as its lines: an item runs from its `- `
    line up to the next line (ignoring blanks and comments) indented no deeper
    than that `- `."""
    lines = text.splitlines()
    return [lines[span] for span in step_spans(lines)]


def step_spans(lines: list[str]) -> list[slice]:
    """Where each of steps()' items sits in a workflow's lines."""
    result: list[slice] = []
    start = indent = -1
    for i, line in enumerate(lines):
        stripped = line.strip()
        if start >= 0 and (not stripped or stripped.startswith("#") or len(line) - len(line.lstrip()) > indent):
            continue
        if start >= 0:
            result.append(slice(start, i))
        start = -1
        if match := _STEP_RE.match(line):
            start, indent = i, len(match["indent"])
    if start >= 0:
        result.append(slice(start, len(lines)))
    return result


def input_indexes(step: list[str]) -> list[int]:
    """Where each line of a step's `with:` mapping that starts one of its keys
    sits in the step, so that a key in another of the step's mappings
    (`env:`), or a line of a multi-line value (`sparse-checkout: |`), isn't
    taken for an input."""
    numbered = _code(step)
    lines = [line for _, line in numbered]
    found = next(((i, indent) for i, (indent, key) in enumerate(_keys(lines)) if _WITH_RE.match(key)), None)
    if found is None:
        return []
    start, indent = found
    mapping = list(itertools.takewhile(lambda body: _depth(body[1]) > indent, numbered[start + 1 :]))
    return [n for n, key in mapping if _depth(key) == _depth(mapping[0][1])]


def _keys(lines: list[str]) -> list[tuple[int, str]]:
    """Each line of a step (blanks and comments already dropped) with its
    indent and, where it starts one of the step's own keys, that key's text, or
    "" where it doesn't. The step's keys sit just past its `- `, so a line
    deeper in (in a `run: |` script, say) isn't taken for one of them. A
    step always has its `- ` line, so lines is never empty."""
    item = _ITEM_RE.match(lines[0])
    key_depth = item.end() if item else _depth(lines[0])
    keys = [(key_depth, lines[0][key_depth:])]
    keys += [(_depth(line), line.strip() if _depth(line) == key_depth else "") for line in lines[1:]]
    return keys


def _uses(step: list[str]) -> str | None:
    """The action a step uses, or None if it runs a script instead. A local
    action is `./` and its path, whether the step gives it with `./` or `$/`."""
    lines = [line for _, line in _code(step)]
    for _, key in _keys(lines):
        if match := _USES_RE.match(key):
            return match["action"]
        if match := _LOCAL_USES_RE.match(key):
            return "./" + match["path"]
    return None


def _depth(line: str) -> int:
    return len(line) - len(line.lstrip())


def _key_re(key: str) -> re.Pattern[str]:
    """Matches an input line, with the value in whichever of its groups
    double, single or plain matched. It takes the whole value, less its quotes
    or a trailing comment, so an unexpected one (`${{ env.UV }}`, `latest`,
    `"0.13.6 # x"`) is reported as written."""
    return re.compile(
        rf"""^\s*{re.escape(key)}:\s*(?:"(?P<double>[^"]*)"|'(?P<single>[^']*)'|(?P<plain>.*?))\s*(?:\s#.*)?$"""
    )


def _value_group(match: re.Match[str]) -> str:
    return next(name for name in ("double", "single", "plain") if match[name] is not None)


class Pin(NamedTuple):
    """A step's pin of an input: its value, and where that sits, as the line
    of the file and the span in that line. Where the step takes the value from
    one of its composite action's inputs, source is that input's name, and the
    line is the input's `default:`."""

    value: str
    line: int
    span: tuple[int, int]
    source: str | None = None


def _pin(lines: list[str], n: int, pattern: re.Pattern[str], source: str | None = None) -> Pin | None:
    """The pin on line n, if pattern matches it."""
    if (m := pattern.match(lines[n])) is None:
        return None
    return Pin(m[_value_group(m)], n, m.span(_value_group(m)), source)


def _code(lines: list[str]) -> list[tuple[int, str]]:
    """Each of lines with its index, less blanks and comments."""
    return [(n, line) for n, line in enumerate(lines) if line.strip() and not line.strip().startswith("#")]


def _member(mapping: list[tuple[int, str]], key: str) -> list[tuple[int, str]]:
    """The lines of key's value in a block mapping, whose keys sit at its first
    line's indent (blanks and comments already dropped), or [] if it has no
    such key."""
    if not mapping:
        return []
    depth = _depth(mapping[0][1])
    key_re = re.compile(rf"^{re.escape(key)}:\s*(?:#.*)?$")
    for i, (_, line) in enumerate(mapping):
        if _depth(line) == depth and key_re.match(line.strip()):
            return list(itertools.takewhile(lambda body: _depth(body[1]) > depth, mapping[i + 1 :]))
    return []


def _default(lines: list[str], name: str) -> Pin | None:
    """Where the `default:` of input name sits in a composite action's
    top-level `inputs:` mapping, or None if it has none. A workflow has no
    top-level `inputs:`, so it never has one."""
    spec = _member(_member(_code(lines), "inputs"), name)
    depth = _depth(spec[0][1]) if spec else 0
    default_re = _key_re("default")
    return next((pin for n, line in spec if _depth(line) == depth and (pin := _pin(lines, n, default_re, name))), None)


def pin_lines(text: str, action: str, key: str) -> list[Pin | None]:
    """Where input key's value sits in each step of a workflow or action that
    uses action, or None where that step doesn't set it. Where the value is
    `${{ inputs.NAME }}` and the file gives NAME a default, it's that default."""
    key_re = _key_re(key)
    lines = text.splitlines()
    found: list[Pin | None] = []
    for span in step_spans(lines):
        if _uses(lines[span]) != action:
            continue
        pin = next((pin for i in input_indexes(lines[span]) if (pin := _pin(lines, span.start + i, key_re))), None)
        if pin is not None and (ref := _INPUT_REF_RE.match(pin.value)):
            pin = _default(lines, ref["name"]) or pin
        found.append(pin)
    return found


def pins(text: str, action: str, key: str) -> list[str | None]:
    """The value of input key in each step of a workflow that uses action, or
    None where that step doesn't set it, as pin_lines() finds it."""
    return [None if pin is None else pin.value for pin in pin_lines(text, action, key)]


def set_pins(text: str, action: str, key: str, old: str, new: str) -> tuple[str, int]:
    """text with input key set to new, keeping its quotes and any comment, in
    each step that uses action where key is old, and how many lines changed.
    Where the step takes key from an input's default, the default changes,
    once however many steps take it."""
    lines = text.splitlines(keepends=True)
    changed = 0
    for pin in {pin for pin in pin_lines(text, action, key) if pin is not None and pin.value == old}:
        # The line's ending follows splitlines()' text, so the span holds here too.
        start, end = pin.span
        lines[pin.line] = lines[pin.line][:start] + new + lines[pin.line][end:]
        changed += 1
    return "".join(lines), changed


def uv_minimum(root: Path) -> str:
    """The minimum in ``root/pyproject.toml``'s ``[tool.uv] required-version``."""
    path = root / config.PYPROJECT
    tool = config.read_pyproject(path).get("tool", {})
    uv = tool.get("uv", {}) if isinstance(tool, dict) else {}
    required = uv.get("required-version") if isinstance(uv, dict) else None
    # The lower bound of e.g. ">=0.13.6, <0.14".
    minimum = required.removeprefix(">=").split(",", 1)[0].strip() if isinstance(required, str) else ""
    if not isinstance(required, str) or not required.startswith(">=") or not minimum:
        found = "is missing" if required is None else f"{required!r} isn't of the form >=X.Y.Z"
        raise config.ConfigError(f"{path}: [tool.uv] required-version {found}")
    return minimum


def just_minimum(root: Path) -> str | None:
    """The version in ``root/justfile``'s ``set minimum-version := '...'``, or None if absent.
    Raises ValueError if the justfile isn't valid UTF-8."""
    justfile = root / "justfile"
    if not justfile.is_file():
        return None
    try:
        text = justfile.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"{justfile}: not valid UTF-8") from error
    match = JUST_MIN_RE.search(text)
    return match["version"] if match is not None else None


def minimums(root: Path) -> dict[tuple[str, str], str]:
    uv = uv_minimum(root)
    if not (root / "justfile").is_file():
        raise FileNotFoundError(root / "justfile")
    just = just_minimum(root)
    if just is None:
        raise ValueError("justfile has no `set minimum-version := '...'`")
    return {UV: uv, JUST: just}


def dockerfile_problems(root: Path, uv: str) -> list[str]:
    """Each Dockerfile uv stage whose tag isn't uv. A Dockerfile with no such
    stage is a problem too, as it more likely means DOCKER_UV_RE no longer
    recognizes it; a project with no Dockerfile has nothing to check."""
    dockerfile = root / "Dockerfile"
    if not dockerfile.is_file():
        return []
    tags = [m["version"] for m in DOCKER_UV_RE.finditer(dockerfile.read_text(encoding="utf-8"))]
    if not tags:
        return ["Dockerfile has no FROM ghcr.io/astral-sh/uv:<version> stage"]
    return [f"Dockerfile: FROM ghcr.io/astral-sh/uv:{tag}, not {uv}" for tag in tags if tag != uv]


def local_inputs(root: Path, files: dict[Path, str], tool: tuple[str, str]) -> list[tuple[str, str]]:
    """Each local action in files whose pin of tool takes its default from one
    of the action's inputs, as `./<path>` and the input. A step that uses the
    action and sets the input pins tool with it instead of the default. That
    holds through wrappers too: an action whose step passes its own input on
    to such an action's input is one of them."""
    found: dict[tuple[str, str], None] = {}
    pins = list(PINS[tool])
    while pins:
        new = [
            ("./" + path.parent.relative_to(root).as_posix(), pin.source)
            for path, text in files.items()
            for action, key in pins
            for pin in pin_lines(text, action, key)
            if pin is not None and pin.source
        ]
        # Each pair is looked for once, so a cycle of actions ends.
        pins = [pair for pair in dict.fromkeys(new) if pair not in found]
        found.update(dict.fromkeys(pins))
    return list(found)


def problems(root: Path) -> tuple[list[str], dict[tuple[str, str], int]]:
    """Each pin that's missing or differs from the minimum, and how many steps
    pin uv's and just's versions, keyed by UV and JUST. No step pinning one is
    a problem too, as it more likely means steps() or _USES_RE no longer
    recognize them than that CI stopped installing uv or just."""
    want = minimums(root)
    found: list[str] = []
    counts = dict.fromkeys(want, 0)
    files = {path: path.read_text(encoding="utf-8") for path in workflow_files(root)}
    overrides = {tool: local_inputs(root, files, tool) for tool in want}
    for path, text in files.items():
        where = path.relative_to(root).as_posix()
        for tool, version in want.items():
            for action, key in PINS[tool]:
                for pin in pin_lines(text, action, key):
                    counts[tool] += 1
                    if pin is not None and pin.value == version:
                        continue
                    if pin is None:
                        setting = f"no {key}"
                    elif pin.source:
                        setting = f"{key} from input {pin.source}, whose default is {pin.value}"
                    else:
                        setting = f"{key}: {pin.value}"
                    found.append(f"{where}: a {action} step has {setting}, not {version}")
            for action, key in overrides[tool]:
                found.extend(
                    f"{where}: a {action} step has {key}: {pin.value}, not {version}"
                    for pin in pin_lines(text, action, key)
                    if pin is not None and pin.value != version
                )
    found += [f"no workflow or action has a {action} step" for (action, _), count in counts.items() if not count]
    found += dockerfile_problems(root, want[UV])
    return found, counts


def main(root: Path = Path(), path: list[str] | None = None, *, fix: bool = False) -> int:
    """Run the checks in root, looking up uv.lock's packages in path, or
    else sys.path. With fix, update outdated Markdown action references to
    match uv.lock, move outdated version refs in local composite actions to the
    newest version ref, and regenerate actions.lock if any composite action
    changed."""
    if fix:
        try:
            md_files, md_count = locked_actions.fix_markdown(root, path)
        except locked_actions.LockError as e:
            print(e, file=sys.stderr)
            return 1
        # Say what changed before a later step that can fail, so a failure
        # doesn't hide the files already changed.
        if md_files:
            noun = "reference" if md_count == 1 else "references"
            print(f"updated {md_count} Markdown action {noun} in {', '.join(md_files)}")
        # The files as they were, to put back any that fix changes if the
        # relock fails, so that a later --fix changes them and relocks again.
        try:
            before = {path: path.read_bytes() for path in action_refs.workflow_files(root)}
            action_result = action_refs.fix(root)
        except (OSError, RuntimeError, ValueError) as e:
            print(e, file=sys.stderr)
            return 1
        for note in action_result.skipped:
            print(note, file=sys.stderr)
        if action_result.files:
            try:
                actions_lock.lock(root, create=False)
            except (OSError, RuntimeError, subprocess.CalledProcessError) as e:
                stderr = (
                    e.stderr.strip()
                    if isinstance(e, subprocess.CalledProcessError) and isinstance(e.stderr, str)
                    else ""
                )
                print(stderr or e, file=sys.stderr)
                for file in action_result.files:
                    (root / file).write_bytes(before[root / file])
                print(
                    f"put back {', '.join(action_result.files)}, as actions.lock couldn't be regenerated",
                    file=sys.stderr,
                )
                return 1
            noun = "reference" if action_result.count == 1 else "references"
            print(f"updated {action_result.count} composite action {noun} in {', '.join(action_result.files)}")
        elif not md_files:
            print("no action references needed updating")
        return 0
    found, counts = problems(root)
    try:
        found += action_refs.check(root)
    except (OSError, ValueError) as e:
        found.append(str(e))
    try:
        actions = locked_actions.check(root, path)
    except locked_actions.LockError as e:
        actions, found = locked_actions.Result(), [*found, str(e)]
    for warning in actions.warnings:
        print(warning, file=sys.stderr)
    found += actions.problems
    for problem in found:
        print(problem, file=sys.stderr)
    if found:
        return 1
    want = minimums(root)
    uv, just = f"uv {want[UV]} in {counts[UV]} steps", f"just {want[JUST]} in {counts[JUST]} steps"
    dockerfile = f", and the Dockerfile uv {want[UV]}" if (root / "Dockerfile").is_file() else ""
    print(f"workflows and actions pin {uv} and {just}{dockerfile}")
    for line in actions.matched:
        print(line)
    return 0


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils check-pins", description=summary(__doc__))
    parser.add_argument(
        "--fix",
        action="store_true",
        help=(
            "update outdated Markdown action references to match uv.lock, and move outdated version refs "
            "in local composite actions to the newest ref"
        ),
    )
    args = parser.parse_args(argv)
    return main(fix=args.fix)
