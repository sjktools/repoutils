# GitHub settings

`repoutils github-settings check` runs `check` for every GitHub settings command configured in `pyproject.toml`, following the order in the command table of the [README](../README.md#commands).
It prints the names of the unconfigured commands that it skips, and fails if `pyproject.toml` configures none of them.
It runs all configured commands and fails if any command fails.
It forwards `--repo` and `--exit-zero` to every command, and forwards `--fail-on-unexpected` to the commands that support that option.

`repoutils github-settings ensure` runs `ensure` for each configured command in the same order, excluding `secrets` and `variables` because those commands have no `ensure` subcommand.
It stops immediately at the first command that fails.
Stopping on failure prevents `deploy-keys ensure` from storing a secret in an environment before `environments ensure` applies the protection rules for that environment.

`repoutils github-settings dump` runs `dump` for every settings command regardless of `pyproject.toml`, with a blank line between the outputs.
You can paste the output directly into `pyproject.toml`.

## Labels

`repoutils labels ensure` creates every label defined in `pyproject.toml` that does not exist in the repository, using a grey color when `pyproject.toml` omits `color`.
When an existing label has an empty description on GitHub, `ensure` sets the description from `pyproject.toml`.

By default, `ensure` reports other differences without modifying them:

- label names that differ in letter case
- differences in color
- differences in non-empty descriptions

Pass `--strict` to update those existing labels to match `pyproject.toml`.
`ensure` never modifies or deletes a label that `pyproject.toml` does not define.
After its changes, `ensure` reads the labels back and fails if GitHub did not apply a change.
If a request fails mid-run, earlier label changes remain in place, and you can run `ensure` again to finish the rest.

`repoutils labels check` does not modify the repository.
It fails in the exact cases where `ensure` (with the same `--strict` option) would create or update a label.
It also prints the differences that `ensure` leaves unchanged, without failing on them.

When you pass `--fail-on-unexpected`, `check` also lists any labels in the repository that `pyproject.toml` does not define (matching names case-insensitively) and fails if any exist.
Use `--fail-on-unexpected` when `pyproject.toml` must define every label in the repository.
`ensure` still ignores unexpected labels, so you must delete them on GitHub or add them to `pyproject.toml`.

When you pass `--exit-zero`, `check` prints the same report and exits with code `0`, unless an error (such as a bad token) stops it from comparing.
Using `--exit-zero` is safer than `|| true` in a shell script because `|| true` also hides runtime and authentication errors.

In GitHub Actions, `ensure` requires the `issues: write` permission, and `check` requires `issues: read` on a private repository.

`repoutils labels dump` prints every label in the repository as `[[tool.repoutils.labels]]` entries, including the name, color, and non-empty description of each label.
You can paste the output into `pyproject.toml` and edit the entries as needed.
If you paste the output without changes, `repoutils labels check --strict` passes.
`dump` does not read or modify `pyproject.toml`.

### Checking the labels in pyproject.toml

`repoutils check-labels` reads only `pyproject.toml`, and fails unless `[[tool.repoutils.labels]]` defines the labels that a project that uses `repoutils` needs.
The standard `check-labels` justfile recipe runs it as part of `just check`.

Every project except `repoutils` itself must define the label `upgrade:repoutils`.
That label marks the issues that track what the next upgrade of `repoutils` needs (see [Upgrade issues](downstream.md#upgrade-issues)).
`check-labels` does not check the color or the description of the label, and matches label names case-insensitively.

When you pass `--exit-zero`, `check-labels` reports a missing label and exits with code `0`.
It still exits with code `1` if it cannot read `pyproject.toml`, or if `[[tool.repoutils.labels]]` is malformed.

## Checking the labels of issues

`repoutils issues check` reads the open issues of the repository and lists each issue that breaks a rule.
It does not read pull requests, and it does not change any issue.
It needs a token that can read issues.

Each `[[tool.repoutils.label-groups]]` entry in `pyproject.toml` gives the rules for a group of labels.
The labels of a group are the labels that `[[tool.repoutils.labels]]` defines whose names start with the `prefix` of the group and a colon.
For example, `type:bug` is a label of the group whose `prefix` is `type`.
Names match case-insensitively.
An entry has these settings:

- `prefix`: the start of the names of the labels in the group, without the colon.
- `required` (default `false`): each open issue must have a label of the group.
- `exclusive` (default `false`): an issue can have at most one label of the group.
  When `required` and `exclusive` are both `true`, each issue must have exactly one label of the group.
- `not-on` (default `[]`): the issues that the group does not apply to.
  These issues do not need a label of the group, and they must not have one.
  The entry `parent` means an issue that has sub-issues, and any other entry is the name of a label that `[[tool.repoutils.labels]]` defines.

An issue breaks a rule in each of these cases:

- It has no labels, and the command then does not also list each required group that the issue lacks.
- It has no label of a group whose `required` is `true`.
- It has more than one label of a group whose `exclusive` is `true`.
- It has a label that starts with the `prefix` of a group, which `[[tool.repoutils.labels]]` does not define, such as `priority:p4`.
- It has a label of a group whose `not-on` includes the issue.
- Its body is blank: empty, only whitespace, or only HTML comments, as an unchanged issue template leaves it.

With no `[[tool.repoutils.label-groups]]` entries, the command checks only for issues with no labels and issues with a blank body.

The report is Markdown by default: each issue with its number, title and link, followed by the rules that it breaks.
With `--format json`, the report is a list of objects, each with the `number`, `title` and `url` of an issue and its `violations`.
Each violation has a `kind` (`unlabelled`, `missing`, `multiple`, `undefined`, `not-on` or `blank-body`), the `group` prefix (`null` for `unlabelled` and `blank-body`), and the `labels` of the issue that the violation is about.
`--output` writes the report to a file instead of printing it.

The command exits with code `1` if an issue breaks a rule.
`--exit-zero` works in the same way as in `labels check`.
An issue that has nothing to do with a pull request must not fail that pull request, so run the command from a manual or scheduled workflow, or from a recipe that `just ci` does not run.

## Repository settings

`[tool.repoutils.repo-settings]` configures the settings on the General settings page of a repository, primarily in the Features and Pull Requests sections.
Every setting is optional, but `check` and `ensure` fail if the table contains no settings.
Any setting omitted from the table keeps its current value on GitHub.

| Setting | Values | On GitHub |
|---|---|---|
| `description`, `homepage` | string (`""` for empty) | Populates the repository About box. |
| `issues`, `projects`, `wiki`, `discussions`, `pull-requests` | `true` or `false` | Whether each repository feature is enabled. |
| `pull-request-creation` | `"all"` or `"collaborators"` | Who can create pull requests. |
| `merge-commit.allow`, `squash-merge.allow`, `rebase-merge.allow` | `true` or `false` | Which pull request merge methods are enabled. |
| `merge-commit.title` | `"merge-message"` or `"pr-title"` | Default title of a merge commit (`"merge-message"` produces `Merge pull request #123 from branch`). |
| `merge-commit.message` | `"pr-title"`, `"pr-body"` or `"blank"` | Default message body of a merge commit. |
| `squash-merge.title` | `"pr-title"` or `"commit-or-pr-title"` | Default title of a squash commit (`"commit-or-pr-title"` uses the commit title when the pull request has one commit). |
| `squash-merge.message` | `"pr-body"`, `"commit-messages"` or `"blank"` | Default message body of a squash commit. |
| `allow-auto-merge` | `true` or `false` | Allow auto-merge on pull requests. |
| `allow-update-branch` | `true` or `false` | Always suggest updating pull request branches. |
| `delete-branch-on-merge` | `true` or `false` | Automatically delete head branches after merge. |
| `require-web-commit-signoff` | `true` or `false` | Require contributors to sign off on web-based commits. |

The GitHub API accepts a commit message setting only when the request also includes the corresponding commit title setting.
When `pyproject.toml` sets only `squash-merge.message` (or `merge-commit.message`), `repoutils` sends that message together with the title currently set on GitHub.
GitHub rejects some combinations of title and message, and `ensure` reports that rejection as an HTTP 422 error.

`repo-settings` intentionally excludes destructive or structural settings.
It cannot rename, transfer or archive a repository, change its default branch or visibility, or make it a template.
It rejects any configuration table that contains those keys.

`repoutils repo-settings ensure` updates all differing settings in a single API request.
It then verifies the response and fails if GitHub did not apply every change.
GitHub silently ignores some requested changes instead of returning an error, such as when an organization policy forbids the change.

`repoutils repo-settings check` does not modify the repository, and fails in the exact cases where `ensure` would update a setting.
`--exit-zero` works in the same way as in `labels check`.

`ensure` requires a token with administration write access to the repository, such as a fine-grained personal access token with the Administration `write` permission.
The `GITHUB_TOKEN` provided by GitHub Actions cannot have the Administration permission.

`repoutils repo-settings dump` prints every setting from the table above with its current value in the repository.
The output is a `[tool.repoutils.repo-settings]` table with a sub-table for each merge method.
Paste the output into `pyproject.toml` and remove the settings that you do not want to manage.
If you paste the output without changes, `repoutils repo-settings check` passes.
`dump` does not read or modify `pyproject.toml`.
If GitHub omits a setting from its response or returns an unsupported value, `dump` omits that setting and prints a warning to standard error.

## Actions settings

`[tool.repoutils.actions-settings]` configures the GitHub Actions settings page of the repository (Settings > Actions > General).
It follows the same model as `[tool.repoutils.repo-settings]`.
Every setting is optional, but `check` and `ensure` fail if the table contains no settings.
Any setting omitted from the table keeps its current value on GitHub.

| Setting | Values | On GitHub |
|---|---|---|
| `allowed-actions` | `"all"`, `"owner"`, `"selected"` or `"disabled"` | Determines whether all actions and reusable workflows can run, only those belonging to the repository owner, only those in `selected-actions`, or none (Actions is disabled). |
| `require-sha-pinning` | `true` or `false` | Require actions to be pinned to a full-length commit SHA. |
| `selected-actions.github-owned` | `true` or `false` | Allow actions created by GitHub. |
| `selected-actions.verified-creators` | `true` or `false` | Allow actions created by Marketplace verified creators. |
| `selected-actions.patterns` | list of strings | Patterns for other allowed actions and reusable workflows (such as `"astral-sh/*"`), in any order. |
| `default-token-permissions` | `"read"` or `"write"` | Controls whether `GITHUB_TOKEN` gets read-only or read-write permissions by default. |
| `can-approve-pull-requests` | `true` or `false` | Allow GitHub Actions to create and approve pull requests. |
| `fork-pr-approval` | `"first-time-contributors-new-to-github"`, `"first-time-contributors"` or `"all-external-contributors"` | Which external contributors require approval before workflows run on their fork pull requests. |
| `retention-days` | positive integer | Number of days that GitHub retains checks, workflow runs, commit statuses, artifacts and logs. |
| `cache-retention-days` | positive integer | Number of days that GitHub retains an unused Actions cache. |
| `cache-size-gb` | positive integer | Maximum total cache storage in gigabytes before GitHub evicts the oldest caches. |
| `oidc.use-default-subject` | `true` or `false` | Use the default template for the OpenID Connect (OIDC) token subject claim. |
| `oidc.include-claim-keys` | list of strings | Ordered list of claim keys for a custom OIDC subject template (requires `oidc.use-default-subject = false`). |
| `oidc.immutable-subject` | `true` or `false` | Use the immutable OIDC subject claim based on the numeric repository ID instead of the repository name. |

The `selected-actions` settings require `allowed-actions = "selected"`, because GitHub stores them only in that mode.

`repoutils actions-settings ensure` updates all differing settings, sending one API request for each endpoint that requires a change.
It fails if GitHub does not apply every requested change.
An organization policy can lock some settings, such as write permissions for `GITHUB_TOKEN`.
GitHub rejects changes to a locked setting with an HTTP 409 error, and `ensure` reports that error.
Some settings do not exist on all repositories, such as `fork-pr-approval` on a private repository.
GitHub returns HTTP 404 for those endpoints, so `check` and `ensure` fail when `pyproject.toml` configures them, and `dump` omits them.

`repoutils actions-settings check` does not modify the repository, and fails in the exact cases where `ensure` would update a setting.
`--exit-zero` works in the same way as in `labels check`.

`check` and `dump` require a token with read access to repository administration settings, plus read access to Actions when reading `oidc` settings.
For a fine-grained personal access token, grant Administration and Actions `read` for `check` and `dump`, and `write` for `ensure`.
The `GITHUB_TOKEN` provided by GitHub Actions cannot have the Administration permission.

`repoutils actions-settings dump` prints every setting from the table above with its current value in the repository.
It omits `selected-actions` unless `allowed-actions` is `"selected"`, and omits `oidc.include-claim-keys` when the repository uses the default OIDC template.
Paste the output into `pyproject.toml` and remove the settings that you do not want to manage.
If you paste the output without changes, `repoutils actions-settings check` passes.
`dump` does not read or modify `pyproject.toml`.
If GitHub omits a setting from its response or returns an unsupported value, `dump` omits that setting and prints a warning to standard error.

## Rulesets

Each `[tool.repoutils.rulesets.<name>]` table defines one branch ruleset or tag ruleset in the repository (Settings > Rules > Rulesets).
The table specifies only the settings that differ from the defaults of a new ruleset.
Omitted rules are disabled, omitted `exclude` and `bypass` lists are empty, and other omitted settings use their defaults.
The table defines the complete ruleset, and `ensure` disables any rule that the table omits.

`repoutils rulesets` ignores push rulesets.
It also ignores rulesets inherited from an organization and legacy branch protection rules.

| Setting | Values | On GitHub |
|---|---|---|
| `target` | `"branch"` (default) or `"tag"` | Whether the ruleset applies to branches or tags. |
| `enforcement` | `"active"` (default), `"evaluate"` or `"disabled"` | Enforcement state of the ruleset. |
| `include`, `exclude` | branch or tag name patterns (such as `["main", "release/*"]` or `["v*"]`), `"~ALL"`, or `"~DEFAULT_BRANCH"` (for branch rulesets only) | Which branches or tags the ruleset targets. The `refs/heads/` or `refs/tags/` prefix is optional, and `include` is required. |
| `bypass` | list of actor tables (see below) | Which actors can bypass the ruleset. |
| `rules.<rule>` | `true`, or a table of rule parameters | Each rule enabled in the ruleset. |

Each table in `bypass` identifies one actor.
Specify the actor with `role` (`"admin"`, `"maintain"`, `"write"` or a custom role ID), `app` (a GitHub App slug), `team` (a team slug), `org-admin = true` or `deploy-keys = true`.
Each entry can also specify `mode` as `"always"` (default), `"pull-request"` or `"exempt"`.

For example, these two tag rulesets prevent anyone from updating or deleting a `v*` tag, and let only deploy keys create one.
They must be separate rulesets because a `bypass` list applies to all rules in its ruleset.

```toml
[tool.repoutils.rulesets.release-tags-immutable]
target = "tag"
include = ["v*"]

[tool.repoutils.rulesets.release-tags-immutable.rules]
update = true
deletion = true

[tool.repoutils.rulesets.release-tags-create]
target = "tag"
include = ["v*"]
bypass = [{ deploy-keys = true }]

[tool.repoutils.rulesets.release-tags-create.rules]
creation = true
```

Rule names and parameter names use the kebab-case forms of the names in the GitHub REST API and ruleset JSON exports.
For example, the API rule `non_fast_forward` is written as `rules.non-fast-forward`.
A tag ruleset can contain only the rules that GitHub supports for tags.
Those tag rules are `creation`, `update`, `deletion`, `required-linear-history`, `required-deployments`, `required-signatures`, `required-status-checks`, `non-fast-forward`, `tag-name-pattern` and the three commit metadata pattern rules.
The `tag-name-pattern` rule applies only to tag rulesets, and `check` rejects any rule placed in the wrong ruleset target.
Any omitted rule parameter uses the default value from the GitHub ruleset creation page, which is `false`, `0` or empty.
Two parameters have non-empty defaults: `pull-request.allowed-merge-methods` defaults to all three merge methods, and `merge-queue` defaults to the standard values on the GitHub page.

Above each rule or parameter whose GitHub UI label is known to `repoutils`, `dump` writes that label as a comment.
The following table lists the setting names that differ most from their labels in the GitHub UI:

| In `pyproject.toml` | On GitHub's ruleset page |
|---|---|
| `rules.deletion` | Restrict deletions |
| `rules.non-fast-forward` | Block force pushes |
| `required-status-checks.strict-required-status-checks-policy` | Require branches to be up to date before merging |
| `required-status-checks.do-not-enforce-on-create` | Do not require status checks on creation |
| `pull-request.dismiss-stale-reviews-on-push` | Dismiss stale pull request approvals when new commits are pushed |
| `pull-request.require-last-push-approval` | Require approval of the most recent reviewable push |
| `pull-request.required-review-thread-resolution` | Require conversation resolution before merging |
| `merge-queue.max-entries-to-build` | Build concurrency |
| `merge-queue.grouping-strategy` | Require all queue entries to pass required checks (`"ALLGREEN"`) or not (`"HEADGREEN"`) |

Configure each required status check as `{ context = "test", app = "github-actions" }`.
The `app` key is the slug of the GitHub App that must report the check status.
Omit `app` to accept the status check from any source.
`check` and `ensure` resolve the numeric app ID from the slug automatically, and reject a numeric app ID in `pyproject.toml`.

`repoutils rulesets ensure` creates every missing ruleset.
It replaces every ruleset that differs from `pyproject.toml`, sending all parameters for every configured rule.
It then reads the updated ruleset back and fails if GitHub did not apply a change.
It ignores rule parameters that `repoutils` does not recognize, so `ensure` can reset unknown parameters to their defaults.
It never deletes an existing ruleset.

`repoutils rulesets check` does not modify the repository, and fails in the exact cases where `ensure` would create or update a ruleset.
`--exit-zero` and `--fail-on-unexpected` work in the same way as in `labels check`.
For `rulesets check`, `--fail-on-unexpected` fails when the repository has branch or tag rulesets that `pyproject.toml` does not define.

The `check`, `ensure` and `dump` subcommands require a token with repository administration access, because GitHub shows the `bypass` list only to administrators.
For a fine-grained personal access token, grant Administration `write` for `ensure`, and grant Administration `read` for `check` and `dump`.
The `GITHUB_TOKEN` provided by GitHub Actions cannot have the Administration permission.
When a `bypass` entry references a team, the token also requires the organization Members `read` permission to resolve the team slug.

`repoutils rulesets dump` prints every branch and tag ruleset in the repository as `[tool.repoutils.rulesets.<name>]` tables.
You can paste the output into `pyproject.toml`.
If you paste the output without changes, `repoutils rulesets check --fail-on-unexpected` passes, unless `dump` printed a warning about an unsupported value.
Pass `--from-file` to convert JSON ruleset files exported from the GitHub ruleset UI instead of querying the repository API.
Using `--from-file` lets you design a ruleset in the GitHub UI on any repository and convert the exported JSON into `pyproject.toml` format.
`dump` does not read or modify `pyproject.toml`.

The GitHub REST API provides no endpoint to look up a GitHub App slug from its numeric app ID.
Instead, `dump` collects app slugs from the check runs on the latest commit of the default branch and of each branch named in the rulesets.
When `dump` cannot find the slug for an app or team ID, it prints the numeric ID and writes a warning to standard error.
Replace that numeric ID with the corresponding slug before you run `check`.

## Environments

Each `[tool.repoutils.environments.<name>]` table defines one deployment environment in the repository, which a GitHub Actions job references with `environment:`.
An empty table verifies or creates the environment without checking or changing its settings.
Any setting omitted from the table keeps its current value on GitHub.
Environment names match case-insensitively, as on GitHub, and GitHub cannot rename an existing environment.

| Setting | Values | On GitHub |
|---|---|---|
| `deployment-branches` | `"all"`, `"protected"` or `"selected"` | Controls which branches and tags can deploy to this environment (all, protected only, or a custom selection). |
| `allowed-branches`, `allowed-tags` | lists of name patterns, such as `["v*"]` | Selected branch and tag patterns allowed to deploy. Each list defines the complete set of patterns, and setting either list implies `deployment-branches = "selected"`. |
| `wait-timer` | integer from 0 to 43200 (minutes) | Number of minutes that a job waits before deploying to the environment. |
| `reviewers` | list of up to six user logins (`"login"`) or organization teams (`"owner/team-slug"`) | Required reviewers, where one reviewer must approve each deployment. |
| `prevent-self-review` | `true` or `false` | Prevent the user who triggered the workflow run from approving the deployment. |
| `can-admins-bypass` | `true` or `false` | Allow repository administrators to bypass the environment protection rules. |

Wait timers and required reviewers require a public repository or a paid GitHub plan.
On an unsupported plan, GitHub rejects those settings and `ensure` reports the HTTP error.

`repoutils environments ensure` creates every missing environment and updates every setting that differs from `pyproject.toml`.
It adds and removes branch and tag patterns so that the environment matches `allowed-branches` and `allowed-tags`.
It then verifies the environment and fails if GitHub did not apply a change.
It never deletes an environment, and never modifies environment secrets, environment variables or custom deployment protection rules.

`repoutils environments check` does not modify the repository, and fails in the exact cases where `ensure` would create or update an environment.
`--exit-zero` and `--fail-on-unexpected` work in the same way as in `labels check`.

`ensure` requires a token with administration write access to the repository, such as a fine-grained personal access token with the Administration `write` permission.
The `GITHUB_TOKEN` provided by GitHub Actions cannot have the Administration permission.

`repoutils environments dump` prints every environment in the repository along with all of its settings.
It includes `allowed-branches` and `allowed-tags` only when `deployment-branches` is `"selected"`.
Paste the output into `pyproject.toml` and remove the settings that you do not want to manage.
If you paste the output without changes, `repoutils environments check --fail-on-unexpected` passes.
`dump` does not read or modify `pyproject.toml`.

## Deploy keys

Each `[tool.repoutils.deploy-keys.<title>]` table declares one repository deploy key whose GitHub title is `<title>`.
Set `write = true` to grant write access to the key, or omit `write` to make the key read-only.
The `secret` key specifies the Actions secret that stores the private half of the deploy key, written as `{ name = "NAME" }` for a repository secret.
Add `environment = "ENVIRONMENT"` inside `secret` to store the private key in a deployment environment secret.
`pyproject.toml` does not store the public key material, so rotating a key requires no commit to the repository.
An empty `[tool.repoutils.deploy-keys]` table declares that the repository has no write-capable deploy keys.

`repoutils deploy-keys ensure` creates every missing deploy key that specifies `secret`.
It runs `ssh-keygen` to generate an Ed25519 key pair in a private temporary directory, and deletes that directory before exiting.
It uploads the public key to the repository and pipes the private key on standard input to `gh secret set`.
It passes its GitHub token to `gh` in the `GH_TOKEN` environment variable.
If `gh secret set` fails, `ensure` deletes the newly created deploy key from the repository.
Creating or rotating a key requires `ssh-keygen` and `gh`, whereas `check` and `dump` do not run either tool.

GitHub cannot change the read/write access of an existing deploy key.
If a key has the wrong access, the behavior of `ensure` depends on whether the key has a `secret`.
If it has a `secret`, `ensure` generates a new key pair, replaces the deploy key, and updates that `secret`.
If it lacks a `secret`, `ensure` re-adds the existing public key with the configured access.
Run `ensure --rotate <title>` to replace a deploy key and its secret, adding the new key before deleting the old key.
`ensure` refuses to create a missing key that omits `secret`, because the generated private key would not be saved anywhere.
It also fails when the target environment for `secret` does not exist, which `repoutils environments ensure` can create.
It never deletes a deploy key that `pyproject.toml` does not declare.

`repoutils deploy-keys check` does not modify the repository.
It fails in the following cases:

- a declared key is missing, has the wrong read/write access, or shares its title with another key in the repository
- the configured secret is missing
- the secret was updated before the deploy key was created – such a secret may not hold the private key of that deploy key

Because `ensure` cannot recover a lost private key to fix a missing or outdated secret, it instructs you to run `ensure --rotate <title>`.
`check` always fails on any undeclared write-capable deploy key, because a ruleset deploy-key bypass covers all write-capable deploy keys in the repository.
Pass `--fail-on-unexpected` to fail on undeclared read-only deploy keys as well.
`--exit-zero` works in the same way as in `labels check`.

`ensure` requires a token that can administer the repository, such as a fine-grained token with the Administration `write` and Secrets `write` permissions.
Storing a private key in an environment secret requires the Environments `write` and Actions `read` permissions instead of Secrets `write`.
`check` requires `read` access for the same permissions.

`repoutils deploy-keys dump` prints every deploy key in the repository as `[tool.repoutils.deploy-keys.<title>]` tables with their access settings.
The GitHub API does not link a deploy key to a secret, so add the `secret` setting to each dumped table manually.
If multiple deploy keys share the same title, `dump` prints that title once and writes a warning to standard error.
`dump` does not read or modify `pyproject.toml`.

## Security settings

`[tool.repoutils.security-settings]` configures the repository security settings on the Advanced Security settings page that the GitHub REST API supports, plus release immutability.
Every setting takes `true` or `false`.
Every setting is optional, but `check` and `ensure` fail if the table contains no settings.
Any setting omitted from the table keeps its current value on GitHub.

| Setting | On GitHub's settings pages |
|---|---|
| `private-vulnerability-reporting` | Private vulnerability reporting |
| `dependabot-alerts` | Dependabot alerts |
| `dependabot-security-updates` | Dependabot security updates |
| `codeql-default-setup` | CodeQL analysis, with the default setup (`true`) or not set up (`false`) |
| `secret-protection` | Secret Protection |
| `push-protection` | Push protection, under Secret Protection |
| `immutable-releases` | Enable release immutability, under Releases on the General page |

The Advanced Security page includes additional settings that the GitHub REST API cannot read or update independently, so `[tool.repoutils.security-settings]` rejects them.
Those unsupported settings are the dependency graph, automatic dependency submission, Dependabot malware alerts, grouped security updates, and Copilot Autofix.
Enabling `dependabot-alerts` automatically enables the dependency graph.
The `codeql-default-setup` setting only enables or disables CodeQL default setup, and leaves the analyzed languages and query suite to GitHub.
Enabling `immutable-releases` prevents anyone from modifying the assets of a published release or moving or deleting its Git tag.
Release immutability protects a tag only after release publication, so it does not replace a tag ruleset that restricts who can push release tags.

Some security settings depend on another setting.
`dependabot-security-updates` requires `dependabot-alerts`, and `push-protection` requires `secret-protection`.
The configuration table cannot enable a dependent setting while disabling the setting that it requires.
If the table enables a dependent setting and omits the required setting while that required setting is disabled on GitHub, `ensure` fails.
`ensure` disables settings before enabling settings, and applies changes in dependency order.

`repoutils security-settings ensure` updates every differing setting and then reads all settings back from GitHub.
It fails if GitHub did not apply every requested change.
GitHub can ignore or reject a change when the repository plan lacks the feature, such as CodeQL on a private repository without Code Security.
GitHub can also ignore a change when an organization policy or security configuration controls the setting, such as organization-wide immutable releases.
When enabling `codeql-default-setup`, GitHub configures CodeQL asynchronously, so `ensure` polls for up to two minutes until the setup completes.

`repoutils security-settings check` does not modify the repository, and fails in the exact cases where `ensure` would update a setting.
`--exit-zero` works in the same way as in `labels check`.

The `check`, `ensure` and `dump` subcommands require a token with repository administration access, because GitHub hides these settings from other tokens.
For a fine-grained personal access token, grant Administration `write` for `ensure`, and grant Administration `read` for `check` and `dump`.
The `GITHUB_TOKEN` provided by GitHub Actions cannot have the Administration permission.
When a token lacks permission to view a security setting, `check` fails instead of treating the setting as disabled.

`repoutils security-settings dump` prints every setting from the table above with its current repository value, under a comment with its GitHub UI label.
Paste the output into `pyproject.toml` and remove the settings that you do not want to manage.
If you paste the output without changes, `repoutils security-settings check` passes.
`dump` does not read or modify `pyproject.toml`.
If GitHub refuses to return a setting, `dump` omits that setting and prints a warning to standard error.
