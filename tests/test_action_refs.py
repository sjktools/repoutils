from pathlib import Path

import pytest

from repoutils import action_refs
from repoutils.action_refs import FixResult, Use


def test_all_uses_scans_workflows_and_composite_actions(tmp_path: Path) -> None:
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/actions/setup").mkdir(parents=True)
    (tmp_path / ".github/actions/nested/deep").mkdir(parents=True)
    (tmp_path / ".github/workflows/ci.yml").write_text(
        "jobs:\n"
        "  reuse:\n"
        "    uses: Org/Repo/.github/workflows/reusable.yml@v1.0.0\n"
        "  build:\n"
        "    steps:\n"
        "      # uses: actions/checkout@v1\n"
        "      - uses: actions/checkout@v7.0.1\n"
        '      - uses: "astral-sh/setup-uv@v10.4.1"  # pinned\n'
        "      -   uses: 'extractions/setup-just@v3.0.0'\n"
        "      - uses: ./.github/actions/setup\n"
        "      - uses: $/.github/actions/setup\n"
        "      - uses: docker://alpine:3.20\n"
        "      - uses: docker://ghcr.io/astral-sh/uv@sha256:abc\n"
        "      - run: |\n"
        "          uses: actions/checkout@v2\n"
        "\n"
        "          - uses: astral-sh/setup-uv@v1\n"
        "        shell: bash\n"
    )
    (tmp_path / ".github/actions/setup/action.yml").write_text(
        "name: Setup\n"
        "description: >-\n"
        "  uses: actions/checkout@v3\n"
        "runs:\n"
        "  using: composite\n"
        "  steps:\n"
        "    - uses: astral-sh/setup-uv@v10.4.0\n"
    )
    (tmp_path / ".github/actions/nested/deep/action.yaml").write_text(
        "runs:\n  using: composite\n  steps:\n    - uses: actions/checkout@v7.0.1\n"
    )
    # Non-action.yml files under .github/actions are ignored.
    (tmp_path / ".github/actions/setup/other.yml").write_text("steps:\n  - uses: actions/checkout@v9\n")

    assert action_refs.all_uses(tmp_path) == [
        Use(".github/actions/nested/deep/action.yaml", 4, "actions/checkout", "v7.0.1"),
        Use(".github/actions/setup/action.yml", 7, "astral-sh/setup-uv", "v10.4.0"),
        Use(".github/workflows/ci.yml", 3, "Org/Repo/.github/workflows/reusable.yml", "v1.0.0"),
        Use(".github/workflows/ci.yml", 7, "actions/checkout", "v7.0.1"),
        Use(".github/workflows/ci.yml", 8, "astral-sh/setup-uv", "v10.4.1"),
        Use(".github/workflows/ci.yml", 9, "extractions/setup-just", "v3.0.0"),
    ]


def test_all_uses_raises_value_error_on_invalid_utf8(tmp_path: Path) -> None:
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/bad.yml").write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match=r"\.github/workflows/bad\.yml: not valid UTF-8"):
        action_refs.all_uses(tmp_path)


def test_use_repo_is_lower_case_owner_and_repo() -> None:
    assert Use("f", 1, "Actions/Checkout", "v1").repo == "actions/checkout"
    assert Use("f", 1, "Org/Repo/.github/actions/MyAction", "v1").repo == "org/repo"


def test_use_where_names_an_action_in_a_subdirectory() -> None:
    assert Use("f.yml", 3, "Actions/Checkout", "v1").where == "f.yml:3"
    assert Use("f.yml", 3, "github/codeql-action/init", "v4").where == "github/codeql-action/init at f.yml:3"


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("v10.4.1", (10, 4, 1)),
        ("v10.4.0", (10, 4)),
        ("v10.10.0", (10, 10)),
        ("v7", (7,)),
        ("v7.0.0", (7,)),
        ("v0.0.0", (0,)),
        ("10.4.1", (10, 4, 1)),
        ("main", None),
        ("v1.2.3-rc1", None),
        ("0123456789abcdef0123456789abcdef01234567", None),
        ("v1.x", None),
        ("", None),
    ],
)
def test_version_key(ref: str, expected: tuple[int, ...] | None) -> None:
    assert action_refs.version_key(ref) == expected


