# Configuration

Put all configuration settings in `pyproject.toml`.
Every setting is optional:

```toml
[tool.repoutils]
# Prefix of the hidden markers used to find this project's PR comments,
# e.g. <!-- repoutils-patch-coverage -->.
comment-prefix = "repoutils"
# The branch to compare with when there's no PR base.
default-branch = "main"
# The optional repoutils features this project uses: "pypi-publication" for a
# package published to PyPI, "screenshots" for a project whose CI posts
# screenshots to pull requests, "downstreams" for a package published to
# PyPI that opens bump pull requests in the projects that depend on it (it
# needs "pypi-publication" too), and "djlint" for a project that lints and
# formats its templates with djlint. `repoutils check-justfile`,
# `repoutils check-workflows`, `repoutils check-build-hooks` and
# `repoutils variables` use them; see docs/checks.md, docs/builds.md and
# docs/downstream.md.
features = []

# The names of the commit statuses `repoutils post-coverage-status` posts, and
# when `repoutils post-patch-coverage` warns (false for never); see docs/pr-comments.md.
[tool.repoutils.coverage]
project-status = "coverage/project"
patch-status = "coverage/patch"
warn-project-drop = 2
warn-patch-below = 1

[tool.repoutils.sentence-per-line]
files = ["AGENTS.md", "README.md", "docs/**/*.md"]

# The files `repoutils check-links` checks; see docs/checks.md.
[tool.repoutils.links]
files = ["AGENTS.md", "README.md", "docs/**/*.md"]

# The files `repoutils check-doubled-spaces` checks; see docs/checks.md.
[tool.repoutils.doubled-spaces]
files = ["AGENTS.md", "README.md", "docs/**/*.md"]
allow-after-sentence = false

# The limits `repoutils check-prose` holds these files to; see docs/checks.md.
[tool.repoutils.prose]
files = ["AGENTS.md", "README.md", "docs/**/*.md"]
max-words-per-sentence = 18

# The most bytes `repoutils check-agents-md` allows the root AGENTS.md
# (default 32768, Codex's default project_doc_max_bytes), for a project that
# raises Codex's limit; see docs/checks.md.
[tool.repoutils.agents-md]
max-bytes = 32768

# `repoutils check-duplicate-code` reports a block of more than
# `min-similarity-lines` lines that's in two places under `paths`; see docs/checks.md.
[tool.repoutils.duplicate-code]
min-similarity-lines = 20
paths = ["src"]

[tool.repoutils.screenshots]
dir = "screenshots"

# The shell commands `plan-issue`, `implement-issue` and `review-pr` run in the
# microVM before agy, with --isolate; they replace the default setup (pinned
# rust-just and uv, and `uv sync --locked`), and --setup and --no-setup override them.
# memory is the microVM's memory (default "4G"), which --memory overrides.
# `review-pr --include-untrusted` ignores both in the pull request, and needs
# --setup or --no-setup.
# trusted-bots are the bots whose comments go into agy's prompt (default
# ["github-actions[bot]"], plus "coderabbitai[bot]",
# "github-advanced-security[bot]" and "cubic-dev-ai[bot]" for `review-pr`);
# setting it replaces both defaults.
# These commands read it from the default branch of the issue's or pull
# request's repository, not from the current directory.
[tool.repoutils.agy]
setup = ["uv tool install rust-just"]
memory = "8G"
trusted-bots = ["github-actions[bot]", "coderabbitai[bot]"]

# The model that `--harness claude` asks for unless given --model (default
# "opus", Claude Code's alias for its latest Opus model), read like
# [tool.repoutils.agy] from the issue's or pull request's repository.
[tool.repoutils.claude]
model = "opus"

# The standard recipes and dependencies the justfile leaves out on purpose; see docs/checks.md.
[tool.repoutils.justfile]
omit = ["prose-check"]
omit-dependencies = { check = ["pyright"] }

# The standard workflows, actions and jobs the project leaves out on purpose, and the
# checks it turns off for a workflow; see docs/checks.md.
[tool.repoutils.workflows]
omit = ["claude-code-review.yml"]
omit-actions = { "ci.yml" = ["export-secrets-test"] }
omit-jobs = { "ci.yml" = ["secrets-export"] }
omit-checks = { "fix.yml" = ["concurrency"] }

# The labels that `repoutils check-dependabot` requires every Dependabot update
# to apply, each of which [[tool.repoutils.labels]] must define; see docs/dependabot.md.
[tool.repoutils.dependabot]
labels = ["dependencies", "type:maintenance"]

[tool.repoutils.lock-platforms]
# "os" allows any arch, and "os:arch" allows one arch ("*" for any).
# "linux" matches manylinux and musllinux.
supported = ["any", "linux:x86_64", "linux:aarch64", "macosx"]
tolerated = ["ios", "pyemscripten"]

[tool.repoutils.long-files]
include = ["*.py"]
exclude = ["*/migrations/*"]
limit = 500
limits = { "tests/*" = 700 }
policy = "Split a long file only where that makes the code better."

# The strings `repoutils added-strings` points out in the lines a PR adds; see docs/pr-comments.md.
[tool.repoutils.added-strings]
exclude = ["pyproject.toml", "*.md"]

[[tool.repoutils.added-strings.strings]]
string = "TODO"

[[tool.repoutils.added-strings.strings]]
regex = '^\s*if TYPE_CHECKING\b'
name = "if TYPE_CHECKING:"

[[tool.repoutils.added-strings.strings]]
regex = "# type: ?ignore"
message = "please fix the type error instead, if you can"
include = ["*.py"]

# The rules that `repoutils issues check` applies to the labels of open issues
# (see docs/github-settings.md). Each group is the labels below named "<prefix>:<value>".
[[tool.repoutils.label-groups]]
prefix = "type"
required = true
exclusive = true

[[tool.repoutils.label-groups]]
prefix = "size"
required = true
exclusive = true
# Not on an issue with sub-issues, or on one labelled "question".
not-on = ["parent", "question"]

# The labels that `repoutils labels` checks or creates; color and description are optional.
[[tool.repoutils.labels]]
name = "bug"
color = "d73a4a"
description = "Something isn't working"

[[tool.repoutils.labels]]
name = "dependencies"

[[tool.repoutils.labels]]
name = "type:maintenance"

[[tool.repoutils.labels]]
name = "size:s"

[[tool.repoutils.labels]]
name = "size:l"

[[tool.repoutils.labels]]
name = "question"

# The repository settings that `repoutils repo-settings` checks or changes (see docs/github-settings.md).
[tool.repoutils.repo-settings]
description = "Repository tooling for Python projects"
homepage = "https://pypi.org/project/repoutils/"
issues = true
wiki = false
pull-request-creation = "collaborators"
squash-merge = { allow = true, title = "pr-title", message = "pr-body" }
merge-commit.allow = false
rebase-merge.allow = false
delete-branch-on-merge = true

# The Actions settings that `repoutils actions-settings` checks or changes (see docs/github-settings.md).
[tool.repoutils.actions-settings]
allowed-actions = "all"
require-sha-pinning = true
default-token-permissions = "read"
oidc.immutable-subject = true

# A ruleset `repoutils rulesets` checks or creates, giving only what isn't a default; see docs/github-settings.md.
[tool.repoutils.rulesets.main]
include = ["~DEFAULT_BRANCH"]
bypass = [{ role = "admin", mode = "pull-request" }]

[tool.repoutils.rulesets.main.rules]
deletion = true
non-fast-forward = true
pull-request = { allowed-merge-methods = ["squash"] }
required-status-checks = { required-status-checks = [{ context = "test", app = "github-actions" }] }

# The names of the secrets `repoutils secrets` checks the repository has; see docs/secrets.md.
[tool.repoutils.secrets]
actions = []
dependabot = ["DEPENDABOT_FIX_TOKEN"]
environments.release = ["RELEASE_TOKEN"]
other = ["ORG_DEPLOY_KEY"]

# The names (never the values) of the variables `repoutils variables` checks the repository has; see docs/secrets.md.
[tool.repoutils.variables]
actions = ["DEPLOY_URL", "NEXT_RELEASE_URL"]
unused = ["NEXT_RELEASE_URL"]

# The security settings that `repoutils security-settings` checks or changes; see docs/github-settings.md.
[tool.repoutils.security-settings]
dependabot-alerts = true
secret-protection = true
push-protection = true
immutable-releases = true

# The deployment environments `repoutils environments` checks or creates; see docs/github-settings.md.
[tool.repoutils.environments.pypi]
allowed-tags = ["v*"]

[tool.repoutils.environments.testpypi]

# A deploy key `repoutils deploy-keys` checks or creates, and the secret that holds its private half; see docs/github-settings.md.
[tool.repoutils.deploy-keys.release]
write = true
secret = { environment = "release", name = "RELEASE_DEPLOY_KEY" }

# A project whose release assets `repoutils github-releases` pins; see docs/github-releases.md.
# With a table here, `repoutils check-workflows` requires bump-github-releases.yml.
[tool.repoutils.github-releases.sonarlint]
repo = "SonarSource/sonarlint-vscode"
file = "sonarlint-pins.toml"
assets = ["sonarlint-vscode-*.vsix"]
# Other files that hold the pinned assets' download URLs and digests, which `bump` rewrites (default: none).
rewrite = []
```
