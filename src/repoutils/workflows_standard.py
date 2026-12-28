"""The standard GitHub Actions workflows that ``repoutils check-workflows`` checks for.

Each workflow has its file name in ``.github/workflows``, its ``name``, the
composite actions of repoutils that its jobs use, and the ids of its jobs. Commands find some of
these workflows by file name (``repoutils autofix`` starts ``fix.yml``), and
workflows find others by name (``fix-push.yml`` runs after ``PR Fixes``), so
the command checks both. A workflow that lacks one of its actions is usually
a copy of an older version of the workflow.

The command checks that each standard job is there, by id, and with
``--extras`` lists the jobs a project has beyond them. It also checks that
every workflow, standard or not, sets the ``ENV`` entries (``PYTHONUNBUFFERED: "1"``) in its top-level
``env`` and ``permissions: {}`` at the top level, and that each standard workflow's top-level
``concurrency`` is its standard one, unless ``[tool.repoutils.workflows] omit-checks`` turns that
check off for the workflow.
It also checks that ``.github/jactionlint.yaml``, which ``just lint-workflows``
runs jactionlint with, has the contents of ``JACTIONLINT``, up to comments,
whitespace and quoting.

A test checks that repoutils' own workflows meet the standard, and have
exactly its jobs, and that its own ``.github/jactionlint.yaml`` is ``JACTIONLINT``,
so the standard and those files stay in step.
"""

from dataclasses import dataclass
from pathlib import Path

from repoutils.config import GITHUB_RELEASES

# Top-level env entries that every workflow, standard or not, must set, as (name, value).
ENV: tuple[tuple[str, str], ...] = (("PYTHONUNBUFFERED", "1"),)
# The repository whose composite actions the standard workflows use.
REPOSITORY = "sjktools/repoutils"
# Where the standard workflows are, to copy one that's missing.
SOURCE = f"https://github.com/{REPOSITORY}/tree/main/.github/workflows"
PYPI_PUBLICATION = "pypi-publication"
SCREENSHOTS = "screenshots"
DOWNSTREAMS = "downstreams"
# How a package other than repoutils adapts its copy of bump-downstream.yml.
DOWNSTREAMS_SOURCE = f"https://github.com/{REPOSITORY}/blob/main/docs/downstream.md#adopting-the-workflow"
# Where the standard workflow of GITHUB_RELEASES is, as repoutils itself pins no releases.
GITHUB_RELEASES_SOURCE = (
    f"https://github.com/{REPOSITORY}/blob/main/docs/github-releases.md#bumping-pinned-github-releases"
)

# The jactionlint config that `just lint-workflows` uses, and where to copy it from.
JACTIONLINT_FILE = Path(".github/jactionlint.yaml")
JACTIONLINT_SOURCE = f"https://github.com/{REPOSITORY}/blob/main/{JACTIONLINT_FILE.as_posix()}"
JACTIONLINT = """\
# The default profile, which adds the security and policy rules to the
# correctness profile (what actionlint checks). unpinned-uses stays off, as
# actions are pinned to commits by .github/workflows/actions.lock rather than in
# the workflows themselves.
profile: default
rules:
  unpinned-uses: off
"""


# A group whose runs wait their turn, all of them: without queue: max, a group keeps
# only one waiting run, so a newer waiting run cancels an older one.
QUEUED: tuple[tuple[str, str], ...] = (("cancel-in-progress", "false"), ("queue", "max"))


def pull_request_group(file: str, prefix: str = "") -> str:
    """The concurrency group of a workflow whose runs on a pull request cancel the run of its
    earlier commit. On a pull request, it's the pull request's number, after the workflow's file
    name (and prefix), as every workflow of a repository shares its groups. Any other run gets
    its own group, as a group keeps only one pending run."""
    pull_request = f"format('{prefix}{file}-{{0}}', github.event.pull_request.number)"
    return f"${{{{ github.event_name == 'pull_request' && {pull_request} || github.run_id }}}}"


