import io
import os
import pty
import termios
from collections.abc import Generator
from typing import TextIO

import pytest

from repoutils import terminal


@pytest.fixture
def tty_stdin(monkeypatch: pytest.MonkeyPatch) -> Generator[TextIO]:
    """Standard input as the terminal end of a new pseudo-terminal."""
    controller, tty = pty.openpty()
    try:
        with open(tty, encoding="utf-8") as stdin:
            monkeypatch.setattr("sys.stdin", stdin)
            yield stdin
    finally:
        os.close(controller)


def echo_off(fd: int) -> None:
    attributes = termios.tcgetattr(fd)
    attributes[3] &= ~termios.ECHO
    termios.tcsetattr(fd, termios.TCSANOW, attributes)


def echoes(fd: int) -> bool:
    return bool(termios.tcgetattr(fd)[3] & termios.ECHO)


def test_kept_turns_echo_back_on_after_an_interrupt(tty_stdin: TextIO) -> None:
    fd = tty_stdin.fileno()
    assert echoes(fd)
    with pytest.raises(KeyboardInterrupt), terminal.kept():
        echo_off(fd)
        raise KeyboardInterrupt
    assert echoes(fd)


def test_restore_leaves_unchanged_settings_alone(tty_stdin: TextIO, monkeypatch: pytest.MonkeyPatch) -> None:
    # Setting them from a background job would stop it with SIGTTOU.
    saved = terminal.save()
    assert saved is not None

    def refuse(*args: object) -> None:
        raise AssertionError("tcsetattr called")

    monkeypatch.setattr(termios, "tcsetattr", refuse)
    terminal.restore(saved)


def test_restore_ignores_a_terminal_that_has_gone(tty_stdin: TextIO) -> None:
    saved = terminal.save()
    tty_stdin.close()
    terminal.restore(saved)


@pytest.mark.parametrize("stdin", [io.StringIO(""), None])
def test_save_is_none_without_a_terminal(stdin: TextIO | None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", stdin)
    assert terminal.save() is None
    terminal.restore(None)


def test_save_is_none_for_a_file(monkeypatch: pytest.MonkeyPatch) -> None:
    with open(os.devnull, encoding="utf-8") as stdin:
        monkeypatch.setattr("sys.stdin", stdin)
        assert terminal.save() is None


def test_save_is_none_if_the_terminal_refuses(tty_stdin: TextIO, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(fd: int) -> list[object]:
        raise termios.error(5, "Input/output error")

    monkeypatch.setattr(termios, "tcgetattr", refuse)
    assert terminal.save() is None
