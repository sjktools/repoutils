"""Tell whether a PR or issue has a comment with a marker, as JSON.

The marker is the hidden one that ``repoutils post-comment --name`` puts at the
start of the comment, ``<!-- <comment-prefix>-<name> -->``, where
``comment-prefix`` comes from ``[tool.repoutils]`` (default ``repoutils``). A
comment matches if its body starts with the marker.

It prints ``{"found": ..., "marker": ..., "comments": [...]}``, the matching
comments oldest first, and exits 0 whether it found one or not. It exits 1 only
if it can't tell, such as when a request to GitHub fails, so a script never
mistakes an error for "not found".

Stdlib-only, like every repoutils module."""

import argparse
import json
import os
from typing import Any

from repoutils import config, github
from repoutils.docstrings import summary

PROG = "repoutils find-comment"


def find(repo: str, number: int, marker: str, author: str | None, token: str) -> dict[str, Any]:
    """What find-comment prints: whether number has a comment starting with
    marker (by author, if given), and the comments that do."""
    comments = [
        {
            "id": c["id"],
            "url": c["html_url"],
            # A deleted account's comment has a null user.
            "author": (c["user"] or {}).get("login"),
            "created_at": c["created_at"],
            "updated_at": c["updated_at"],
        }
        for c in github.marked_comments(repo, number, author, marker, token)
    ]
    return {"found": bool(comments), "marker": marker, "comments": comments}


def _run(args: argparse.Namespace) -> None:
    marker = config.marker(args.name)
    token = os.environ.get("GITHUB_TOKEN") or github.gh_output("auth", "token")
    repo = args.repo or github.gh_output("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
    print(json.dumps(find(repo, args.number, marker, args.author, token), indent=2))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=summary(__doc__),
        epilog="Reads comments with $GITHUB_TOKEN, defaulting to `gh auth token`. "
        "Exits 0 whether or not a comment is found, and 1 on an error.",
    )
    parser.add_argument("number", type=int, help="pull request or issue number")
    parser.add_argument("--name", required=True, help="names the comment's marker, as in post-comment's --name")
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY"),
        help="owner/name (default: $GITHUB_REPOSITORY, else gh's current repo)",
    )
    parser.add_argument(
        "--author",
        help="only match comments this login posted, e.g. github-actions[bot] (default: anyone's), "
        "as anyone who can comment can copy a marker",
    )
    args = parser.parse_args(argv)
    return github.guarded(f"{github.annotation('error')}{PROG}: ", lambda: _run(args))


run = main
