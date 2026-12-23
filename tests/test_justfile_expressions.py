import pytest

from repoutils.justfile_expressions import parts, updates_lock

# How just --dump gives the standard eager assignment's value.
_SETUP = ["call", "shell", ["concatenate", ["variable", "repoutils"], " git-config-setup"]]


def test_parts() -> None:
    assert parts(["concatenate", ["concatenate", "a", "b"], ["variable", "c"]]) == ["a", "b", ["variable", "c"]]
    assert parts("a") == ["a"]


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
        (_shell("if true; then uv run repoutils git-config-setup; fi"), {}, True),
        (_shell("if true; then uv run --frozen repoutils git-config-setup; fi"), {}, False),
        (_shell("time -p /usr/bin/uv run repoutils git-config-setup"), {}, True),
        (_shell("uv --directory d run repoutils git-config-setup"), {}, True),
        (_shell("uv --quiet"), {}, False),
        (_shell("uv tool install x; uv run --frozen repoutils git-config-setup"), {}, False),
        # It can't split an unclosed quote.
        (_shell("uv run 'repoutils git-config-setup"), {}, False),
        (_shell("uvx run repoutils git-config-setup"), {}, False),
        # Through the repoutils variable, and a variable that it uses.
        (_SETUP, {"repoutils": "uv run --only-group repoutils repoutils"}, True),
        (_SETUP, {"repoutils": "uv run --frozen --only-group repoutils repoutils"}, False),
        (_SETUP, {"repoutils": "PYTHONPATH=src uv run --no-project python -m repoutils"}, False),
        (_SETUP, {"repoutils": ["concatenate", ["variable", "uv"], " repoutils"], "uv": "uv run"}, True),
        (_shell("uv run ", ["variable", "flags"], " repoutils git-config-setup"), {"flags": "--frozen"}, False),
        # A part it can't tell is a space, so it neither joins nor adds words.
        (_SETUP, {}, False),
        (_shell("uv", ["call", "env", "X"], "run repoutils git-config-setup"), {}, True),
        (_SETUP, {"repoutils": ["variable", "repoutils"]}, False),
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
