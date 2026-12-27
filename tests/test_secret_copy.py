import argparse
import base64
import re
import shutil
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from repoutils import config, github, secret_copy, secret_export_remote
from repoutils.commands import deploy_keys, secrets
from repoutils.commands import environments as environments_command

API = github.API_URL

DEST_CONFIG = """
[tool.repoutils.secrets]
actions = ["CODECOV_TOKEN", "AUTOFIX_TOKEN", "HAVE_TOKEN"]
dependabot = ["DEPENDABOT_FIX_TOKEN"]
other = ["ORG_TOKEN"]

[tool.repoutils.secrets.environments]
release = ["RELEASE_DEPLOY_KEY", "MISSING_KEY"]
pypi = ["PYPI_TOKEN"]

[tool.repoutils.environments.release]
deployment-branches = "selected"
allowed-branches = ["main"]
"""

SOURCE_CONFIG = """
[tool.repoutils.secrets]
actions = ["codecov_token", "AUTOFIX_TOKEN"]

[tool.repoutils.secrets.environments]
Release = ["RELEASE_DEPLOY_KEY"]
pypi = ["PYPI_TOKEN"]
"""

EXPORTS = [
    b'# Repository secrets\n[actions]\nCODECOV_TOKEN = "codecov-value"\nAUTOFIX_TOKEN = "autofix-value"\n',
    b'[environments.Release]\nRELEASE_DEPLOY_KEY = "key-value"\n',
    b'[environments.pypi]\nPYPI_TOKEN = "pypi-value"\n',
]


def _contents(text: str) -> dict[str, str]:
    return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}


def _not_found(url: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, 404, "Not Found", Message(), None)


class FakeGitHub:
    """Answers github.request like the APIs of d/r (DEST-REPO) and s/r (SOURCE-REPO) would."""

    def __init__(self, actions: list[str], environments: dict[str, list[str]]) -> None:
        self.pyprojects = {"d/r": DEST_CONFIG, "s/r": SOURCE_CONFIG}
        self.actions = actions
        self.environments = environments
        # SOURCE-REPO has every secret it lists.
        self.source_actions = ["CODECOV_TOKEN", "AUTOFIX_TOKEN"]
        self.source_environments = {"Release": ["RELEASE_DEPLOY_KEY"], "pypi": ["PYPI_TOKEN"]}
        self.calls: list[str] = []
        # The URLs that answer 404.
        self.missing: set[str] = set()

    def __call__(self, method: str, url: str, token: str, **kwargs: object) -> Any:
        assert token == "tok"
        assert method == "GET"
        self.calls.append(url)
        url, _, query = url.partition("?")
        for repo, text in self.pyprojects.items():
            if url == f"{API}/repos/{repo}/contents/pyproject.toml":
                return _contents(text)
        if url.endswith("/contents/pyproject.toml") or url in self.missing:
            raise _not_found(url)
        if url in {f"{API}/repos/d/r", f"{API}/repos/s/r"} or "/commits/" in url:
            return {}
        assert "page=" in query
        if url.startswith(f"{API}/repos/s/r/"):
            path, actions, environments = (
                url.removeprefix(f"{API}/repos/s/r/"),
                self.source_actions,
                self.source_environments,
            )
        else:
            path, actions, environments = url.removeprefix(f"{API}/repos/d/r/"), self.actions, self.environments
        if path == "environments":
            return {"environments": [{"name": name} for name in environments]}
        if path == "actions/secrets":
            return {"secrets": [{"name": name} for name in actions]}
        for name, names in environments.items():
            if path == f"environments/{urllib.parse.quote(name, safe='')}/secrets":
                return {"secrets": [{"name": secret} for secret in names]}
        raise _not_found(url)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    gh = FakeGitHub(["have_token"], {"RELEASE": ["MISSING_KEY"]})
    monkeypatch.setattr(github, "request", gh)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}")  # pyright: ignore[reportUnknownLambdaType]
    return gh


