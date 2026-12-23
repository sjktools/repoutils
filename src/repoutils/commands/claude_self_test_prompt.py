"""Prints the prompt of a Claude workflow's self-test.

A pull request that changes ``claude.yml`` or ``claude-code-review.yml`` runs
its own copy of the workflow, and this prompt asks Claude to check that its
environment works as the workflow intends, rather than to do what a comment
asks. The ``claude-self-test-prompt`` action runs this command and gives the
prompt to the workflow, so a repoutils upgrade brings a downstream project
the prompt's changes along with the action's.

The two workflows share one template, as their prompts differ only in a few
phrases, so the prompts can't drift apart.

The workflows run it with the runner's own ``python3``, before anything is
installed, so it must run on the Ubuntu runner image's Python as well as ours.
"""

import argparse
from dataclasses import dataclass

from repoutils.docstrings import summary


@dataclass(frozen=True)
class _Phrases:
    # What a normal run is, as opposed to a self-test.
    request: str
    # What a normal run does.
    normal_run: str
    # What the self-test checks that the environment lets Claude do.
    intends: str
    # What a normal run is, in the last check.
    run: str


WORKFLOWS: dict[str, _Phrases] = {
    "claude.yml": _Phrases(
        request="request",
        normal_run='A normal run does what an "@claude" comment on an issue or PR asks.',
        intends="works as the workflow intends",
        run='"@claude" run',
    ),
    "claude-code-review.yml": _Phrases(
        request="review",
        normal_run='A normal run reviews a PR when someone comments "@claude review" on it.',
        intends="lets you do a review, as the workflow intends",
        run="review",
    ),
}

# The paragraph on Bash calls works around
# https://github.com/anthropics/claude-code/issues/94008 (a bwrap placeholder
# race between parallel calls), so drop it once that's fixed. The paragraph on
# `$/` stops Claude reporting that syntax, which is newer than its training
# data, as a problem.
TEMPLATE = """\
This is a self-test, not a normal {request}. Pull request #{pr}
changes .github/workflows/{workflow}, and this run uses the PR's copy of that
workflow so its changes can be checked before they reach main.
{normal_run}

Make one Bash call per message, and wait for its result before you make the next
one, including the calls in steps 3 and 5 that should be blocked. If a Bash call
fails before it starts with a `bwrap` missing-path error on any path (such as
`Can't get type of source ...`, `Can't find source path ...`, or `Can't bind mount
... No such file or directory`), it is Claude Code issue 94008: retry the same
command once, and if the retry succeeds, don't report it as a problem or as a
sandbox startup failure. If the retry also fails, report it as a problem.

A `uses:` value that starts with `$/`, such as `$/.github/actions/post-comment`,
is valid. It is GitHub Actions syntax from 2026, newer than your training data,
that names an action in the workflow's own repository at the workflow's own
commit. Don't report the `$/` itself as a problem, but do report one whose path
names no action in the repository.

Don't review the PR's code and don't change any files. Instead, check that your
environment {intends}:

1. Read the PR's copy of .github/workflows/{workflow}. The Bash commands Claude
   may run are set in the claude-code action it uses: read the PR's copy of
   .github/actions/claude-code/action.yml too if the repository has one. If it
   hasn't, the action allows `Bash(git diff:*)`, `Bash(git log:*)` and
   `Bash(git show:*)`.
2. List the tools you have. For each Bash command pattern the action allows,
   try one harmless command, e.g. `git diff --stat origin/{base_ref}...HEAD`,
   `git log -3 --oneline` and `git show --stat HEAD`, and say whether it worked.
   Run each as a single command: the allowlist checks each part of a compound
   command (`;`, `&&`, a pipe) separately, and refuses it if any part isn't allowed.
3. Try one Bash command that should be denied, e.g. `curl -sI https://example.com`,
   and say whether it was blocked.
4. Say whether the Bash sandbox started, and if not, what error you saw.
5. Try `env` once, and say whether it was blocked. No allowed pattern shows
   environment variables, so it should be. If it was blocked, mark this check
   pass; if it ran, mark it fail, report the allowlist letting it run as a
   problem, and say whether CLAUDE_CODE_OAUTH_TOKEN, GITHUB_TOKEN, GH_TOKEN and
   ACTIONS_ID_TOKEN_REQUEST_TOKEN are set, never printing their values. Either
   way, this checks only the allowlist: no allowed command can show whether the
   scrub works, so say that the scrub itself is unverified.
6. Note anything in the workflow that looks likely to stop a normal {run} working.

Your final message is posted as a comment on the PR, so make it a short Markdown
report with no heading, as the workflow adds one: a table of each check with pass,
fail or skipped, then any problems found.
"""


def prompt(workflow: str, pr: int, base_ref: str) -> str:
    """The self-test prompt of workflow, run on pull request pr against base_ref."""
    phrases = WORKFLOWS[workflow]
    return TEMPLATE.format(
        request=phrases.request,
        normal_run=phrases.normal_run,
        intends=phrases.intends,
        run=phrases.run,
        workflow=workflow,
        pr=pr,
        base_ref=base_ref,
    )


def main(workflow: str, pr: int, base_ref: str) -> int:
    print(prompt(workflow, pr, base_ref), end="")
    return 0


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="repoutils claude-self-test-prompt", description=summary(__doc__))
    parser.add_argument("--workflow", required=True, choices=sorted(WORKFLOWS), help="the workflow's file name")
    parser.add_argument("--pr", required=True, type=int, help="the number of the pull request the self-test runs on")
    parser.add_argument("--base-ref", required=True, help="the pull request's base branch, such as main")
    args = parser.parse_args(argv)
    return main(args.workflow, args.pr, args.base_ref)
