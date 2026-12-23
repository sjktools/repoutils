from pathlib import Path

import pytest

from repoutils import config
from repoutils.commands.check_labels import main, required_labels, run

LABEL = '[[tool.repoutils.labels]]\nname = "{}"\n'


def _write(root: Path, name: str | None, *labels: str) -> None:
    project = f'[project]\nname = "{name}"\n\n' if name is not None else ""
    (root / "pyproject.toml").write_text(project + "\n".join(LABEL.format(label) for label in labels), encoding="utf-8")


def test_required_labels() -> None:
    assert required_labels("repoutils") == []
    assert required_labels("example") == ["upgrade:repoutils"]
    assert required_labels(None) == ["upgrade:repoutils"]


@pytest.mark.parametrize("label", ["upgrade:repoutils", "Upgrade:RepoUtils"])
def test_downstream_with_label_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str], label: str) -> None:
    _write(tmp_path, "example", "type:bug", label)
    assert main(root=tmp_path) == 0
    assert "defines the labels a repoutils project needs" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["example", None])
def test_downstream_without_label_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str | None) -> None:
    _write(tmp_path, name, "type:bug")
    assert main(root=tmp_path) == 1
    out = capsys.readouterr().out
    assert "doesn't define these labels:\n- `upgrade:repoutils`\n" in out
    assert "github-settings.md#checking-the-labels-in-pyprojecttoml" in out


def test_exit_zero_reports_but_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, "example")
    assert main(exit_zero=True, root=tmp_path) == 0
    assert "- `upgrade:repoutils`" in capsys.readouterr().out


def test_repoutils_itself_needs_no_label(tmp_path: Path) -> None:
    _write(tmp_path, "repoutils")
    assert main(root=tmp_path) == 0


def test_missing_pyproject_fails_even_with_exit_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(exit_zero=True, root=tmp_path) == 1
    assert capsys.readouterr().err.startswith("repoutils check-labels: ")


def test_malformed_labels_raise_even_with_exit_zero(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[[tool.repoutils.labels]]\ncolor = "ffffff"\n', encoding="utf-8")
    with pytest.raises(config.ConfigError, match="needs a non-empty name"):
        main(exit_zero=True, root=tmp_path)


def test_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, "example")
    monkeypatch.chdir(tmp_path)
    assert run([]) == 1
    assert run(["--exit-zero"]) == 0