def test_version_key_numeric_ordering() -> None:
    k1 = action_refs.version_key("v10.2.0")
    k2 = action_refs.version_key("v10.10.0")
    k3 = action_refs.version_key("v7")
    k4 = action_refs.version_key("v7.0.1")
    assert k1 is not None and k2 is not None and k1 < k2
    assert k3 is not None and k4 is not None and k3 < k4


def test_check_reports_mismatches_deterministically(tmp_path: Path) -> None:
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/actions/setup").mkdir(parents=True)
    (tmp_path / ".github/workflows/ci.yml").write_text(
        "jobs:\n"
        "  a:\n"
        "    steps:\n"
        "      - uses: Actions/Checkout@v7.0.1\n"
        "      - uses: astral-sh/setup-uv@v10.10.0\n"
        "      - uses: some/action@main\n"
    )
    (tmp_path / ".github/actions/setup/action.yml").write_text(
        "runs:\n"
        "  using: composite\n"
        "  steps:\n"
        "    - uses: actions/checkout@v7.0.1\n"
        "    - uses: astral-sh/setup-uv@v10.2.0\n"
        "    - uses: some/action@v1.0.0\n"
    )
    assert action_refs.check(tmp_path) == [
        "astral-sh/setup-uv uses multiple refs: v10.2.0 (.github/actions/setup/action.yml:5), "
        "v10.10.0 (.github/workflows/ci.yml:5)",
        "some/action uses multiple refs: main (.github/workflows/ci.yml:6), "
        "v1.0.0 (.github/actions/setup/action.yml:6)",
    ]


def test_check_groups_by_repository_and_compares_refs_as_written(tmp_path: Path) -> None:
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/ci.yml").write_text(
        "jobs:\n"
        "  a:\n"
        "    steps:\n"
        "      - uses: github/codeql-action/init@v3\n"
        "      - uses: GitHub/CodeQL-Action/analyze@v4\n"
        "      - uses: actions/checkout@v7\n"
        "      - uses: actions/checkout@V7\n"
        "      - uses: org/repo/.github/actions/A@v1\n"
        "      - uses: org/repo/.github/actions/a@v1\n"
    )
    assert action_refs.check(tmp_path) == [
        "actions/checkout uses multiple refs: V7 (.github/workflows/ci.yml:7), v7 (.github/workflows/ci.yml:6)",
        "github/codeql-action uses multiple refs: "
        "v3 (github/codeql-action/init at .github/workflows/ci.yml:4), "
        "v4 (GitHub/CodeQL-Action/analyze at .github/workflows/ci.yml:5)",
    ]


def test_fix_updates_composite_actions_and_preserves_formatting(tmp_path: Path) -> None:
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/actions/a").mkdir(parents=True)
    (tmp_path / ".github/actions/b").mkdir(parents=True)
    (tmp_path / ".github/workflows/ci.yml").write_text(
        "jobs:\n  a:\n    steps:\n      - uses: astral-sh/setup-uv@v10.4.1\n"
    )
    action_a = (
        "runs:\r\n"
        "  using: composite\r\n"
        "  steps:\r\n"
        '    - uses: "astral-sh/setup-uv@v10.4.0"  # comment\r\n'
        "    - uses: 'actions/checkout@v7.0.0'\r\n"
    )
    (tmp_path / ".github/actions/a/action.yml").write_bytes(action_a.encode())
    (tmp_path / ".github/actions/b/action.yml").write_text(
        "runs:\n  using: composite\n  steps:\n    - uses: actions/checkout@v7.0.1\n"
    )

    result = action_refs.fix(tmp_path)
    assert result == FixResult(files=[".github/actions/a/action.yml"], count=2, skipped=[])
    expected_a = action_a.replace("v10.4.0", "v10.4.1").replace("v7.0.0", "v7.0.1")
    assert (tmp_path / ".github/actions/a/action.yml").read_bytes() == expected_a.encode()
    assert action_refs.check(tmp_path) == []


