# Secrets and variables

## Secrets

`[tool.repoutils.secrets]` lists the names of the secrets that the workflows in the repository use.
The `actions` key lists repository Actions secrets.
The `dependabot` key lists Dependabot secrets, which are available to workflows triggered by Dependabot.
Each `environments.<name>` key lists the secrets stored in the deployment environment `<name>`.
The command ignores any list that the table omits.
Secret names match case-insensitively, as on GitHub.
The `other` key lists secrets used by workflows that are not stored in the repository itself, such as organization secrets.
The `check` and `dump` subcommands ignore `other`, and only `check-workflows` reads `other`.

`repoutils secrets` reads only secret names from the GitHub API.
The GitHub API never returns secret values, so `repoutils secrets` has no `ensure` subcommand.
Set a missing secret with `gh secret set NAME` or on the repository settings page.
Pass `--app dependabot` for a Dependabot secret, or pass `--env ENVIRONMENT` for an environment secret.

`repoutils secrets check` fails if the repository lacks any secret or environment listed in the table.
It does not create missing environments, whereas `repoutils environments ensure` can create them.
`--exit-zero` and `--fail-on-unexpected` work in the same way as in `labels check`.
For `secrets check`, `--fail-on-unexpected` fails when a configured secret store contains a secret that its list does not name.
For example, `dependabot = []` requires the repository to have no Dependabot secrets.
When the table includes any `environments` key, `--fail-on-unexpected` covers the secrets of every environment in the repository, including environments not listed in the table.
Setting `environments = {}` requires every environment to have no secrets.

`check` and `dump` require a token that can list the secrets in the repository.
For a fine-grained personal access token, grant the Secrets `read` and Dependabot secrets `read` permissions.
Checking or dumping environment secrets also requires the Actions `read` and Environments `read` permissions.
The `GITHUB_TOKEN` provided by GitHub Actions cannot have those permissions.

`repoutils secrets dump` prints the name of every secret in the repository as a `[tool.repoutils.secrets]` table.
The output includes `actions`, `dependabot`, and an `environments.<name>` list for each environment that holds at least one secret.
You can paste the output into `pyproject.toml`.
If you paste the output without changes, `repoutils secrets check --fail-on-unexpected` passes.
`dump` does not read or modify `pyproject.toml`.

`repoutils secrets check-workflows` requires no GitHub token, so you can run it alongside local lint checks.
It scans every workflow file in `.github/workflows` for secret references written as `secrets.NAME` or `secrets['NAME']`.
It fails if a workflow references a secret not listed in `[tool.repoutils.secrets]`.
It also fails if `[tool.repoutils.secrets]` lists a secret which no workflow references.
This check keeps `[tool.repoutils.secrets]` synchronized with `.github/workflows`.
A workflow job can access an environment secret only when the job specifies that environment in `environment:`.
Therefore, `check-workflows` also fails when a job references an environment-only secret without specifying one of the environments that hold that secret.
When a job sets `environment:` to an expression, `check-workflows` cannot determine the environment name statically and skips environment secret checks for that job.
The command ignores `GITHUB_TOKEN` (which GitHub provides automatically) and ignores text inside YAML comments.

`repoutils secrets environments` also requires no GitHub token.
It prints the environments in `[tool.repoutils.secrets]` as a JSON array, such as `["release", "autofix"]`, for a workflow matrix that runs `inspect` once for each environment.
With `--with-repository`, the array starts with `""`, which stands for a job that deploys to no environment and inspects the repository secrets.
The `inspect-secrets.yml` and `export-secrets.yml` workflows of this repository pass that array to their matrices with `fromJSON`, so the jobs always match `pyproject.toml`.

