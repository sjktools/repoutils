"""The standard GitHub Actions workflows that ``repoutils check-workflows`` checks for.

Each workflow has its file name in ``.github/workflows``, its ``name``, and
the composite actions of repoutils that its jobs use. Commands find some of
these workflows by file name (``repoutils autofix`` starts ``fix.yml``), and
workflows find others by name (``fix-push.yml`` runs after ``PR Fixes``), so
the command checks both. A workflow that lacks one of its actions is usually
a copy of an older version of the workflow.

A test checks that repoutils' own workflows meet the standard, so the
standard and those workflows stay in step.
"""

from dataclasses import dataclass

# The repository whose composite actions the standard workflows use.
REPOSITORY = "sjktools/repoutils"
# Where the standard workflows are, to copy one that's missing.
SOURCE = f"https://github.com/{REPOSITORY}/tree/main/.github/workflows"
PYPI_PUBLICATION = "pypi-publication"
SCREENSHOTS = "screenshots"
DOWNSTREAMS = "downstreams"
# How a package other than repoutils adapts its copy of bump-downstream.yml.
DOWNSTREAMS_SOURCE = f"https://github.com/{REPOSITORY}/blob/main/docs/downstream.md#adopting-the-workflow"
# Not one to list in [tool.repoutils] features: a project has it when
# [tool.repoutils.github-releases] has a table.
GITHUB_RELEASES = "github-releases"
# Where the standard workflow of GITHUB_RELEASES is, as repoutils itself pins no releases.
GITHUB_RELEASES_SOURCE = (
    f"https://github.com/{REPOSITORY}/blob/main/docs/github-releases.md#bumping-pinned-github-releases"
)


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

    def standard_actions(self, features: frozenset[str]) -> tuple[str, ...]:
        """The actions the workflow must use in a project with features."""
        return self.actions + tuple(action for action, feature in self.feature_actions if feature in features)


WORKFLOWS: tuple[Workflow, ...] = (
    Workflow(
        "ci.yml",
        "CI",
        (
            "install-gh-actions-lock",
            "export-secrets-test",
            "push-bundle",
            "post-patch-coverage",
            "post-coverage-status",
            "long-files",
            "added-strings",
            "dependabot-fix",
            "setup-uv-just",
        ),
        feature_actions=(("release-tag", PYPI_PUBLICATION), ("post-screenshots", SCREENSHOTS)),
    ),
    Workflow("fix.yml", "PR Fixes", ("autofix-check", "autofix-merge", "install-gh-actions-lock", "setup-uv-just")),
    Workflow("fix-push.yml", "PR Fixes Push", ("autofix-resolve", "push-bundle", "post-comment")),
    Workflow("autofix-comment.yml", "PR Fixes on comment", ("autofix-start", "autofix-relock")),
    Workflow("claude.yml", "Claude Code", ("claude-route", "post-comment")),
    Workflow("claude-code-review.yml", "Claude Code Review", ("claude-route", "post-comment")),
    Workflow("bump-uv.yml", "Bump uv", ("uv-bump", "uv-bump-push")),
    Workflow("inspect-secrets.yml", "Inspect Secrets", ("secrets-environments", "inspect-secrets")),
    Workflow("export-secrets.yml", "Export Secrets", ("secrets-environments", "export-secrets")),
    Workflow("publish-pypi.yml", "Publish", ("build-dist", "prepare-publish"), PYPI_PUBLICATION),
    Workflow("bump-version.yml", "Bump Version", ("bump-version",), PYPI_PUBLICATION),
    Workflow("testpypi-comment.yml", "TestPyPI comment", ("testpypi-dispatch",), PYPI_PUBLICATION),
    Workflow("attestations.yml", "Attestations", ("build-dist", "prepare-publish"), PYPI_PUBLICATION),
    Workflow(
        "bump-downstream.yml",
        "Bump downstream",
        ("downstream-plan", "downstream-bump", "downstream-push", "downstream-finish"),
        DOWNSTREAMS,
        source=DOWNSTREAMS_SOURCE,
    ),
    Workflow(
        "bump-github-releases.yml",
        "Bump GitHub releases",
        ("github-releases-bump",),
        GITHUB_RELEASES,
        source=GITHUB_RELEASES_SOURCE,
    ),
)
BY_FILE = {workflow.file: workflow for workflow in WORKFLOWS}
