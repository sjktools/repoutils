import os
import subprocess
import textwrap
from pathlib import Path

import pytest

ACTION = Path(__file__).parent.parent / ".github" / "actions" / "build-dist" / "action.yml"


def tag_check_script() -> str:
    """The bash of build-dist's "Check tag matches version" step."""
    text = ACTION.read_text(encoding="utf-8")
    step = text.split("    - name: Check tag matches version\n", 1)[1].split("\n    - name: ", 1)[0]
    return textwrap.dedent(step.split("      run: |\n", 1)[1])


def run_tag_check(tmp_path: Path, version: str, tag: str) -> subprocess.CompletedProcess[str]:
    # A uv that prints the version, as `uv version --short` does.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv = bin_dir / "uv"
    uv.write_text(f"#!/bin/sh\necho {version}\n", encoding="utf-8")
    uv.chmod(0o755)
    env = os.environ | {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "GITHUB_REF_NAME": tag}
    return subprocess.run(
        ["bash", "-e", "-c", tag_check_script()], env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(("version", "tag"), [("1.2.3", "v1.2.3"), ("0.0.1", "v0.0.1")])
def test_tag_check_passes_a_matching_tag(tmp_path: Path, version: str, tag: str) -> None:
    result = run_tag_check(tmp_path, version, tag)
    assert (result.returncode, result.stdout) == (0, "")


def test_tag_check_refuses_another_tag(tmp_path: Path) -> None:
    result = run_tag_check(tmp_path, "1.2.3", "v1.2.4")
    assert result.returncode == 1
    assert "::error::Tag v1.2.4 does not match pyproject.toml version 1.2.3" in result.stdout


def test_tag_check_refuses_v0_0_0(tmp_path: Path) -> None:
    result = run_tag_check(tmp_path, "0.0.0", "v0.0.0")
    assert result.returncode == 1
    assert "::error::Version 0.0.0 means the project isn't released yet" in result.stdout