`repoutils secrets inspect` runs inside a GitHub Actions workflow and reports metadata about each secret without printing secret values.
Use `inspect` to identify which token or key a secret contains and to detect tokens that will expire soon.
Pass the job secrets to the command in the environment variable `SECRETS_JSON: ${{ toJSON(secrets) }}`.
By default, `inspect` reports on the secrets in `actions` and `other`, or on the secrets for one environment when you pass `--environment NAME`.
`inspect` also reports on every other secret in `SECRETS_JSON` that `pyproject.toml` does not list for the job, except the built-in `GITHUB_TOKEN`, and warns that each one is unexpected.
An unexpected secret does not make `inspect` fail, even when GitHub rejects it or `inspect` cannot inspect it.
A job that deploys to an environment also receives the repository and organization secrets, so `inspect --environment NAME` expects the secrets in `actions` and `other` as well, but does not report on them.
A workflow job receives the secrets of an environment only when the job deploys to that environment, so inspect each environment in a separate job.
Nothing in a run tells which level each secret comes from, and the `GITHUB_TOKEN` of a run cannot list secret names.
So `inspect-remote` lists the secret names that the repository and each environment have, and passes them to the workflow as JSON in its `secret-names` input.
The workflow gives that input to `inspect` in the environment variable `SECRET_NAMES: ${{ inputs.secret-names }}`.
When `SECRET_NAMES` is set, `inspect --environment NAME` does these things:

- It reports a listed secret that the environment does not have as missing, and names the repository or the organization as the source of the secret that the job gets instead.
- It does not report a secret that the environment does not list and does not have, because the repository job reports that secret.
- It warns that a secret which the environment has but does not list is unexpected, even when `actions` or `other` lists it.

An environment secret replaces a repository secret of the same name in the job, so `inspect` reports a secret that both levels have as the secret of the environment.
When `SECRET_NAMES` is empty or not set, as in a run that you start from the Actions page, `inspect --environment NAME` reports each listed secret that the job has as a secret of the environment, and its report says that it cannot tell inherited secrets apart.
`inspect` without `--environment` ignores `SECRET_NAMES`.
Workflows not triggered by Dependabot cannot read Dependabot secrets, so `inspect` skips `dependabot`.

When a secret value has the format of a GitHub token, `inspect` sends a read-only API request with that token.
It reports the token type (from the token prefix), the token owner, and the expiration date.
It also reports the scopes of a classic personal access token, or the number of repositories of a GitHub App installation token.
The GitHub API does not report which repositories a fine-grained token can access, so `inspect` does not report them.
`inspect` also reports the first 12 hexadecimal digits of the SHA-256 hash of each GitHub token, so you can see whether two secrets hold the same token.
A GitHub token is too random for anyone to recover it from its hash, but other secret values can be less random, so `inspect` does not hash them.
For the same reason, `inspect` does not hash a value shorter than 40 characters, even when it has a token prefix, as every GitHub token is at least that long.
An installation token expires after one hour, so `inspect` always reports an installation token stored in a secret as expiring.
When a secret value is an OpenSSH private key, `inspect` reports the public key fingerprint, which also appears on the GitHub deploy keys page.
For any other secret value, `inspect` reports only the secret name.
The command writes a Markdown summary table to `$GITHUB_STEP_SUMMARY` (or to `--summary FILE`), which has the same visibility as the workflow logs.

`inspect` fails in these cases, for a secret that `pyproject.toml` lists for the job:

- GitHub rejects a token.
- A token expires within 14 days (`--expires-within DAYS`).
- A token has surrounding whitespace.

Passing `--exit-zero` ignores those three findings, but the command still exits non-zero on a failed network request or an unparseable expiration date.

The `inspect-secrets` composite action of this repository runs `inspect` as the only step of a job.
It checks out `pyproject.toml`, runs `inspect`, and uploads the step summary as the artifact `step-summaries-<job>` (`step-summaries-<job>-<environment>` with an environment), so the job needs the Contents `read` permission.
In the name of the artifact, the action percent-encodes each `%`, and each character that an artifact name cannot hold, such as `/`.
Pass it the secrets as `secrets-json: ${{ toJSON(secrets) }}`, as a composite action cannot read them, and pass `environment` and `secret-names` where the job has them.