def pull_request_concurrency(file: str, prefix: str = "") -> tuple[tuple[str, str], ...]:
    return (("group", pull_request_group(file, prefix)), ("cancel-in-progress", "true"))


def comment_concurrency(file: str, command: str) -> tuple[tuple[str, str], ...]:
    """The concurrency of a workflow that runs on a pull request comment's command, such as
    /autofix. Only a member's command comment waits for the pull request's earlier one, and every
    other comment gets its own group, so it can't take a command's place in the queue."""
    group = (
        "${{ github.event.issue.pull_request && "
        """contains(fromJSON('["OWNER", "MEMBER"]'), github.event.comment.author_association) && """
        f"contains(github.event.comment.body, '/{command}') && "
        f"format('{file}-{{0}}', github.event.issue.number) || github.run_id }}}}"
    )
    return (("group", group), *QUEUED)


@dataclass(frozen=True)
class Workflow:
    file: str
    name: str
    # The composite actions of repoutils that the workflow must use.
    actions: tuple[str, ...]
    # The feature that makes the workflow standard, or None if it always is.
    feature: str | None = None
    # Actions that only the feature makes standard in this workflow.
    feature_actions: tuple[tuple[str, str], ...] = ()
    # Where to copy the workflow from, or how to adapt it, if not just from repoutils' own workflows.
    source: str | None = None
    # The ids of its standard jobs.
    jobs: tuple[str, ...] = ()
    # Jobs that only the feature makes standard in this workflow.
    feature_jobs: tuple[tuple[str, str], ...] = ()
    # The keys and values of its standard top-level concurrency, or () if it has none.
    concurrency: tuple[tuple[str, str], ...] = ()
    # The ids of its jobs that need their checkout's full history, with `fetch-depth: 0`.
    full_history: tuple[str, ...] = ()

    def standard_actions(self, features: frozenset[str]) -> tuple[str, ...]:
        """The actions the workflow must use in a project with features."""
        return self.actions + tuple(action for action, feature in self.feature_actions if feature in features)

    def standard_jobs(self, features: frozenset[str]) -> tuple[str, ...]:
        """The ids of the workflow's standard jobs in a project with features."""
        return self.jobs + tuple(job for job, feature in self.feature_jobs if feature in features)


