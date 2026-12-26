# Making a new project

`repoutils create <directory>` makes a new project that uses repoutils, and commits it, ready for its first push.

```sh
uvx repoutils create my-project --kind app --pypi-publication
```

The directory must not exist, and its parent directory must exist.
The name of the directory is the name of the project, and the import name is that name with each `-` changed to `_`.
The command refuses a name that is not a valid distribution name, or that gives an import name that is not a Python identifier.
It does not check whether the name is free on PyPI, as not every project goes there.

## What it needs

The command checks for these prerequisites before it changes anything, and lists every one that is missing:

- `git`, with `user.name` and `user.email` set.
  The command uses them for the commit and for the author in `pyproject.toml`.
- `uv`, at least the version in the `[tool.uv] required-version` setting of repoutils.
- `just`, at least the `minimum-version` of the justfile of repoutils.
- `gh`, logged in and with the [gh-actions-lock](https://github.com/github/gh-actions-lock) extension.
  Only `gh actions-lock` can write `actions.lock`.

The command also needs network access for `uv lock`, `gh actions-lock` and the checks that call GitHub.
It also asks PyPI for the latest release of repoutils.
It finds the latest release before it changes anything, and exits with code `1` if it can't.

## What it does

1. It creates the directory and runs `git init -b main` in it.
2. It writes the files of the project.
3. It runs `uv lock`, which locks repoutils at the version that the project gets (see [Which repoutils the project uses](#which-repoutils-the-project-uses)), as the actions are at the ref of that version.
   Then it runs `just requirements-fix`, as PyPI can have newer development tools than the lock file of repoutils.
4. It runs `just actions-lock`, which writes `.github/workflows/actions.lock`.
5. It stages every file, including any file that the global Git excludes file of the user ignores.
6. It runs what `just ci` runs, except `lock-check`: `just sync check coverage`.
7. It commits the files on `main`, with the `user.name` and `user.email` that it checked.
8. With `pypi-publication`, it runs `just build smoke` after the commit, as `smoke` compares the commit of the wheel with the commit of the checkout.
   If this step fails, the command deletes the commit again and leaves the files staged.

If a step fails, the command stops and exits with code `1`.
It leaves the directory in place without a commit, so that you can see the cause.
It never creates the GitHub repository and never changes settings on GitHub.

## What it writes

- `pyproject.toml` at version `0.0.0`, which means that the project is not released yet, with the `repoutils` and `dev` dependency groups and the build hooks.
  Its `[tool.repoutils]` tables give the features and labels, the secrets and variables that the workflows use, and the GitHub settings.
- `justfile`, with the standard recipes for the features (see [Checks](checks.md)).
- The standard workflows for the features in `.github/workflows/`, with `actions.lock`, `.github/dependabot.yml` and `.github/jactionlint.yaml`.
- `README.md` and `AGENTS.md`, with `CLAUDE.md` as a symbolic link to `AGENTS.md`.
  Where a symbolic link can't be made, as on Windows without Developer Mode, `CLAUDE.md` is a copy instead.
- The licence in `LICENSE`, `.gitignore`, `.python-version` and an empty `.git-blame-ignore-revs`.
- The package in `src/<import name>/`, with `py.typed`, and tests in `tests/`.
- With `--screenshots`, a placeholder `scripts/screenshots.py`, which saves one blank image so that the screenshots job passes, and `screenshots/.gitignore`.

The versions of uv, just and Python, the minimums of the development tools, and the versions of the actions come from the files of the repoutils that runs the command.

## Options

| Option | What it sets | Default |
| --- | --- | --- |
| `--kind` | `app` gives the project a command, with a `[project.scripts]` entry and `__main__.py`. `library` gives it neither. | `library` |
| `--pypi-publication` | The `pypi-publication` feature: the build, the TestPyPI and PyPI publish workflow, and the release jobs. | off |
| `--screenshots` | The `screenshots` feature, with the placeholder script. | off |
| `--djlint` | The `djlint` feature, which lints and formats templates with djLint. | off |
| `--license` | The licence: `MIT-0`, `MIT`, `Apache-2.0` or `BSD-3-Clause`. | `MIT-0` |
| `--description` | The one-line description in `pyproject.toml` and `README.md`. | a placeholder that the prose checks accept |
| `--python` | The oldest Python that the project supports, such as `3.13`. It can't be older than the oldest Python that repoutils supports. | the minor version before the latest one |
| `--owner` | The GitHub user or organization of the repository, for its links. | the user that `gh` is logged in as |
| `--repoutils-from` | Where the project gets repoutils from: `latest` for the latest release on PyPI, or `running` for the repoutils that runs the command (see [Which repoutils the project uses](#which-repoutils-the-project-uses)). | `latest` |

## Which repoutils the project uses

By default, the project depends on the latest release of repoutils on PyPI, and uses the composite actions of repoutils at the `v<version>` tag of that release.
It does so however the command itself was installed, as a new project rarely needs anything newer than the latest release, and `downstream bump` moves a project only from one release to the next.
A dev version, or a release that PyPI marks as yanked, is not the latest release.

The files of the project always come from the repoutils that runs the command, so they may not match the release:

- When the running repoutils is newer than the latest release, the command warns that the files may use what the release lacks.
  The running repoutils is newer in these cases:
  - It has a later version.
  - It is a development build.
  - It is a build of a commit after the tag of the release.
  - It is a source checkout with uncommitted changes.
  `just ci` finds a mismatch in commands and recipes, but not in workflows or composite actions, which shows only on GitHub.
- When the running repoutils is older than the latest release, the command warns that the checks of the release may require what the files lack.
  Run the latest version of the command instead, such as with `uvx repoutils@latest create`.

The command prints the warning before it makes the project, and again at the end.

With `--repoutils-from running`, the project depends on the repoutils that runs the command, so that you can test an unreleased version with it:

- A release depends on that version from PyPI, and uses the composite actions of repoutils at its `v<version>` tag.
- A development build, such as one from TestPyPI, depends on that version from TestPyPI.
- A build of a commit after a release depends on repoutils from that commit in Git.
- A source checkout with uncommitted changes depends on repoutils from the path of the checkout, even at a development version.
  The actions of the project are at the commit of the checkout, without those changes, so `check-pins` warns about it.

The last three use the composite actions at the commit of the build, so that commit must be on GitHub.
A project from a path works only on the machine that has that path, so its CI on GitHub can't install repoutils.
Use it to try out uncommitted changes, and make a project to push from a release or a pushed commit.
`downstream bump` moves a project from a development build or a commit to the first release whose tag contains that commit, but never from a path.
So the command prints the step for `DOWNSTREAM_REPOS` for every project except one from a path.
With `--repoutils-from running`, the command refuses a build with uncommitted changes that is not a source checkout, as no index or commit has it.

## Next steps

The command prints the steps for GitHub, in this order:

1. Create the GitHub repository and push `main`, for example with `gh repo create <owner>/<name> --source <directory> --push` and `--public` or `--private`.
   Push `main` first, so that the first pull request has a base with a coverage status.
2. In the directory of the project, run `just github-settings-ensure` to create the environments, rulesets, labels and deploy keys and to change the other settings (see [GitHub settings](github-settings.md)).
3. Set the secrets and variables that `[tool.repoutils.secrets]` and `[tool.repoutils.variables]` list, and run `just github-settings-check` to find any that are missing (see [Secrets and variables](secrets.md)).
4. With `pypi-publication`, add `publish-pypi.yml` of the repository as a trusted publisher of the project on PyPI with the `pypi` environment.
   Add it on TestPyPI too, with the `testpypi` environment.
5. Unless the project is from a path, ask the maintainers of repoutils to add the repository to its `DOWNSTREAM_REPOS` variable, so that each release of repoutils opens a pull request that bumps the project (see [Bumping downstream projects after a release](downstream.md)).
6. With `pypi-publication`, run the Bump Version workflow to make the first release, and merge its pull request.
   `main` stays unreleased until then, as the project starts at version `0.0.0` (see [Unreleased projects](releasing.md#unreleased-projects)).
   This step comes last, as the release needs the deploy key, the environments and the trusted publishers.