@pytest.fixture
def set_secrets(monkeypatch: pytest.MonkeyPatch, fake: FakeGitHub) -> list[tuple[str, str | None, bytes]]:
    calls: list[tuple[str, str | None, bytes]] = []

    def set_secret(repo: str, token: str, secret: deploy_keys.Secret, value: bytes) -> None:
        assert (repo, token) == ("d/r", "tok")
        calls.append((secret.name, secret.environment, value))

    monkeypatch.setattr(deploy_keys, "set_secret", set_secret)
    return calls


@pytest.fixture
def created(monkeypatch: pytest.MonkeyPatch, fake: FakeGitHub) -> list[environments_command.Environment]:
    environments: list[environments_command.Environment] = []

    def ensure(repo: str, token: str, wanted: list[environments_command.Environment]) -> int:
        assert (repo, token) == ("d/r", "tok")
        environments.extend(wanted)
        return 0

    monkeypatch.setattr(environments_command, "ensure", ensure)
    return environments


def _export(files: list[bytes], code: int = 0) -> Any:
    def export_remote(repo: str, token: str, **options: Any) -> int:
        assert (repo, token, options["ref"], options["run_id"]) == ("s/r", "tok", None, None)
        assert options["identities"] == [Path("/k/id_ed25519")]
        options["emit"](files)
        return code

    return export_remote


def _copy(argv: list[str]) -> int:
    return secrets.main(["copy", "https://github.com/s/r", "https://github.com/d/r", *argv])


