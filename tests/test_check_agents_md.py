from pathlib import Path

import pytest

from repoutils import config
from repoutils.commands import check_agents_md
from repoutils.commands.check_agents_md import LIMIT


def test_limit_is_codex_default() -> None:
    assert LIMIT == 32_768


def test_missing_file_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check_agents_md.main(root=tmp_path) == 0
    assert capsys.readouterr().out == "No AGENTS.md, so nothing to check.\n"


def test_exactly_the_limit_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "AGENTS.md").write_bytes(b"x" * LIMIT)
    assert check_agents_md.main(root=tmp_path) == 0
    assert capsys.readouterr().out == (
        "AGENTS.md is 32,768 bytes, within the 32,768-byte limit that Codex reads by default.\n"
    )


def test_one_byte_over_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "AGENTS.md").write_bytes(b"x" * (LIMIT + 1))
    assert check_agents_md.main(root=tmp_path) == 1
    out = capsys.readouterr().out
    assert out.startswith("AGENTS.md is 32,769 bytes, 1 over the 32,768-byte limit that Codex reads by default.\n")
    assert "topic documents" in out
    # It never shortens the file.
    assert (tmp_path / "AGENTS.md").stat().st_size == LIMIT + 1


def test_counts_bytes_not_characters(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # 8,193 four-byte characters: within the limit in characters, over it in bytes.
    text = "\U0001f600" * (LIMIT // 4 + 1)
    assert len(text) < LIMIT
    (tmp_path / "AGENTS.md").write_text(text, encoding="utf-8")
    assert check_agents_md.main(root=tmp_path) == 1
    assert "AGENTS.md is 32,772 bytes" in capsys.readouterr().out

    (tmp_path / "AGENTS.md").write_text("é" * (LIMIT // 2), encoding="utf-8")
    assert check_agents_md.main(root=tmp_path) == 0


def test_exit_zero_forgives_size_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "AGENTS.md").write_bytes(b"x" * (LIMIT + 1))
    assert check_agents_md.main(exit_zero=True, root=tmp_path) == 0
    assert "1 over the 32,768-byte limit" in capsys.readouterr().out

    (tmp_path / "AGENTS.md").unlink()
    (tmp_path / "AGENTS.md").mkdir()
    assert check_agents_md.main(exit_zero=True, root=tmp_path) == 1
    assert capsys.readouterr().out.startswith("Can't read AGENTS.md: ")


def test_follows_a_symlink(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "docs.md").write_bytes(b"x" * (LIMIT + 1))
    (tmp_path / "AGENTS.md").symlink_to("docs.md")
    assert check_agents_md.main(root=tmp_path) == 1
    capsys.readouterr()


def test_run_reads_the_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_bytes(b"x" * (LIMIT + 1))
    assert check_agents_md.run([]) == 1
    assert check_agents_md.run(["--exit-zero"]) == 0
    capsys.readouterr()


def test_max_bytes_from_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.repoutils.agents-md]\nmax-bytes = 40000\n")
    (tmp_path / "AGENTS.md").write_bytes(b"x" * 40_000)
    assert check_agents_md.max_bytes(tmp_path) == 40_000
    assert check_agents_md.main(root=tmp_path) == 0
    assert capsys.readouterr().out == "AGENTS.md is 40,000 bytes, within the 40,000-byte limit.\n"

    (tmp_path / "AGENTS.md").write_bytes(b"x" * 40_001)
    assert check_agents_md.main(root=tmp_path) == 1
    out = capsys.readouterr().out
    assert out.startswith("AGENTS.md is 40,001 bytes, 1 over the 40,000-byte limit.\n")
    assert "[tool.repoutils.agents-md] max-bytes" in out


def test_max_bytes_defaults_without_config(tmp_path: Path) -> None:
    assert check_agents_md.max_bytes(tmp_path) == LIMIT
    (tmp_path / "pyproject.toml").write_text("[tool.repoutils]\n")
    assert check_agents_md.max_bytes(tmp_path) == LIMIT


def test_bad_max_bytes_fails_even_with_exit_zero(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.repoutils.agents-md]\nmax-bytes = -1\n")
    with pytest.raises(config.ConfigError, match="max-bytes must be a whole number"):
        check_agents_md.main(exit_zero=True, root=tmp_path)


def test_option_overrides_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text("[tool.repoutils.agents-md]\nmax-bytes = 10\n")
    (tmp_path / "AGENTS.md").write_bytes(b"x" * 20)
    assert check_agents_md.run([]) == 1
    assert check_agents_md.run(["--max-bytes", "20"]) == 0
    capsys.readouterr()
    with pytest.raises(SystemExit):
        check_agents_md.run(["--max-bytes", "-1"])
    assert "must be 0 or more" in capsys.readouterr().err
