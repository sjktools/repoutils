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
``env`` and ``permissions: {}`` at the top level, and that ``ci.yml`` cancels a pull request's superseded runs.
It checks that each workflow with ``queues_runs`` keeps every waiting run in its concurrency group.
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
    # Whether a push to a pull request must cancel the workflow's run of the earlier commit.
    cancels_superseded_runs: bool = False
    # Whether its top-level concurrency, if it has one, must keep every waiting run, with `queue: max`.
    queues_runs: bool = False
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
        cancels_superseded_runs=True,
    ),
    Workflow(
        "fix.yml",
        "PR Fixes",
        ("autofix-check", "autofix-merge", "install-gh-actions-lock", "setup-uv-just", "autofix-bundle"),
        jobs=("fix",),
    ),
    Workflow(
        "fix-push.yml",
        "PR Fixes Push",
        ("autofix-resolve", "push-bundle", "autofix-report", "post-comment"),
        jobs=("resolve", "push", "report"),
    ),
    Workflow(
        "autofix-comment.yml",
        "PR Fixes on comment",
        ("autofix-start", "autofix-relock"),
        jobs=("dispatch", "relock", "retry"),
        queues_runs=True,
    ),
    Workflow(
        "claude.yml",
        "Claude Code",
        ("claude-route", "claude-self-test-prompt", "claude-code", "claude-self-test-report", "post-comment"),
        jobs=("route", "claude", "self-test-report"),
    ),
    Workflow(
        "claude-code-review.yml",
        "Claude Code Review",
        ("claude-route", "claude-self-test-prompt", "claude-code", "claude-self-test-report", "post-comment"),
        jobs=("route", "claude-review"),
    ),
    Workflow("bump-uv.yml", "Bump uv", ("uv-bump", "uv-bump-push"), jobs=("bump", "push")),
    Workflow("bump-just.yml", "Bump just", ("just-bump",), jobs=("bump",)),
    Workflow("dependabot-merge.yml", "Dependabot merge", ("dependabot-merge",), jobs=("merge",)),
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
        queues_runs=True,
    ),
    Workflow("bump-version.yml", "Bump Version", ("bump-version",), PYPI_PUBLICATION, jobs=("bump-version",)),
    Workflow(
        "testpypi-comment.yml",
        "TestPyPI comment",
        ("testpypi-dispatch",),
        PYPI_PUBLICATION,
        jobs=("dispatch",),
        queues_runs=True,
    ),
    Workflow(
        "attestations.yml",
        "Attestations",
        ("build-dist", "prepare-publish"),
        PYPI_PUBLICATION,
        jobs=("build", "attest"),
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
        queues_runs=True,
    ),
    Workflow(
        "upgrade-issues.yml",
        "Upgrade issues",
        ("downstream-upgrade-issues",),
        DOWNSTREAMS,
        source=DOWNSTREAMS_SOURCE,
        jobs=("upgrade-issues",),
        queues_runs=True,
    ),
    Workflow(
        "bump-github-releases.yml",
        "Bump GitHub releases",
        ("github-releases-bump",),
        GITHUB_RELEASES,
        source=GITHUB_RELEASES_SOURCE,
        jobs=("bump",),
    ),
)
BY_FILE = {workflow.file: workflow for workflow in WORKFLOWS}
