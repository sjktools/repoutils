"""Keeping the terminal's settings across a command, as a program it runs
(such as microsandbox) may turn off echo and be stopped by Ctrl+C before it
can turn echo back on."""

import contextlib
import sys
from collections.abc import Generator
from typing import Any

if sys.platform != "win32":  # pragma: no branch - Windows has no termios.
    import termios

Saved = tuple[int, list[Any]]


def _stdin_fd() -> int | None:
    """Standard input's file descriptor, if it is a terminal."""
    try:
        fd = sys.stdin.fileno()
    except (AttributeError, OSError, ValueError):
        return None
    return fd if sys.stdin.isatty() else None


def save() -> Saved | None:
    """Standard input's file descriptor and terminal settings, or None if it
    isn't a terminal or the platform has no ``termios``."""
    if sys.platform == "win32":  # pragma: no cover
        return None
    fd = _stdin_fd()
    if fd is None:
        return None
    try:
        return fd, termios.tcgetattr(fd)
    except termios.error:
        return None


def restore(saved: Saved | None) -> None:
    """Put back the terminal settings that ``save`` returned, if they changed.

    It leaves unchanged settings alone, as setting them from a background job
    would stop it with SIGTTOU."""
    if sys.platform == "win32":  # pragma: no cover
        return
    if saved is None:
        return
    fd, attributes = saved
    try:
        if termios.tcgetattr(fd) != attributes:
            termios.tcsetattr(fd, termios.TCSANOW, attributes)
    except termios.error:
        pass


@contextlib.contextmanager
def kept() -> Generator[None]:
    """Put back standard input's terminal settings when the block exits, however it exits."""
    saved = save()
    try:
        yield
    finally:
        restore(saved)
