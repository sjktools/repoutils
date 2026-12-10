"""Release versions (X.Y.Z) and dev versions of them (X.Y.Z.devN), the only
kinds of version that `downstream bump` and `check-pins` work with.

It imports nothing from repoutils, so any module can import it without making
an import cycle.

Stdlib-only, like every repoutils module."""

import re

# A release version, or a dev version of one.
_RELEASE_RE = re.compile(r"(?P<release>\d+(?:\.\d+)*)(?:\.dev(?P<dev>\d+))?")


def release_key(version: str) -> tuple[tuple[int, ...], int, int]:
    """A release version (X.Y.Z, with any number of parts), or a dev version
    of one (X.Y.Z.devN), as numbers for comparing. Trailing zeros are dropped,
    so 1.0 and 1.0.0 compare equal, and X.Y.Z.devN sorts before X.Y.Z."""
    match = _RELEASE_RE.fullmatch(version)
    if match is None:
        raise ValueError(f"{version} isn't a release version of the form X.Y.Z, or a dev version X.Y.Z.devN")
    parts = [int(part) for part in match["release"].split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return (tuple(parts), 0, int(match["dev"])) if match["dev"] is not None else (tuple(parts), 1, 0)


def is_dev(version: str) -> bool:
    """Whether version is a dev version, X.Y.Z.devN, raising ValueError if it's neither that nor a release."""
    return release_key(version)[1] == 0


def is_release(version: str) -> bool:
    """Whether version is a release, X.Y.Z, and not a dev version or any other kind."""
    match = _RELEASE_RE.fullmatch(version)
    return match is not None and match["dev"] is None