def test_fix_never_modifies_workflow_files(tmp_path: Path) -> None:
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/actions/a").mkdir(parents=True)
    (tmp_path / ".github/actions/b").mkdir(parents=True)
    workflow = "jobs:\n  a:\n    steps:\n      - uses: astral-sh/setup-uv@v10.4.0\n"
    (tmp_path / ".github/workflows/ci.yml").write_text(workflow)
    (tmp_path / ".github/actions/a/action.yml").write_text(
        "runs:\n  using: composite\n  steps:\n    - uses: astral-sh/setup-uv@v10.4.1\n"
    )
    (tmp_path / ".github/actions/b/action.yml").write_text(
        "runs:\n  using: composite\n  steps:\n    - uses: astral-sh/setup-uv@v10.3.0\n"
    )

    result = action_refs.fix(tmp_path)
    assert result == FixResult(
        files=[".github/actions/b/action.yml"],
        count=1,
        skipped=[
            "skipping astral-sh/setup-uv in workflow files (update to v10.4.1 by hand): "
            ".github/workflows/ci.yml:4 (v10.4.0)"
        ],
    )
    assert (tmp_path / ".github/workflows/ci.yml").read_text() == workflow
    assert "v10.4.1" in (tmp_path / ".github/actions/b/action.yml").read_text()
    # Workflow mismatch still fails check().
    assert action_refs.check(tmp_path) == [
        "astral-sh/setup-uv uses multiple refs: v10.4.0 (.github/workflows/ci.yml:4), "
        "v10.4.1 (.github/actions/a/action.yml:4, .github/actions/b/action.yml:4)"
    ]


@pytest.mark.parametrize(
    ("ref_a", "ref_b", "reason"),
    [
        ("v1.0.0", "main", "non-version ref (main)"),
        ("v1.0.0", "v1.0.1-rc1", "non-version ref (v1.0.1-rc1)"),
        ("v1.0.0", "0123456789abcdef0123456789abcdef01234567", "non-version ref"),
        ("v7", "v7.0.0", "ambiguous newest version (v7, v7.0.0)"),
        ("v1.0.0", "1.0.0", "refs mix 'v'-prefixed and unprefixed versions"),
        ("v2.0.0", "1.0.0", "refs mix 'v'-prefixed and unprefixed versions"),
    ],
)
def test_fix_skips_non_version_and_ambiguous_refs(tmp_path: Path, ref_a: str, ref_b: str, reason: str) -> None:
    (tmp_path / ".github/actions/a").mkdir(parents=True)
    (tmp_path / ".github/actions/b").mkdir(parents=True)
    (tmp_path / ".github/actions/a/action.yml").write_text(f"steps:\n  - uses: some/action@{ref_a}\n")
    (tmp_path / ".github/actions/b/action.yml").write_text(f"steps:\n  - uses: some/action@{ref_b}\n")

    result = action_refs.fix(tmp_path)
    assert result.files == []
    assert result.count == 0
    assert len(result.skipped) == 1
    assert reason in result.skipped[0]


def test_move_refuses_concurrent_modification(tmp_path: Path) -> None:
    (tmp_path / ".github/actions/a").mkdir(parents=True)
    action = tmp_path / ".github/actions/a/action.yml"
    action.write_text("steps:\n  - uses: some/action@v1\n")
    uses = action_refs.all_uses(tmp_path)
    action.write_text("steps:\n  - uses: some/action@v2\n")
    with pytest.raises(RuntimeError, match=r"action\.yml:2 changed while updating action refs"):
        action_refs.move(tmp_path, [(uses[0], "v3")])


def test_all_uses_reads_quoted_keys_and_skips_quoted_block_scalars(tmp_path: Path) -> None:
    (tmp_path / ".github/actions/setup").mkdir(parents=True)
    (tmp_path / ".github/actions/setup/action.yml").write_text(
        "runs:\n"
        "  using: composite\n"
        "  steps:\n"
        '    - "uses": a/b@v1\n'
        "    - 'uses' : a/c@v1\n"
        '    - "run": |\n'
        "        uses: a/b@v0\n"
        "      shell: bash\n"
    )
    assert action_refs.all_uses(tmp_path) == [
        Use(".github/actions/setup/action.yml", 4, "a/b", "v1"),
        Use(".github/actions/setup/action.yml", 5, "a/c", "v1"),
    ]
