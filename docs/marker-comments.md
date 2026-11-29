# Marker comments from an external script

This how-to shows how a script that is not part of a repoutils project can use repoutils to find and post issue and pull request comments.
Each comment that repoutils posts starts with a hidden marker, so that a later run can find it.

## Running repoutils

The script does not need a `pyproject.toml` or a checkout of the repository.
Run repoutils with `uvx`, and give the repository with `--repo`:

```sh
uvx repoutils find-comment 42 --name greeting --repo owner/name
```

To run the same version each time, pin it, as in `uvx repoutils@<version>`.
`find-comment` and `post-comment --keep-previous` are in the releases after 0.5.5.

Both commands get their settings in this order:

- The token is `$GITHUB_TOKEN`, or if that is not set, the output of `gh auth token`.
- The repository is `--repo`, or `$GITHUB_REPOSITORY` (which GitHub Actions sets), or the current repository of `gh`.

The token needs read access to issues and pull requests to find a comment, and write access to post one.

## The marker

The marker is an HTML comment, `<!-- repoutils-<name> -->`, where `<name>` is the `--name` that you give.
For example, `--name greeting` gives the marker `<!-- repoutils-greeting -->`.
GitHub does not show it when it shows the comment.

A comment matches only if its body starts with the marker.
A comment that has the marker in another place does not match.

The `repoutils` part is the `comment-prefix` setting.
If the current directory has a `pyproject.toml` that sets `comment-prefix` in `[tool.repoutils]`, the marker uses that value instead.
To make sure that the script always uses the default marker, run it from a directory that does not have that setting.

## Checking whether a comment exists

`repoutils find-comment <number> --name <name>` prints JSON such as:

```json
{
  "found": true,
  "marker": "<!-- repoutils-greeting -->",
  "comments": [
    {
      "id": 123456789,
      "url": "https://github.com/owner/name/issues/42#issuecomment-123456789",
      "author": "octocat",
      "created_at": "2026-11-29T00:00:00Z",
      "updated_at": "2026-11-29T00:00:00Z"
    }
  ]
}
```

`<number>` is the number of an issue or a pull request.
`comments` lists the matching comments, oldest first, and is empty when `found` is `false`.
`author` is `null` for a comment from a deleted account.

The exit code tells a result from an error:

| Exit code | Meaning |
| --- | --- |
| `0` | The check worked. Read `found` for the result, which can be `true` or `false`. |
| `1` | The check did not work, for example because a request to GitHub failed or `gh` is not logged in. The command prints the error to standard error and prints no JSON. |
| `2` | The arguments are not correct. |

By default, a comment from any author matches.
Anyone who can comment can copy a marker into a comment of their own.
To match only the comments of one login, give `--author`, for example `--author github-actions[bot]`.

This shell script stops if the comment exists, and stops with an error if the check does not work:

```sh
set -euo pipefail
result=$(uvx repoutils find-comment "$number" --name greeting --repo owner/name)
if jq -e .found <<<"$result" >/dev/null; then
    echo "Issue $number already has the comment."
    exit 0
fi
```

Because of `set -e`, the script stops if `find-comment` exits with `1`.
`jq -e` exits with `0` only when `found` is `true`.

## Posting a comment

`repoutils post-comment <number> <file> --name <name>` posts the Markdown file `<file>` as a comment, with the marker on the first line.
`<number>` is the number of an issue or a pull request.

The command has four modes, and you can give only one of their options:

| Option | If an earlier comment with the marker exists | If no earlier comment exists |
| --- | --- | --- |
| None | Edits the newest earlier comment, and deletes the older ones. | Posts a new comment. |
| `--update-only` | Edits the newest earlier comment, and deletes the older ones. | Posts nothing. |
| `--hide-previous` | Posts a new comment, and hides the earlier ones as outdated. | Posts a new comment. |
| `--keep-previous` | Posts a new comment, and does not change the earlier ones. | Posts a new comment. |

Use the modes for these purposes:

- Use no option for a status that has only one current value, such as a report that each run replaces.
  The comment stays in the same place in the conversation.
- Use `--update-only` to change a comment that an earlier run posted, for example to say that a problem is fixed, without adding a comment where there was none.
- Use `--hide-previous` when the history of the reports is useful, but only the newest report must be visible.
- Use `--keep-previous` when each comment is a separate message, such as a greeting or a notice for each event.

Each mode except `--keep-previous` finds the earlier comments differently from `find-comment`:

- With no option or with `--update-only`, the command finds only the comments of one login.
  That login is `--author`, or if you do not give `--author`, the login of the token.
  The command can get the login only for a user token, so give `--author github-actions[bot]` for the token of a workflow.
- With `--hide-previous`, the command finds only the comments that the user of the token posted.

To post the comment only if `find-comment` found no comment, use `--keep-previous` after the check:

```sh
uvx repoutils post-comment "$number" greeting.md --name greeting --repo owner/name --keep-previous
```

Two runs that start at the same time can both find no comment, and both post one.
With no option, `post-comment` has the same race, but its next run edits the newest comment and deletes the others.
If only one comment may exist at any time, run the check and the post one at a time, for example with a `concurrency` group in GitHub Actions.

`post-comment` exits with `0` when it posted or edited the comment, or when it posted nothing because of `--update-only` or `--commit`.
It exits with `1` on an error, and with `2` when the arguments are not correct.

`--commit` makes the command post nothing if the head commit of a pull request is not that commit.
It works only for pull requests.
