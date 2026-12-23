"""Read the expressions in ``just --dump --dump-format json``, and whether an eager ``uv run`` can update ``uv.lock``.

``check-justfile`` uses it to check the eager assignment that runs
``repoutils git-config-setup``: just evaluates it before any recipe, so a
``uv run`` there that can update a stale ``uv.lock`` makes ``just lock-check``
pass.
"""

import shlex
from typing import Any

# The options that stop `uv run` updating uv.lock, each with the option that undoes it, if any.
_NO_LOCK_UPDATE = {"--frozen": "--no-frozen", "--locked": "--no-locked", "--no-project": None, "--no-sync": None}
# The commands and shell keywords that run the command that follows them.
_WRAPPERS = frozenset(
    {"command", "env", "exec", "nice", "nohup", "time", "!", "{", "if", "then", "else", "elif", "do", "while", "until"}
)
# The characters that end a shell command, for shlex, which also splits on them.
_COMMAND_ENDS = "();<>|&\n"


def parts(expression: Any) -> list[Any]:
    """The expressions that expression concatenates, in order, or just expression if it's no concatenation."""
    if isinstance(expression, list) and len(expression) == 3 and expression[0] == "concatenate":
        return [*parts(expression[1]), *parts(expression[2])]
    return [expression]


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
    pieces = parts(expression)
    if len(pieces) > 1:
        text = ""
        for part in pieces:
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
    """The words of each shell command in text, split like the shell's words, or none if it can't be split.

    It ends a command at each of the characters in _COMMAND_ENDS, and reads
    no command substitution, such as ``$(...)`` in double quotes.
    """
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