def test_copies_only_missing_secrets_of_the_same_kind(
    monkeypatch: pytest.MonkeyPatch,
    set_secrets: list[tuple[str, str | None, bytes]],
    created: list[environments_command.Environment],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(secret_export_remote, "export_remote", _export(EXPORTS))
    assert _copy(["--identity", "/k/id_ed25519"]) == 0
    # HAVE_TOKEN and release's MISSING_KEY exist, so only the rest are set, in the dest's environment names.
    assert set_secrets == [
        ("CODECOV_TOKEN", None, b"codecov-value"),
        ("AUTOFIX_TOKEN", None, b"autofix-value"),
        ("RELEASE_DEPLOY_KEY", "RELEASE", b"key-value"),
        ("PYPI_TOKEN", "pypi", b"pypi-value"),
    ]
    # pypi is missing, and gets no settings, as [tool.repoutils.environments] doesn't list it.
    assert created == [environments_command.Environment("pypi")]
    captured = capsys.readouterr()
    assert "value" not in captured.out + captured.err
    assert captured.out.splitlines() == [
        "Dependabot secret DEPENDABOT_FIX_TOKEN: skipped, as `secrets export-remote` can't export Dependabot secrets",
        "2 of the 6 secret(s) d/r lists exist there, so they're left alone.",
        "Actions secret CODECOV_TOKEN: copied from s/r",
        "Actions secret AUTOFIX_TOKEN: copied from s/r",
        "Environment release secret RELEASE_DEPLOY_KEY: copied from s/r",
        "Environment pypi: created in d/r, with GitHub's default settings, "
        "as it isn't in [tool.repoutils.environments]",
        "Environment pypi secret PYPI_TOKEN: copied from s/r",
        "Copied 4 secret(s) from s/r to d/r, and created 1 environment(s).",
    ]


def test_creates_an_environment_with_its_settings(
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeGitHub,
    set_secrets: list[tuple[str, str | None, bytes]],
    created: list[environments_command.Environment],
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake.environments = {}
    monkeypatch.setattr(secret_export_remote, "export_remote", _export(EXPORTS))
    assert _copy(["--identity", "/k/id_ed25519"]) == 0
    assert created == [
        environments_command.Environment("release", {"deployment-branches": "selected", "allowed-branches": ["main"]}),
        environments_command.Environment("pypi"),
    ]
    assert ("RELEASE_DEPLOY_KEY", "release", b"key-value") in set_secrets
    assert "Environment release: created in d/r, with the settings [tool.repoutils.environments] gives it" in (
        capsys.readouterr().out
    )


def test_reports_secrets_the_export_lacks(
    monkeypatch: pytest.MonkeyPatch,
    set_secrets: list[tuple[str, str | None, bytes]],
    created: list[environments_command.Environment],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(secret_export_remote, "export_remote", _export(EXPORTS[:1]))
    assert _copy(["--identity", "/k/id_ed25519"]) == 0
    assert [name for name, _, _ in set_secrets] == ["CODECOV_TOKEN", "AUTOFIX_TOKEN"]
    # No secret goes into pypi, so it isn't created.
    assert created == []
    out = capsys.readouterr().out
    assert "Environment pypi secret PYPI_TOKEN: not copied, as s/r's export doesn't hold it" in out
    assert out.endswith("Copied 2 secret(s) from s/r to d/r; 2 secret(s) d/r lacks weren't copied.\n")


def test_failed_export_copies_what_it_exported_and_fails(
    monkeypatch: pytest.MonkeyPatch,
    set_secrets: list[tuple[str, str | None, bytes]],
    created: list[environments_command.Environment],
) -> None:
    monkeypatch.setattr(secret_export_remote, "export_remote", _export(EXPORTS[:1], code=1))
    assert _copy(["--identity", "/k/id_ed25519"]) == 1
    assert len(set_secrets) == 2


def test_leaves_alone_a_secret_set_during_the_export(
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeGitHub,
    set_secrets: list[tuple[str, str | None, bytes]],
    created: list[environments_command.Environment],
    capsys: pytest.CaptureFixture[str],
) -> None:
    def export_remote(repo: str, token: str, **options: Any) -> int:
        fake.actions = [*fake.actions, "CODECOV_TOKEN"]
        options["emit"](EXPORTS)
        return 0

    monkeypatch.setattr(secret_export_remote, "export_remote", export_remote)
    assert _copy(["--identity", "/k/id_ed25519"]) == 0
    assert "CODECOV_TOKEN" not in [name for name, _, _ in set_secrets]
    assert "Actions secret CODECOV_TOKEN: set in d/r while the export ran, so left alone" in capsys.readouterr().out


def test_nothing_missing_exports_nothing(
    monkeypatch: pytest.MonkeyPatch, fake: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.actions = ["CODECOV_TOKEN", "AUTOFIX_TOKEN", "HAVE_TOKEN"]
    fake.environments = {"release": ["RELEASE_DEPLOY_KEY", "MISSING_KEY"], "pypi": ["PYPI_TOKEN"]}

    def export_remote(repo: str, token: str, **options: Any) -> int:
        raise AssertionError("exported")

    monkeypatch.setattr(secret_export_remote, "export_remote", export_remote)
    assert _copy([]) == 0
    assert capsys.readouterr().out.endswith("d/r has every secret it lists, so there's nothing to copy.\n")


def test_dry_run_sets_nothing(
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeGitHub,
    set_secrets: list[tuple[str, str | None, bytes]],
    created: list[environments_command.Environment],
    capsys: pytest.CaptureFixture[str],
) -> None:
    def export_remote(repo: str, token: str, **options: Any) -> int:
        raise AssertionError("exported")

    monkeypatch.setattr(secret_export_remote, "export_remote", export_remote)
    assert _copy(["--dry-run", "--dest-ref", "next"]) == 0
    assert set_secrets == []
    assert created == []
    # SOURCE-REPO's from its default branch, where the export runs.
    assert f"{API}/repos/s/r/contents/pyproject.toml" in fake.calls
    assert f"{API}/repos/d/r/contents/pyproject.toml?ref=next" in fake.calls
    assert capsys.readouterr().out.splitlines()[2:] == [
        "Actions secret CODECOV_TOKEN: would copy from s/r",
        "Actions secret AUTOFIX_TOKEN: would copy from s/r",
        "Environment release secret RELEASE_DEPLOY_KEY: would copy from s/r",
        "Environment pypi secret PYPI_TOKEN: would copy from s/r",
        "Environment pypi: would create in d/r, with GitHub's default settings, "
        "as it isn't in [tool.repoutils.environments]",
        "Would copy 4 of the 4 secret(s) d/r lacks from s/r, and create 1 environment(s). "
        "Exported and set nothing, as this is a dry run.",
    ]


def test_dry_run_reports_what_the_source_does_not_list_or_have(
    fake: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.pyprojects["s/r"] = SOURCE_CONFIG.replace('"AUTOFIX_TOKEN"', "")
    fake.source_actions = ["autofix_token"]
    # pypi lacks it, and Release only inherits it from the repository, which isn't its own.
    fake.source_environments = {"Release": [], "pypi": []}
    fake.source_actions.append("RELEASE_DEPLOY_KEY")
    assert _copy(["--dry-run"]) == 0
    assert capsys.readouterr().out.splitlines()[2:] == [
        "Actions secret CODECOV_TOKEN: wouldn't copy, as s/r doesn't have it",
        "Actions secret AUTOFIX_TOKEN: wouldn't copy, as s/r's [tool.repoutils.secrets] doesn't list it",
        "Environment release secret RELEASE_DEPLOY_KEY: wouldn't copy, as s/r's environment release doesn't have it",
        "Environment pypi secret PYPI_TOKEN: wouldn't copy, as s/r's environment pypi doesn't have it",
        "Would copy 0 of the 4 secret(s) d/r lacks from s/r. Exported and set nothing, as this is a dry run.",
    ]


def test_exports_nothing_if_the_source_has_none_of_them(
    monkeypatch: pytest.MonkeyPatch, fake: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.source_actions = []
    fake.source_environments = {}

    def export_remote(repo: str, token: str, **options: Any) -> int:
        raise AssertionError("exported")

    monkeypatch.setattr(secret_export_remote, "export_remote", export_remote)
    assert _copy([]) == 0
    out = capsys.readouterr().out
    assert "Actions secret CODECOV_TOKEN: won't copy, as s/r doesn't have it" in out
    assert out.endswith("s/r has none of the 4 secret(s) d/r lacks, so nothing was exported or copied.\n")


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        ([], "found no SSH private key"),
    ],
)
def test_errors_before_exporting(
    monkeypatch: pytest.MonkeyPatch, fake: FakeGitHub, capsys: pytest.CaptureFixture[str], argv: list[str], error: str
) -> None:
    monkeypatch.setattr(secret_export_remote, "default_identities", lambda home: [])
    assert _copy(argv) == 1
    assert error in capsys.readouterr().err


def test_needs_gh(monkeypatch: pytest.MonkeyPatch, fake: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)  # pyright: ignore[reportUnknownLambdaType]
    assert _copy(["--identity", "/k/id_ed25519"]) == 1
    assert "setting a secret needs gh on PATH" in capsys.readouterr().err


def test_listing_failure_sets_nothing(
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeGitHub,
    set_secrets: list[tuple[str, str | None, bytes]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden(method: str, url: str, token: str, **kwargs: object) -> Any:
        if "/secrets" in url:
            raise urllib.error.HTTPError(url, 403, "Forbidden", Message(), None)
        return fake(method, url, token)

    monkeypatch.setattr(github, "request", forbidden)
    assert _copy(["--identity", "/k/id_ed25519"]) == 1
    assert set_secrets == []
    assert "HTTP 403" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("repo", "text", "error"),
    [
        ("d/r", None, "d/r has no pyproject.toml"),
        ("d/r", "not = [toml", "d/r's pyproject.toml: "),
        ("d/r", "[tool.repoutils.secrets]\nother = []\n", "lists no Actions or environment secrets to copy"),
        ("d/r", "[tool.repoutils.secrets]\nactions = [1]\n", r"d/r's pyproject.toml: \[tool.repoutils.secrets\]"),
        ("s/r", "[tool.repoutils.secrets]\nnope = []\n", "s/r's pyproject.toml: "),
    ],
)
def test_bad_pyproject(
    fake: FakeGitHub, capsys: pytest.CaptureFixture[str], repo: str, text: str | None, error: str
) -> None:
    if text is None:
        del fake.pyprojects[repo]
    else:
        fake.pyprojects[repo] = text
    assert _copy(["--dry-run"]) == 1
    assert re.search(error, capsys.readouterr().err)


def test_same_repository_fails(fake: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
    assert secrets.main(["copy", "D/R", "https://github.com/d/r", "--dry-run"]) == 1
    assert "SOURCE-REPO and DEST-REPO are both d/r" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://github.com/sjktools/repoutils", "sjktools/repoutils"),
        ("https://github.com/sjktools/repoutils/", "sjktools/repoutils"),
        ("https://www.github.com/skissane/swactory.git", "skissane/swactory"),
        ("skissane/swactory", "skissane/swactory"),
        ("o/my.repo", "o/my.repo"),
    ],
)
def test_repository(text: str, expected: str) -> None:
    assert secret_copy.repository(text) == expected


@pytest.mark.parametrize(
    "text", ["https://gitlab.com/o/r", "https://github.com/o/r/issues/1", "o", "o/..", "http://github.com/-o/r"]
)
def test_repository_rejects(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        secret_copy.repository(text)


@pytest.mark.parametrize(
    "data",
    [
        b"SECRET_VALUE = [toml",
        b"\xffSECRET_VALUE",
        b'environments = "SECRET_VALUE"\n',
        b'[actions]\nA = "SECRET_VALUE"\nB = 1\n',
        b'[environments]\nrelease = "SECRET_VALUE"\n',
    ],
)
def test_parse_exports_rejects_without_quoting(data: bytes) -> None:
    with pytest.raises(RuntimeError, match="exported file 1 ") as raised:
        secret_copy.parse_exports([data])
    assert "SECRET_VALUE" not in str(raised.value)
    assert raised.value.__cause__ is None


def test_parse_exports_matches_ignoring_case() -> None:
    assert secret_copy.parse_exports([*EXPORTS[1:2], b'[actions]\na = "1"\n']) == {
        ("RELEASE_DEPLOY_KEY", "release"): "key-value",
        ("A", None): "1",
    }


def test_load_remote_names_the_ref(fake: FakeGitHub) -> None:
    fake.pyprojects["d/r"] = "not = [toml"
    with pytest.raises(config.ConfigError, match=re.escape("d/r's pyproject.toml on dev: ")):
        secret_copy.load_remote("d/r", "tok", "dev")


def test_failing_to_create_an_environment_fails(
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeGitHub,
    set_secrets: list[tuple[str, str | None, bytes]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake.actions = []
    fake.environments = {}
    monkeypatch.setattr(environments_command, "ensure", lambda repo, token, wanted: 1)  # pyright: ignore[reportUnknownLambdaType]
    monkeypatch.setattr(secret_export_remote, "export_remote", _export(EXPORTS))
    assert _copy(["--identity", "/k/id_ed25519"]) == 1
    # The Actions secrets come first, and nothing goes into the environment it couldn't create.
    assert [name for name, _, _ in set_secrets] == ["CODECOV_TOKEN", "AUTOFIX_TOKEN"]
    captured = capsys.readouterr()
    assert "exist there" not in captured.out
    assert "couldn't create environment release in d/r" in captured.err


@pytest.mark.parametrize(
    ("argv", "missing", "error"),
    [
        ([], f"{API}/repos/d/r", "d/r doesn't exist, or the token can't see it"),
        (["--dest-ref", "nope"], f"{API}/repos/d/r/commits/nope", "d/r has no branch, tag or commit nope"),
        (["--dest-ref", "dev"], "", "d/r has no pyproject.toml on dev"),
    ],
)
def test_missing_repository_or_ref(
    fake: FakeGitHub, capsys: pytest.CaptureFixture[str], argv: list[str], missing: str, error: str
) -> None:
    del fake.pyprojects["d/r"]
    fake.missing.add(missing)
    assert _copy(["--dry-run", *argv]) == 1
    assert error in capsys.readouterr().err
