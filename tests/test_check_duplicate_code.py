import json
import shutil
import sys
from pathlib import Path

import pytest

from repoutils import config
from repoutils.commands import check_duplicate_code

# A fake pylint, which records its arguments and its working directory, prints
# $FAKE_PYLINT_STDOUT and exits $FAKE_PYLINT_EXIT.
FAKE_PYLINT = f"""#!{sys.executable}
import os, sys
with open(os.environ["FAKE_PYLINT_ARGS"], "w", encoding="utf-8") as f:
    f.write("\\n".join([os.getcwd(), *sys.argv[1:]]))
sys.stdout.write(os.environ["FAKE_PYLINT_STDOUT"])
sys.exit(int(os.environ["FAKE_PYLINT_EXIT"]))
"""

DUPLICATE: dict[str, object] = {
    "type": "refactor",
    "path": "src/b.py",
    "line": 1,
    "symbol": "duplicate-code",
    "message-id": "R0801",
    "message": "Similar lines in 2 files",
}
SYNTAX_ERROR: dict[str, object] = {
    "type": "error",
    "path": "src/c.py",
    "line": 1,
    "symbol": "syntax-error",
    "message-id": "E0001",
    "message": "Parsing failed",
}


def _block(lines: int) -> str:
    """A function whose body and return are lines - 1 lines, which two copies of it share."""
    return "def f(x):\n" + "".join(f"    x = x + {i}\n" for i in range(lines - 2)) + "    return x\n"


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
    _pylint_gives(monkeypatch, [], 0)
    return args


def _pylint_gives(monkeypatch: pytest.MonkeyPatch, messages: list[dict[str, object]] | str, code: int) -> None:
    monkeypatch.setenv("FAKE_PYLINT_STDOUT", messages if isinstance(messages, str) else json.dumps(messages))
    monkeypatch.setenv("FAKE_PYLINT_EXIT", str(code))


def _flags(min_lines: int) -> list[str]:
    return [
        "--persistent=n",
        "--score=n",
        "--disable=all",
        "--enable=duplicate-code",
        f"--min-similarity-lines={min_lines}",
        "--output-format=json",
    ]


def test_defaults(fake_pylint: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    assert check_duplicate_code.main(root=tmp_path) == 0
    assert fake_pylint.read_text(encoding="utf-8").split("\n") == [str(tmp_path), *_flags(20), "src"]
    assert capfd.readouterr().out == "No duplicate blocks of more than 20 lines in src.\n"


def test_settings_from_config(fake_pylint: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.repoutils.duplicate-code]\nmin-similarity-lines = 12\npaths = ["pkg", "scripts"]\n'
    )
    assert check_duplicate_code.main(root=tmp_path) == 0
    assert fake_pylint.read_text(encoding="utf-8").split("\n")[1:] == [*_flags(12), "pkg", "scripts"]
    # The command line overrides each setting.
    assert check_duplicate_code.main(min_lines=8, root=tmp_path) == 0
    assert fake_pylint.read_text(encoding="utf-8").split("\n")[1:] == [*_flags(8), "pkg", "scripts"]
    # A path that pylint would read as an option gets ./ in front.
    assert check_duplicate_code.main(paths=["-odd"], root=tmp_path) == 0
    assert fake_pylint.read_text(encoding="utf-8").split("\n")[1:] == [*_flags(12), "./-odd"]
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


@pytest.mark.parametrize("code", [8, 0])
def test_duplicates_fail_unless_exit_zero(
    fake_pylint: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], code: int
) -> None:
    # Exit code 0 is what pylint gives with the project's own exit-zero or fail-under settings.
    _pylint_gives(monkeypatch, [DUPLICATE], code)
    assert check_duplicate_code.main(root=tmp_path) == 1
    out, err = capfd.readouterr()
    assert out == "src/b.py:1: R0801 Similar lines in 2 files\n"
    assert err.startswith("pylint found blocks of more than 20 lines in two places (see above).")
    assert "`# pylint: disable=duplicate-code`" in err
    assert check_duplicate_code.main(exit_zero=True, root=tmp_path) == 0
    assert "pylint found blocks" in capfd.readouterr().err