`repoutils secrets inspect-remote` runs `inspect` from your own machine.
It starts the workflow that runs `inspect` (`--workflow FILE`, default `inspect-secrets.yml`) on the default branch of the repository (`--ref BRANCH` to change it), and waits for the run to finish.
Then it prints the step summaries that the jobs of the run upload as `step-summaries-*` artifacts.
GitHub can hold a run for approval, and a job can wait for approval to deploy to an environment.
In both cases, `inspect-remote` prints the address of the run, where you can approve it, and continues to wait.
GitHub can answer that a run it has just started does not exist, so for 30 seconds after it starts the workflow, `inspect-remote` treats that answer as a delay and asks again.
Pass `--run-id ID` to print the summaries of an existing run instead of starting one.
`inspect-remote` fails in these cases:

- The run does not succeed.
- The run keeps no step summaries, for example because it ran on a branch other than `main`, where the jobs of `inspect-secrets.yml` do not run.
- The run does not finish within 30 minutes (`--timeout MINUTES`).

It uses `$GITHUB_TOKEN`, or `gh auth token` when that variable is not set, and the token needs the Actions write permission to start the workflow, or only the Actions read permission with `--run-id`.
When it starts the workflow, it lists the secret names for the `secret-names` input, so the token also needs the Secrets `read`, Actions `read` and Environments `read` permissions, which `--run-id` does not need.
Pass `--no-secret-names` to start the workflow without that input, for example when the workflow does not declare it, as GitHub rejects an input that a workflow does not declare.

