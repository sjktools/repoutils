"""The command tables in README.md and docs/commands.md list every command, in cli.GROUPS' groups and order."""

import re
from pathlib import Path

import pytest

from repoutils import cli

ROOT = Path(__file__).parents[1]
GROUP_TITLES = {"Repo hygiene": "Repository hygiene", "PR reporting": "Pull request reporting"}
ROW = {
    "README.md": re.compile(r"^\| \[`([\w-]+)`\]\(docs/commands\.md#([\w-]+)\) \| "),
    "docs/commands.md": re.compile(r'^\| <a id="([\w-]+)"></a>`([\w-]+)` \| '),
}


def tables(path: str) -> dict[str, list[str]]:
    """Each group heading in the file, with the commands its table lists, in order."""
    groups: dict[str, list[str]] = {}
    group = None
    for line in (ROOT / path).read_text(encoding="utf-8").splitlines():
        heading = re.match(r"^#{2,3} (.+)$", line)
        if heading:
            group = heading.group(1)
            continue
        row = ROW[path].match(line)
        if row:
            assert group is not None, line
            assert row.group(1) == row.group(2), line
            groups.setdefault(group, []).append(row.group(1))
    return groups


@pytest.mark.parametrize("path", sorted(ROW))
def test_tables_list_every_command_in_its_group(path: str) -> None:
    expected = {
        GROUP_TITLES.get(group, group): [command.name for command in commands] for group, commands in cli.GROUPS.items()
    }
    assert tables(path) == expected