WORKFLOWS: tuple[Workflow, ...] = (
    Workflow(
        "ci.yml",
        "CI",
        (
            "install-gh-actions-lock",
            "export-secrets-test",
            "push-bundle",
            "coverage-report",
            "post-patch-coverage",
            "post-coverage-status",
            "long-files",
            "added-strings",
            "dependabot-fix",
            "setup-uv-just",
        ),
        feature_actions=(
            ("release-tag", PYPI_PUBLICATION),
            ("take-screenshots", SCREENSHOTS),
            ("post-screenshots", SCREENSHOTS),
        ),
        jobs=(
            "test",
            "build",
            "coverage",
            "post-patch-coverage",
            "post-coverage-status",
            "long-files",
            "added-strings",
            "secrets-export",
            "dependabot-fix",
            "dependabot-push",
        ),
        feature_jobs=(("release", PYPI_PUBLICATION), ("screenshots", SCREENSHOTS), ("post-screenshots", SCREENSHOTS)),
        concurrency=pull_request_concurrency("ci.yml"),
    ),
    Workflow(
        "fix.yml",
        "PR Fixes",
        ("autofix-check", "autofix-merge", "install-gh-actions-lock", "setup-uv-just", "autofix-bundle"),
        jobs=("fix",),
        concurrency=(("group", "fix-${{ github.ref }}"),),
    ),
    Workflow(
        "fix-push.yml",
        "PR Fixes Push",
        ("autofix-resolve", "push-bundle", "autofix-report", "post-comment"),
        jobs=("resolve", "push", "report"),
        concurrency=(("group", "fix-push-${{ github.event.workflow_run.id || inputs.run-id }}"),),
    ),
    Workflow(
        "autofix-comment.yml",
        "PR Fixes on comment",
        ("autofix-start", "autofix-relock"),
        jobs=("dispatch", "relock", "retry"),
        concurrency=comment_concurrency("autofix-comment.yml", "autofix"),
    ),
    Workflow(
        "claude.yml",
        "Claude Code",
        ("claude-route", "claude-self-test-prompt", "claude-code", "claude-self-test-report", "post-comment"),
        jobs=("route", "claude", "self-test-report"),
        concurrency=pull_request_concurrency("claude.yml", "self-test-"),
    ),
    Workflow(
        "claude-code-review.yml",
        "Claude Code Review",
        ("claude-route", "claude-self-test-prompt", "claude-code", "claude-self-test-report", "post-comment"),
        jobs=("route", "claude-review"),
        concurrency=pull_request_concurrency("claude-code-review.yml", "self-test-"),
    ),
    Workflow(
        "bump-uv.yml",
        "Bump uv",
        ("uv-bump", "uv-bump-push"),
        jobs=("bump", "push"),
        concurrency=(("group", "bump-uv"),),
    ),
    Workflow("bump-just.yml", "Bump just", ("just-bump",), jobs=("bump",), concurrency=(("group", "bump-just"),)),
    Workflow(
        "dependabot-merge.yml",
        "Dependabot merge",
        ("dependabot-merge",),
        jobs=("merge",),
        concurrency=(("group", "dependabot-merge"),),
    ),
    Workflow(
        "inspect-secrets.yml", "Inspect Secrets", ("secrets-environments", "inspect-secrets"), jobs=("plan", "inspect")
    ),
    Workflow(
        "export-secrets.yml", "Export Secrets", ("secrets-environments", "export-secrets"), jobs=("plan", "export")
    ),
    Workflow(
        "publish-pypi.yml",
        "Publish",
        ("build-dist", "prepare-publish"),
        PYPI_PUBLICATION,
        jobs=("build", "publish-testpypi", "verify-testpypi", "publish-pypi", "verify-pypi"),
        # A cancelled publish can leave a release half done.
        concurrency=(("group", "publish-pypi.yml-${{ github.ref }}"), *QUEUED),
    ),
    Workflow("bump-version.yml", "Bump Version", ("bump-version",), PYPI_PUBLICATION, jobs=("bump-version",)),
    Workflow(
        "testpypi-comment.yml",
        "TestPyPI comment",
        ("testpypi-dispatch",),
        PYPI_PUBLICATION,
        jobs=("dispatch",),
        concurrency=comment_concurrency("testpypi-comment.yml", "testpypi"),
    ),
    Workflow(
        "attestations.yml",
        "Attestations",
        ("build-dist", "prepare-publish"),
        PYPI_PUBLICATION,
        jobs=("build", "attest"),
        concurrency=pull_request_concurrency("attestations.yml"),
    ),
    Workflow(
        "bump-downstream.yml",
        "Bump downstream",
        ("downstream-plan", "downstream-bump", "downstream-push", "downstream-finish"),
        DOWNSTREAMS,
        source=DOWNSTREAMS_SOURCE,
        jobs=("plan", "bump", "push", "finish"),
        # plan checks a test run's commit is on the default branch, and bump
        # and push check a release contains the commit of a pin they move.
        full_history=("plan", "bump", "push"),
        # Every completed Publish run starts one, even on another branch, and the
        # finish job can wait an hour, so a stray run would otherwise replace a release's.
        concurrency=(("group", "bump-downstream"), *QUEUED),
    ),
    Workflow(
        "upgrade-issues.yml",
        "Upgrade issues",
        ("downstream-upgrade-issues",),
        DOWNSTREAMS,
        source=DOWNSTREAMS_SOURCE,
        jobs=("upgrade-issues",),
        concurrency=(("group", "upgrade-issues"), *QUEUED),
    ),
    Workflow(
        "bump-github-releases.yml",
        "Bump GitHub releases",
        ("github-releases-bump",),
        GITHUB_RELEASES,
        source=GITHUB_RELEASES_SOURCE,
        jobs=("bump",),
        concurrency=(("group", "bump-github-releases"),),
    ),
)
BY_FILE = {workflow.file: workflow for workflow in WORKFLOWS}
