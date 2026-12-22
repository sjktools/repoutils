import shutil
import sys
from pathlib import Path

import pytest

from repoutils import config
from repoutils.commands import check_duplicate_code

# A fake pylint, which records its arguments and its working directory, then exits $FAKE_PYLINT_EXIT.
FAKE_PYLINT = f"""#!{sys.executable}
import os, sys
with open(os.environ["FAKE_PYLINT_ARGS"], "w") as f:
    f.write("\\n".join([os.getcwd(), *sys.argv[1:]]))
print("pylint's stdout")
sys.exit(int(os.environ["FAKE_PYLINT_EXIT"]))
"""

# A function long enough that two copies of it are a duplicate of 20 lines or more.
BLOCK = "def f(x):\n" + "".join(f"    x = x + {i}\n" for i in range(24)) + "    return x\n"


@pytest.fixture
def fake_pylint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Puts a fake pylint alone on PATH, and returns the file it records its arguments in."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    pylint = bin_dir / "pylint"
    pylint.write_text(FAKE_PYLINT)
    pylint.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    args = tmp_path / "args"
    monkeypatch.setenv("FAKE_PYLINT_ARGS", str(args))
    monkeypatch.setenv("FAKE_PYLINT_EXIT", "0")
    return args


def _flags(min_lines: int) -> list[str]:
    return [
        "--persistent=n",
        "--score=n",
        "--disable=all",
        "--enable=duplicate-code",
        f"--min-similarity-lines={min_lines}",
    ]


def test_defaults(fake_pylint: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    assert check_duplicate_code.main(root=tmp_path) == 0
    assert fake_pylint.read_text().split("\n") == [str(tmp_path), *_flags(20), "src"]
    assert capfd.readouterr().out == "pylint's stdout\nNo duplicate blocks of 20 or more lines in src.\n"


def test_settings_from_config(fake_pylint: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.repoutils.duplicate-code]\nmin-similarity-lines = 12\npaths = ["pkg", "scripts"]\n'
    )
    assert check_duplicate_code.main(root=tmp_path) == 0
    assert fake_pylint.read_text().split("\n")[1:] == [*_flags(12), "pkg", "scripts"]
    # The command line overrides each setting.
    assert check_duplicate_code.main(min_lines=8, root=tmp_path) == 0
    assert fake_pylint.read_text().split("\n")[1:] == [*_flags(8), "pkg", "scripts"]
    assert check_duplicate_code.main(paths=["-odd"], root=tmp_path) == 0
    assert fake_pylint.read_text().split("\n")[1:] == [*_flags(12), "./-odd"]
    capfd.readouterr()


@pytest.mark.parametrize(
    ("toml", "error"),
    [
        ("min-similarity-lines = 0", "min-similarity-lines must be a whole number, 1 or more"),
        ("min-similarity-lines = -1", "min-similarity-lines must be a whole number, 1 or more"),
        ("min-similarity-lines = '20'", "min-similarity-lines must be a whole number, 1 or more"),
        ("min-similarity-lines = true", "min-similarity-lines must be a whole number, 1 or more"),
        ("paths = 'src'", "paths must be a list of strings"),
        ("paths = []", "paths must name at least one file or directory"),
    ],
)
def test_bad_settings(tmp_path: Path, toml: str, error: str) -> None:
    (tmp_path / "pyproject.toml").write_text(f"[tool.repoutils.duplicate-code]\n{toml}\n")
    with pytest.raises(config.ConfigError, match=f"^\\[tool.repoutils.duplicate-code\\] {error}$"):
        check_duplicate_code.settings(tmp_path)


def test_duplicates_fail_unless_exit_zero(
    fake_pylint: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FAKE_PYLINT_EXIT", "8")
    assert check_duplicate_code.main(root=tmp_path) == 1
    err = capfd.readouterr().err
    assert err.startswith("pylint found blocks of 20 or more lines in two places (see above).")
    assert "`# pylint: disable=duplicate-code`" in err
    assert check_duplicate_code.main(exit_zero=True, root=tmp_path) == 0
    assert "pylint found blocks" in capfd.readouterr().err


@pytest.mark.parametrize("code", [1, 2, 9, 32])
def test_other_pylint_failures_fail_even_with_exit_zero(
    fake_pylint: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], code: int
) -> None:
    monkeypatch.setenv("FAKE_PYLINT_EXIT", str(code))
    assert check_duplicate_code.main(exit_zero=True, root=tmp_path) == code
    assert capfd.readouterr().err == f"repoutils check-duplicate-code: pylint failed (exit code {code})\n"


def test_missing_pylint_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert check_duplicate_code.main(exit_zero=True, root=tmp_path) == 1
    assert capfd.readouterr().err.startswith("repoutils check-duplicate-code: can't run pylint: ")


def test_run_reads_the_current_directory(
    fake_pylint: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text("[tool.repoutils.duplicate-code]\nmin-similarity-lines = 30\n")
    assert check_duplicate_code.run(["a.py", "b"]) == 0
    assert fake_pylint.read_text().split("\n")[1:] == [*_flags(30), "a.py", "b"]
    assert check_duplicate_code.run(["--min-similarity-lines", "5"]) == 0
    assert fake_pylint.read_text().split("\n")[1:] == [*_flags(5), "src"]
    monkeypatch.setenv("FAKE_PYLINT_EXIT", "8")
    assert check_duplicate_code.run([]) == 1
    assert check_duplicate_code.run(["--exit-zero"]) == 0
    capfd.readouterr()
    with pytest.raises(SystemExit):
        check_duplicate_code.run(["--min-similarity-lines", "0"])
    assert "must be 1 or more" in capfd.readouterr().err


@pytest.mark.skipif(shutil.which("pylint") is None, reason="needs pylint, from the dev group")
def test_real_pylint(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text(BLOCK)
    (src / "b.py").write_text(BLOCK.replace("def f", "def g"))
    assert check_duplicate_code.main(root=tmp_path) == 1
    out, err = capfd.readouterr()
    assert "R0801" in out
    assert "pylint found blocks of 20 or more lines" in err
    assert check_duplicate_code.main(min_lines=30, root=tmp_path) == 0
    assert "No duplicate blocks of 30 or more lines in src." in capfd.readouterr().out

    # A file pylint can't parse fails, even with --exit-zero.
    (src / "c.py").write_text("def (:\n")
    assert check_duplicate_code.main(min_lines=30, exit_zero=True, root=tmp_path) == 2
    out, err = capfd.readouterr()
    assert "syntax-error" in out
    assert err == "repoutils check-duplicate-code: pylint failed (exit code 2)\n"

    # A disable comment in one copy leaves that copy out.
    (src / "c.py").unlink()
    (src / "b.py").write_text("# pylint: disable=duplicate-code\n" + BLOCK.replace("def f", "def g"))
    assert check_duplicate_code.main(root=tmp_path) == 0
    capfd.readouterr()
