# Build hooks

## Recording the commit in a build

`repoutils` includes a build hook for [hatchling](https://hatch.pypa.io/latest/plugins/build-hook/reference/) that writes the Git commit of a build to a JSON file in the sdist and the wheel.
`repoutils version` reads this file in builds of `repoutils` itself.
Another project that builds with hatchling can use the hook too:

```toml
[build-system]
requires = ["hatchling", "repoutils==<version>"]
build-backend = "hatchling.build"

[tool.hatch.build.hooks.repoutils-build-info]
file = "src/example/build_info.json"
```

`file` is the path of the JSON file in the project.
The project reads the file at runtime itself, for example with `importlib.resources`, as the hook only writes it.
The file has four keys:

- `commit` is the full hash of the commit that Git has checked out.
- `dirty` is `true` if a file in the project differs from that commit, and `false` if no file differs.
  Untracked files count as differences, but files that `.gitignore` excludes do not.
  An empty, untracked `.ok` file at the top of the project does not count either, because some versions of uv add one to their checkout of a Git dependency before they build it.
- `tag` is the nearest tag that `git describe --tags` finds whose name is the `tag-prefix` option followed by a digit.
  The default `tag-prefix` is `v`.
- `distance` is the number of commits from `tag` to the commit.

`commit` and `dirty` are `null` when the project is not in a Git repository with a commit, or when Git is not installed.
`tag` and `distance` are also `null` when Git can reach no such tag, for example in a shallow clone without tags.

A build from a commit after a release has the version of that release, because the version comes from `pyproject.toml`.
Only `distance` tells the two builds apart.
`repoutils version` prints `Release: yes` only for a build with a `distance` of `0` and no uncommitted changes.
For a build with a known `distance` above `0`, it prints how many commits the build is after the tag.
`repoutils --version` adds that number of commits after the tag, for example `repoutils 0.5.4 (1e38044def76, 3 commits after v0.5.4)`.

- A wheel that is built from an sdist gets the file from the sdist, and the hook does not run Git.
- An editable install gets no file, because the commit would be out of date after the next commit.
- The file contains no timestamp, so two builds of the same commit give the same file.

`check-install --wheel dist` checks that a wheel has the file, with the commit of the checkout, and `check-install --version <version>` checks that a release has it.

## Relative links on PyPI

PyPI shows the README of a project as its description, but PyPI cannot resolve a relative link, such as `[AGENTS.md](AGENTS.md)`, because PyPI has no repository.
`repoutils` includes a metadata hook for [hatchling](https://hatch.pypa.io/latest/plugins/metadata-hook/reference/) that makes `README.md` the description, and points its relative links at the files of the build on GitHub.
`repoutils` uses the hook for its own description.
Another project that builds with hatchling can use the hook too:

```toml
[project]
dynamic = ["readme"]

[build-system]
requires = ["hatchling", "repoutils==<version>"]
build-backend = "hatchling.build"

[tool.hatch.metadata.hooks.repoutils-readme]
```

Remove `readme` from `[project]`.
The hook reads `README.md` from the project, and resolves the links from the root of the repository, so the project must be at the root of the repository.

A link goes to the tag of the version, such as `v1.2.0`, when the build is of the commit of that tag and has no uncommitted changes, as the build of a release is.
Otherwise, the link goes to the commit of the build, because a dev version has no tag.
The commit must be on GitHub, as it is for a build that CI publishes.
When the project is not in a Git repository with a commit, the link goes to the tag of the version.

The hook changes these parts of the README:

- A relative link goes to `https://github.com/<owner>/<repo>/blob/<ref>/<path>`.
  This includes a reference definition, such as `[name]: path`.
- A relative image goes to `https://raw.githubusercontent.com/<owner>/<repo>/<ref>/<path>`, because a `blob` URL gives a page, not the image.
- A leading `/`, which GitHub resolves from the root of the repository, is removed.

The hook does not change a link to a heading (`#...`), which PyPI resolves, a link with a scheme, such as `https:` or `mailto:`, or a fenced code block.

The hook has two options:

- `repository` is the URL of the repository on GitHub, such as `https://github.com/owner/repo`.
  The default is the `Repository` or `Source` URL in `[project.urls]`.
- `tag-prefix` is the prefix of the tag of a version.
  The default is `v`.

A wheel that is built from an sdist gets the description of the sdist, because hatchling reads it from the `PKG-INFO` file of the sdist.

## Checking pyproject.toml

`repoutils check-build-hooks` verifies that `pyproject.toml` enables and configures the hatchling hooks.
The standard `check-build-hooks` justfile recipe runs it as part of `just check`.

When `[tool.repoutils] features` includes `pypi-publication`, both `repoutils-readme` and `repoutils-build-info` are required.
Without `pypi-publication`, both hooks are optional, because the readme hook only matters on a package index and the build-info hook writes nothing for an editable install.
Even without `pypi-publication`, the command still validates any hook that the project enables.

The command verifies these rules:

- `[build-system] build-backend` is `hatchling.build` whenever either hook is required or enabled.
- When the readme hook is enabled, `"readme"` is in `[project] dynamic` and `[project] readme` is absent.
- When the readme hook is not enabled, `"readme"` is not in `[project] dynamic`.
- When the build-info hook is enabled, its table sets `file` to a non-empty path.
- In `repoutils` itself (`[project] name = "repoutils"`), the hooks are enabled by path under `[tool.hatch.metadata.hooks.custom]` and `[tool.hatch.build.hooks.custom]`, because building `repoutils` cannot depend on `repoutils`.
- In any other project, the readme hook is enabled under `[tool.hatch.metadata.hooks.repoutils-readme]` and the build-info hook under `[tool.hatch.build.hooks.repoutils-build-info]`.
  When either hook is required or enabled, `[build-system] requires` pins `repoutils==<version>`.
- A required build-info hook doesn't set `enable-by-default = false`, as hatchling then skips it in an ordinary build.

With `--exit-zero`, the command prints any problems that it finds and exits with `0`.
It still exits with `1` if it cannot read or parse `pyproject.toml`, or if `[tool.repoutils] features` is invalid.
