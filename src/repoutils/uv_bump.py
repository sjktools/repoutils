"""`dependabot-uv bump`'s file changes, kept apart from the command for length.

It moves every place that `check-pins` ties to `[tool.uv] required-version`'s
minimum from one uv version to another, then re-locks with the new uv. It
changes nothing unless check-pins passes first, and checks that check-pins
passes after, so it only ever moves a project from one consistent state to
another."""

import re
import subprocess
import tempfile
from pathlib import Path

from repoutils import action_refs, config, text_files
from repoutils.commands import check_pins


def version_key(version: str) -> tuple[int, ...]:
    """A uv version (X.Y.Z) as numbers, for comparing."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError(f"uv {version} isn't a version of the form X.Y.Z")
    return tuple(int(part) for part in version.split("."))


_CLAUSE_RE = re.compile(r"(?P<op><=|>=|==|!=|<|>)\s*(?P<version>\d+(?:\.\d+)*)")
_COMPARE = {
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}


def _check_allowed(required: str, new: str) -> None:
    """Fail unless uv new meets every clause of required-version after its
    minimum (such as `<0.14`), as uv refuses to run outside it. A clause this
    doesn't understand (`~=`, a wildcard, a pre-release) is left to a person."""
    new_key = version_key(new)
    for clause in (part.strip() for part in required.split(",")[1:]):
        match = _CLAUSE_RE.fullmatch(clause)
        if match is None:
            raise RuntimeError(f"[tool.uv] required-version has `{clause}`, which bump can't check, so bump it by hand")
        bound = tuple(int(part) for part in match["version"].split("."))
        # Pad both to compare 0.14 with 0.14.0 as equal.
        width = max(len(bound), len(new_key))
        if not _COMPARE[match["op"]](new_key + (0,) * (width - len(new_key)), bound + (0,) * (width - len(bound))):
            raise RuntimeError(
                f"[tool.uv] required-version {required!r} excludes uv {new}, so change its `{clause}` by hand"
            )


def _pyproject(text: str, old: str, new: str) -> str:
    """text with [tool.uv] required-version's minimum set to new."""
    # A table's keys can come in any order, so this finds the key by name, and
    # uv_minimum() afterwards checks it was the one under [tool.uv].
    pattern = re.compile(
        rf"""^(?P<head>\s*required-version\s*=\s*["']>=\s*){re.escape(old)}(?=[\s,"'])""", re.MULTILINE
    )
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise RuntimeError(
            f'{config.PYPROJECT} has {len(matches)} `required-version = ">={old}..."` lines, not 1, so bump it by hand'
        )
    return pattern.sub(lambda m: m["head"] + new, text)


def _dockerfile(text: str, new: str) -> str:
    """text with each FROM ghcr.io/astral-sh/uv stage set to uv new. Each
    is uv old, as bump() runs this only once check-pins passes."""
    out: list[str] = []
    pos = 0
    for m in check_pins.DOCKER_UV_RE.finditer(text):
        if text[m.end() : m.end() + 1] == "@":
            # A new tag with the old digest would still pull the old image.
            raise RuntimeError("Dockerfile pins ghcr.io/astral-sh/uv by digest, so bump it by hand")
        out += [text[pos : m.start("version")], new]
        pos = m.end("version")
    return "".join([*out, text[pos:]])


def bump(root: Path, old: str, new: str, lock_file: Path | None = None) -> tuple[list[Path], bool]:
    """Move the files check-pins checks from uv old to uv new, then re-lock
    with uv new, or copy lock_file over uv.lock if given. Return the paths it
    changed, and whether uv.lock changed. It writes nothing unless it can
    change every one, and puts them all back, uv.lock too, if check-pins then
    fails or re-locking does."""
    lockfile = root / "uv.lock"
    if lock_file is not None and not lockfile.is_file():
        raise RuntimeError(f"There's no {lockfile} for {lock_file} to replace")
    new_lock = None if lock_file is None else lock_file.read_bytes()
    found, _ = check_pins.problems(root)
    if found:
        raise RuntimeError("check-pins fails, so fix these first:\n" + "\n".join(found))
    pyproject = root / config.PYPROJECT
    _check_allowed(str(config.read_pyproject(pyproject)["tool"]["uv"]["required-version"]), new)
    dockerfile = root / "Dockerfile"
    paths = [pyproject, *action_refs.workflow_files(root), *([dockerfile] if dockerfile.is_file() else [])]
    # The bytes, to put each file back as it was, and the text, with its own
    # line endings, so a file written back keeps them.
    originals = {path: path.read_bytes() for path in paths}
    texts = {path: data.decode("utf-8") for path, data in originals.items()}

    workflows = {path: text for path, text in texts.items() if path not in (pyproject, dockerfile)}
    uv_pins = check_pins.PINS[check_pins.UV] + check_pins.local_inputs(root, workflows, check_pins.UV)
    changed: dict[Path, str] = {}
    for path, text in texts.items():
        if path == pyproject:
            new_text = _pyproject(text, old, new)
        elif path == dockerfile:
            new_text = _dockerfile(text, new)
        else:
            new_text = text
            for action, key in uv_pins:
                new_text, _ = check_pins.set_pins(new_text, action, key, old, new)
        if new_text != text:
            changed[path] = new_text

    locked = lockfile.read_bytes() if lockfile.is_file() else None
    try:
        for path, text in changed.items():
            text_files.write(path, text)
        problems, _ = check_pins.problems(root)
        minimum = check_pins.uv_minimum(root)
        if problems or minimum != new:
            raise RuntimeError(
                f"After the bump, [tool.uv] required-version's minimum is {minimum}, and check-pins reports:\n"
                + "\n".join(problems or ["nothing"])
            )
        if new_lock is None:
            relocked = lock(root, new)
        else:
            lockfile.write_bytes(new_lock)
            relocked = new_lock != locked
    except BaseException:
        for path in changed:
            path.write_bytes(originals[path])
        if locked is not None:
            lockfile.write_bytes(locked)
        raise
    return sorted(changed), relocked


def lock(root: Path, version: str) -> bool:
    """Re-lock root's uv.lock, if it has one, with uv version, keeping every
    package's version, and say whether uv.lock changed. It runs the new uv
    through `uv tool run`, from a directory outside the project, as the uv on
    PATH may be older than the project now requires."""
    path = root / "uv.lock"
    if not path.is_file():
        return False
    before = path.read_bytes()
    with tempfile.TemporaryDirectory() as outside:
        subprocess.run(
            ["uv", "tool", "run", f"uv@{version}", "lock", "--directory", str(root.resolve())],
            cwd=outside,
            check=True,
        )
    return path.read_bytes() != before
