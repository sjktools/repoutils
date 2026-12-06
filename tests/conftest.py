import pytest

from repoutils.commands import agy_sandbox


@pytest.fixture(autouse=True)
def _no_microsandbox_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a machine's own microsandbox version out of the commands that tests expect."""
    monkeypatch.delenv(agy_sandbox.MSB_VERSION_ENV_VAR, raising=False)