`repoutils secrets export` also runs inside a GitHub Actions workflow and writes an encrypted backup of the secret values using [age](https://age-encryption.org).
Pass the job secrets in `SECRETS_JSON` in the same way as for `inspect`.
The command exports the `actions` list, or exports `environments.NAME` when you pass `--environment NAME`.
It exports each listed secret that `SECRETS_JSON` has, and skips each listed secret that `SECRETS_JSON` lacks, with a warning in its output and its summary.
`export-remote` passes the secret names to the workflow in the same way as `inspect-remote`, and the workflow gives them to `export` in `SECRET_NAMES`.
When `SECRET_NAMES` is set, `export --environment NAME` also skips, with the same warning, a listed secret that the environment does not have, rather than export the repository or organization secret that the job gets instead.
When `SECRET_NAMES` is empty or not set, its summary says that it cannot tell inherited secrets apart.
It does not export `other` because those secrets belong to the organization rather than the repository.
It formats the secrets as a TOML table (`[actions]` or `[environments.NAME]`) and pipes the TOML text to the standard input of `age`.
The command never writes plaintext secrets to disk, and writes only the encrypted output file (`--output FILE`).

Each `--recipient` argument takes an `age` recipient string (`age1...`) or an SSH public key and passes it directly to `age`.
Pass `--github-key USER/SHA256:...` to encrypt to the SSH public key of the GitHub user `USER` that matches that `ssh-keygen -l` fingerprint.
The command downloads the user's public keys from `https://github.com/USER.keys` and fails if none of the keys matches the fingerprint.
`age` supports only `ssh-ed25519` and `ssh-rsa` SSH keys, and requires a plaintext private key file for decryption.
A key stored on a hardware security key or in a password manager agent cannot decrypt the backup.
Use a dedicated `age-keygen` key in that case.
Pass `--armor` to write ASCII-armored output instead of binary output (`age --decrypt` accepts both formats).
Pass `--age PATH` to specify the path to the `age` executable when `age` is not on `PATH`.
The command writes the exported secret names and the decryption command to `$GITHUB_STEP_SUMMARY` (or to `--summary FILE`).

Pass `--self-test` instead of `--output FILE` to check that the export works, for example in a CI job on every pull request.
It exports a made-up value for each listed secret, never a real one, so it needs no `SECRETS_JSON`.
It encrypts them to a throwaway key from `age-keygen` (`--age-keygen PATH`), to each `--recipient` and to each `--github-key`, with `--armor`.
Then it decrypts the output with the throwaway key, and fails in these cases:

- The output is not ASCII-armored.
- The `age` header does not name each SSH key given, by the tag that `age` derives from the key.
- The decrypted TOML does not give back exactly the made-up values.

As in a real export, the plaintext reaches `age` only on its standard input.

The command writes the encrypted file only to the runner, so add a workflow step after `export` to upload that file as a workflow artifact.
Any signed-in GitHub user can download artifacts from a public repository, so set a short `retention-days` and delete the artifact after download.
Deleting old artifacts prevents a future compromise of the private key from decrypting earlier backups left on GitHub.

The `export-secrets` composite action of this repository runs `export` as the only step of a job, with the `python3` of the runner, and installs nothing but a pinned `age`.
It checks out `pyproject.toml`, so the job needs the Contents `read` permission.
It exports the secrets with `--armor` to the file `secrets-<job>.toml.age` (`secrets-<job>-<environment>.toml.age` with an environment), and uploads that file as the artifact `secrets-<job>` (`secrets-<job>-<environment>`), kept for one day.
When that name is over 200 bytes, the action cuts the file name to 180 bytes and adds 12 hexadecimal digits of the SHA-256 hash of the name, so the file name stays within the limit of the file system.
It names the artifact of the step summary `step-summaries-<job>` in the same way, and percent-encodes the environment in both names, as the `inspect-secrets` action does.
The step summary links to the artifact, and gives the command that deletes it.
Pass it these inputs:

- `secrets-json: ${{ toJSON(secrets) }}`, as a composite action cannot read the secrets.
- `export-key`, the GitHub key to encrypt to, as `USER/SHA256:...`, such as `${{ vars.SECRETS_EXPORT_KEY }}`.
  The action fails if it is empty.
- `environment` and `secret-names`, where the job has them.

The `secrets-environments` composite action gives the array that `secrets environments --with-repository` prints, as its output `environments`, for the matrix of the jobs that run `export-secrets` or `inspect-secrets`.
It checks out `pyproject.toml` in the same way.

The `export-secrets-test` composite action runs `export --self-test` in the same way, for a CI job on every pull request.
Pass it the same key as `export-key`.
Its `require-key` input defaults to `true`, except on these runs, where it defaults to `false`:

- A `pull_request` run for a pull request from a fork.
- A run where the author of the pull request, `github.actor` or `github.triggering_actor` is `dependabot[bot]`.

With `require-key: false`, the action warns if `export-key` is empty and tests only the throwaway key.
Otherwise it fails if `export-key` is empty.

To export the secrets of another repository:

1. Copy `export-secrets.yml`, under the same name, or pass `export-remote` the name that you give it with `--workflow`.
   If the default branch of the repository is not `main`, change `refs/heads/main` in the `if` of the `plan` job to that branch.
   The actions do not check the branch, so the workflow must.
2. Replace each `uses: $/.github/actions/<action>` with `uses: sjktools/repoutils/.github/actions/<action>@<tag>`.
3. Set the `SECRETS_EXPORT_KEY` variable, list it in `[tool.repoutils.variables]`, and list the secrets in `[tool.repoutils.secrets]`.
4. Run `repoutils secrets export-remote --repo OWNER/NAME`, which starts the workflow on the default branch of that repository.

`repoutils secrets export-remote` runs `export` from your own machine, and prints the decrypted secrets.
It starts the workflow that runs `export` (`--workflow FILE`, default `export-secrets.yml`) and waits for the run, in the same way as `inspect-remote`, with the same `--ref`, `--run-id`, `--timeout` and `--interval` options.
Then it downloads the encrypted files that the jobs of the run upload as `secrets-*` artifacts, and decrypts each file with `age`.
It decrypts with `~/.ssh/id_ed25519` and `~/.ssh/id_rsa`, whichever of the two files exist, or with each `--identity FILE` instead.
It writes the plaintext only to standard output, as one TOML document with a table for the repository and for each environment.
If any file fails to decrypt, it prints no secrets.
Pass `--save DIR` to also write the encrypted files to `DIR`, which the command creates if it does not exist.
Each file replaces any earlier file of the same name in `DIR`, so the latest backup replaces an earlier one.
When it finds no private key and you pass `--save DIR`, it only saves the encrypted files.
When it finds no private key and you do not pass `--save DIR`, it fails before it starts the workflow.
After it decrypts or saves every file, it deletes the `secrets-*` artifacts from the run, unless you pass `--keep-artifacts`.
`export-remote` fails in these cases:

- The run does not succeed.
- The run keeps no `secrets-*` artifacts, for example because it ran on a branch other than `main`, where the jobs of `export-secrets.yml` do not run.
- The run does not finish within 30 minutes (`--timeout MINUTES`).
- `age` fails to decrypt a file.

It uses `$GITHUB_TOKEN`, or `gh auth token` when that variable is not set, and the token needs the Actions write permission to start the workflow and to delete the artifacts.
It needs the same permissions as `inspect-remote` to list the secret names, and also takes `--no-secret-names`.
When it starts the run with the `secret-names` input, it also reads when each environment secret was last set, before the run starts and after it ends.
It fails if an environment secret was deleted or set again in the meantime, as the job could then have exported the inherited secret of that name.
It then prints and saves no secrets, and deletes the `secrets-*` artifacts even with `--keep-artifacts`, so that a later `--run-id` cannot print them.
It does the same if it cannot list the environment secrets again to check.
If it cannot delete an artifact, it names that artifact in the error, for you to delete by hand.
With `--run-id` or `--no-secret-names`, it does not make this check.
With `--run-id` and `--keep-artifacts`, the token needs only the Actions read permission.

### Copying secrets to another repository

`repoutils secrets copy SOURCE-REPO DEST-REPO` sets the secrets that `DEST-REPO` lacks to their values in `SOURCE-REPO`.
Both repositories must list their secrets in `[tool.repoutils.secrets]`, and `SOURCE-REPO` must have the `export-secrets.yml` workflow that `export-remote` runs.
Give each repository as its URL, such as `https://github.com/sjktools/repoutils`, or as `OWNER/NAME`.
For example, this command prints which secrets it would copy, and sets none:

```console
repoutils secrets copy https://github.com/OWNER/SOURCE https://github.com/OWNER/DEST --dry-run
```

`copy` reads the `pyproject.toml` of `DEST-REPO` from the default branch, or from the branch that `--dest-ref BRANCH` names.
It lists the Actions secrets and the environment secrets of `DEST-REPO`, and fails without setting anything if it cannot list them.
For each Actions secret and environment secret that the table of `DEST-REPO` lists, `copy` does these things:

- If `DEST-REPO` has the secret, `copy` leaves the value alone.
- If `DEST-REPO` lacks the secret, `copy` sets it to the value that `SOURCE-REPO` exports.
- If the export of `SOURCE-REPO` does not hold the secret, `copy` reports the secret as not copied.

A secret matches by name and kind only.
An Actions secret fills only an Actions secret, and an environment secret fills only the secret of the same name in the environment of the same name.
Names match case-insensitively, as on GitHub.
`copy` skips the `dependabot` list, because `export-remote` cannot export Dependabot secrets, and skips the `other` list, because the repository does not hold those secrets.

`copy` reads the `pyproject.toml` of `SOURCE-REPO` from the default branch, because the export runs there and that file decides what the export holds.
When `DEST-REPO` lacks any secret that it lists, `copy` lists the secrets of `SOURCE-REPO` before it exports anything.
The export can hold a secret only if the `pyproject.toml` of `SOURCE-REPO` lists the secret and `SOURCE-REPO` has the secret, and an environment secret only if that environment sets the secret itself.
`copy` reports each secret that `DEST-REPO` lacks and the export cannot hold, with the reason.
When `DEST-REPO` has every secret that it lists, or the export can hold none of the secrets that `DEST-REPO` lacks, `copy` does not start the export.
Otherwise `copy` runs `export-remote` against `SOURCE-REPO`, with the same `--workflow`, `--identity`, `--age`, `--timeout` and `--interval` options.
`copy` always passes the workflow the secret names, so an environment job exports only the secrets that the environment itself sets.
The decrypted values stay in memory, and `copy` never prints them or writes them to disk.
`copy` sets each value with `gh secret set`, which reads the value from standard input, so `gh` must be installed.
After the export, `copy` lists the secrets of `DEST-REPO` again, and leaves alone a secret that someone set while the export ran.

If `DEST-REPO` lacks an environment that has a secret to copy, `copy` creates the environment before it sets the secret.
When `[tool.repoutils.environments]` of `DEST-REPO` lists that environment, `copy` creates the environment with those settings, as `repoutils environments ensure` would, so its secrets never sit in an environment without its branch restrictions.
Otherwise `copy` creates the environment with the default settings of GitHub.

With `--dry-run`, `copy` starts no export and sets nothing.
It prints each secret that it would copy, each secret that it would not copy with the reason, and each environment that it would create.
A real run copies the same secrets, unless the export fails or a secret changes in the meantime.

`copy` exits with a non-zero code in these cases:

- It cannot read or list something that it needs.
- The export fails, in the cases that `export-remote` lists, although `copy` still sets the secrets that the export holds.
- `gh secret set` fails, or `copy` cannot create an environment.

A secret that the export of `SOURCE-REPO` does not hold does not make `copy` fail, nor does it make the export fail, even when `SOURCE-REPO` lists the secret but does not have it.

`copy` uses one token for both repositories: `$GITHUB_TOKEN`, or `gh auth token` when that variable is not set.
For `SOURCE-REPO`, the token needs the Contents `read`, Secrets `read`, Actions `read` and Environments `read` permissions, which is all that `--dry-run` needs, and the same permissions as `export-remote` to export.
For `DEST-REPO`, the token needs these permissions:

- Contents `read`, Secrets `read`, Actions `read` and Environments `read`, to read `pyproject.toml` and list the secrets, which is all that `--dry-run` needs.
- Secrets `write`, to set an Actions secret.
- Environments `write`, to set an environment secret.
- Administration `write`, to create an environment.

## Variables

`[tool.repoutils.variables]` lists the GitHub Actions variables that the workflows in the repository use, following the same structure as `[tool.repoutils.secrets]`.
The `actions` key lists repository variables, and each `environments.<name>` key lists variables for the deployment environment `<name>`.
The `other` key lists variables used by workflows that are not stored in the repository (such as organization variables), and only `check-workflows` reads `other`.
The configuration table stores only variable names and never stores variable values, so `repoutils variables` has no `ensure` subcommand.
Set a missing variable with `gh variable set NAME` (with `--env ENVIRONMENT` for an environment variable) or on the repository settings page.

`repoutils variables check` fails if the repository lacks any variable or environment listed in the table.
Unlike secret values, variable values are readable through the API, so `check` also fails when a variable value is empty or contains only whitespace.
`--exit-zero` and `--fail-on-unexpected` work in the same way as in `secrets check`.

`check` requires a token with the Variables `read` permission.
Checking environment variables also requires the Actions `read` and Environments `read` permissions.
The `GITHUB_TOKEN` provided by GitHub Actions cannot have those permissions.

`repoutils variables dump` prints the name of every variable in the repository as a `[tool.repoutils.variables]` table.
It reads the variables from the API but omits their values from the output.

In a project with the `downstreams` feature in the `features` setting of `[tool.repoutils]`, `actions` must list `DOWNSTREAM_REPOS`, which `bump-downstream.yml` reads (see [Bumping downstream projects](downstream.md)).
Otherwise `variables check` and `variables check-workflows` fail, even with `--exit-zero`.

`repoutils variables check-workflows` requires no GitHub token, just like `secrets check-workflows`.
It scans `.github/workflows` for variable references written as `vars.NAME` or `vars['NAME']`.
It fails if a workflow references a variable that no configured list names, or if a configured list names a variable that no workflow references.
If you create a variable before any workflow uses it, list its name in `unused` in addition to its store list (`actions` or `environments.<name>`).
`check-workflows` then allows the unused variable, and fails once a workflow references that variable so that you remove it from `unused`.
The command also fails when a job references an environment-only variable without specifying one of the environments that hold that variable in `environment:`.
GitHub Actions evaluates a job's `if`, `runs-on`, `name`, and `environment` name expressions before loading the job environment ([actions/runner#2472](https://github.com/actions/runner/issues/2472)).
Variables scoped to a deployment environment always evaluate to empty strings in those fields.
Therefore, `check-workflows` also fails when any of those fields references an environment-only variable, even when the job deploys to that environment.