@pytest.mark.parametrize(
    ("messages", "code", "expected"),
    [
        ([], 1, 1),
        ([], 32, 32),
        ([], 8, 8),
        ([DUPLICATE], 9, 9),
        ([SYNTAX_ERROR], 2, 2),
        ([DUPLICATE, SYNTAX_ERROR], 10, 10),
        # pylint's exit code with the project's own exit-zero setting.
        ([SYNTAX_ERROR], 0, 1),
    ],
)
def test_other_pylint_failures_fail_even_with_exit_zero(
    fake_pylint: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    messages: list[dict[str, object]],
    code: int,
    expected: int,
) -> None:
    _pylint_gives(monkeypatch, messages, code)
    assert check_duplicate_code.main(exit_zero=True, root=tmp_path) == expected
    assert capfd.readouterr().err == f"repoutils check-duplicate-code: pylint failed (exit code {code})\n"


@pytest.mark.parametrize(
    ("stdout", "code", "expected"), [("not json", 0, 1), ("", 0, 1), ('{"a": 1}', 0, 1), ("[1]", 8, 8)]
)
def test_output_that_isnt_a_report_fails(
    fake_pylint: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    stdout: str,
    code: int,
    expected: int,
) -> None:
    _pylint_gives(monkeypatch, stdout, code)
    assert check_duplicate_code.main(exit_zero=True, root=tmp_path) == expected
    out, err = capfd.readouterr()
    assert out == stdout
    assert err == "repoutils check-duplicate-code: pylint's output isn't a JSON report\n"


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
    assert fake_pylint.read_text(encoding="utf-8").split("\n")[1:] == [*_flags(30), "a.py", "b"]
    assert check_duplicate_code.run(["--min-similarity-lines", "5"]) == 0
    assert fake_pylint.read_text(encoding="utf-8").split("\n")[1:] == [*_flags(5), "src"]
    _pylint_gives(monkeypatch, [DUPLICATE], 8)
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
    # The two files share 21 lines: all but the def line.
    (src / "a.py").write_text(_block(22))
    (src / "b.py").write_text(_block(22).replace("def f", "def g"))
    assert check_duplicate_code.main(root=tmp_path) == 1
    out, err = capfd.readouterr()
    assert "R0801 Similar lines in 2 files" in out
    assert "pylint found blocks of more than 20 lines" in err
    # pylint reports only a block of more than min-similarity-lines lines.
    assert check_duplicate_code.main(min_lines=21, root=tmp_path) == 0
    assert capfd.readouterr().out == "No duplicate blocks of more than 21 lines in src.\n"

    # The project's own pylint settings can't make duplicates or a syntax error pass.
    (tmp_path / "pyproject.toml").write_text("[tool.pylint.main]\nexit-zero = true\nfail-under = 0\n")
    assert check_duplicate_code.main(root=tmp_path) == 1
    capfd.readouterr()
    (src / "c.py").write_text("def (:\n")
    assert check_duplicate_code.main(min_lines=21, exit_zero=True, root=tmp_path) == 1
    out, err = capfd.readouterr()
    assert "E0001" in out
    assert err == "repoutils check-duplicate-code: pylint failed (exit code 0)\n"
    (tmp_path / "pyproject.toml").unlink()
    assert check_duplicate_code.main(min_lines=21, exit_zero=True, root=tmp_path) == 2
    capfd.readouterr()

    # A disable comment in one copy leaves that copy out.
    (src / "c.py").unlink()
    (src / "b.py").write_text("# pylint: disable=duplicate-code\n" + _block(22).replace("def f", "def g"))
    assert check_duplicate_code.main(root=tmp_path) == 0
    capfd.readouterr()
