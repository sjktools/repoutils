"""Check what an agent can read, as `plan-issue`, `implement-issue` and `review-pr` run it.

It asks the agent for a fact about each target that only reading it gives:
the title and author of an issue, the head commit of a pull request, the head
commit of a repository's default branch, or the ``<title>`` of a web page.
It then checks each answer against what it reads itself, so a guessed answer
fails. A target is an issue or pull request URL, a repository (``owner/repo``
or its URL) or any other ``http`` or ``https`` URL. With no targets, it uses
the current repository's latest issue and latest pull request from its owner,
members or collaborators.

It runs the agent in the current directory, which is mounted read-only with
``--isolate``, with the same options as ``plan-issue``. Its only default setup
command installs ``gh`` if the image lacks it, as it runs nothing from the project.
It prints ``pass``, ``fail`` or ``couldn't read`` (with the agent's reason)
for each target, and exits 1 if any target fails."""

import argparse
import functools
import html.parser
import json
import re
import shlex
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple, override
from urllib.parse import quote, urlparse

from repoutils import agent_harness, agent_trust, github, issue_agent
from repoutils.codex_agent import printable
from repoutils.commands import agy_sandbox
from repoutils.docstrings import summary

PROG = "repoutils agent-self-test"
UNREADABLE = "couldn't read"
_REPO_PATH_RE = re.compile(r"^/?([A-Za-z0-9][A-Za-z0-9_-]*)/([A-Za-z0-9._-]+?)(?:\.git)?/?$")
_SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# Enough of a page to hold its <title>, which belongs in its <head>.
_PAGE_BYTES = 1 << 20
_FACTS = {
    "issue": 'its "title", and its "author" (the login of the account that opened it)',
    "pull request": 'its "head_sha" (the full SHA of its head commit)',
    "repository": 'its "head_sha" (the full SHA of the head commit of its default branch)',
    "page": 'its "title" (the text of its `<title>` element)',
}


class Target(NamedTuple):
    """A target to read: its kind (a key of ``_FACTS``), its repository and number where it has them, and its URL."""

    kind: str
    url: str
    repo: str = ""
    number: int = 0

    def label(self) -> str:
        if self.kind in {"issue", "pull request"}:
            return f"{self.kind} {self.repo}#{self.number}"
        if self.kind == "repository":
            return f"repository {self.repo}"
        return f"page {self.url}"


def _repository(text: str) -> str | None:
    """``owner/repo`` from ``owner/repo`` or a github.com repository URL, or None."""
    parsed = urlparse(text)
    if parsed.scheme in {"http", "https"}:
        if parsed.netloc.lower() not in {"github.com", "www.github.com"} or parsed.query or parsed.fragment:
            return None
        path = parsed.path
    elif parsed.scheme or "://" in text:
        return None
    else:
        path = text
    match = _REPO_PATH_RE.match(path)
    if match is None or match.group(2) in {".", ".."}:
        return None
    return f"{match.group(1)}/{match.group(2)}"


def parse_target(text: str) -> Target:
    """The target that ``text`` names, or ValueError."""
    text = text.strip()
    for kind, parse in (("issue", issue_agent.parse_issue_url), ("pull request", issue_agent.parse_pr_url)):
        try:
            repo, number = parse(text)
        except ValueError:
            continue
        path = "issues" if kind == "issue" else "pull"
        return Target(kind, f"https://github.com/{repo}/{path}/{number}", repo, number)
    if (name := _repository(text)) is not None:
        return Target("repository", f"https://github.com/{name}", name)
    parsed = urlparse(text)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return Target("page", text)
    raise ValueError(f"Not an issue, pull request, repository or http(s) URL: {text}")


def default_targets(repo: str, token: str) -> list[Target]:
    """``repo``'s latest issue and latest pull request opened by its owner, a member or a collaborator, each
    if it has one, as the agent may hold a token that untrusted text could steer it to write with."""
    targets: list[Target] = []
    query = "state=all&sort=created&direction=desc"
    # The issues list includes pull requests.
    issues = github.paginate(f"{github.API_URL}/repos/{repo}/issues?{query}", token)
    if issue := next((item for item in issues if "pull_request" not in item and agent_trust.is_trusted(item)), None):
        targets.append(Target("issue", str(issue["html_url"]), repo, int(issue["number"])))
    pulls = github.paginate(f"{github.API_URL}/repos/{repo}/pulls?{query}", token)
    if pull := next((item for item in pulls if agent_trust.is_trusted(item)), None):
        targets.append(Target("pull request", str(pull["html_url"]), repo, int(pull["number"])))
    if not targets:
        raise RuntimeError(
            f"{repo} has no issues or pull requests from its owner, members or collaborators, "
            "so name the targets to read."
        )
    return targets


class _TitleParser(html.parser.HTMLParser):
    """Keeps the text of the first ``<title>``, skipping comments and attributes as a browser does."""

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] | None = None
        self.done = False

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title" and not self.done and self.parts is None:
            self.parts = []

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self.parts is not None:
            self.done = True

    @override
    def handle_data(self, data: str) -> None:
        if self.parts is not None and not self.done:
            self.parts.append(data)


def _page_title(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "repoutils-agent-self-test"})
    with urllib.request.urlopen(request, timeout=60) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        content = response.read(_PAGE_BYTES)
    try:
        text = content.decode(charset, errors="replace")
    except LookupError:
        text = content.decode("utf-8", errors="replace")
    parser = _TitleParser()
    parser.feed(text)
    parser.close()
    if parser.parts is None:
        raise RuntimeError(f"{url} has no <title>, so it can't be a target.")
    return "".join(parser.parts)


def read_facts(target: Target, token: str) -> dict[str, str]:
    """The facts that the agent should give for ``target``, as this command reads them."""
    api = f"{github.API_URL}/repos/{target.repo}"
    if target.kind == "issue":
        issue = github.request("GET", f"{api}/issues/{target.number}", token)
        if "pull_request" in issue:
            raise RuntimeError(f"{target.repo}#{target.number} is a pull request, not an issue.")
        return {"title": str(issue["title"]), "author": str((issue.get("user") or {}).get("login") or "")}
    if target.kind == "pull request":
        return {"head_sha": github.pr_head(target.repo, target.number, token)}
    if target.kind == "repository":
        branch = quote(str(github.request("GET", api, token)["default_branch"]), safe="")
        return {"head_sha": str(github.request("GET", f"{api}/branches/{branch}", token)["commit"]["sha"])}
    return {"title": _page_title(target.url)}


def _normal(key: str, value: str) -> str:
    if key == "title":
        return " ".join(value.split())
    # SHAs and logins don't depend on case, and an author may come with its @.
    return value.strip().removeprefix("@").lower()


def build_prompt(targets: list[Target], *, isolate: bool, github_token: bool) -> str:
    """The prompt that asks for each target's facts, with the note on reading references for this mode."""
    lines = [
        "This is a self-test of what you can read from here. For each target below, read it and report "
        "the facts asked for, which you can know only by reading it. Don't modify any files."
        + agent_harness.github_note(isolate=isolate, github_token=github_token, report_in="that target's line"),
        "",
        "End your answer with one line of JSON for each target, and nothing after them, like these:",
        '{"target": 1, "title": "...", "author": "..."}',
        '{"target": 2, "unreadable": "why you couldn\'t read it"}',
        "",
        "Targets:",
    ]
    lines += [
        f"{index}. The {target.label()} ({target.url}): {_FACTS[target.kind]}."
        for index, target in enumerate(targets, 1)
    ]
    return "\n".join(lines) + "\n"


def parse_answers(text: str) -> dict[int, dict[str, Any]]:
    """The last JSON object for each target number in the agent's answer."""
    answers: dict[int, dict[str, Any]] = {}
    for line in text.splitlines():
        line = line.strip().strip("`")
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and isinstance(number := value.get("target"), int) and not isinstance(number, bool):
            answers[number] = value
    return answers


class Result(NamedTuple):
    """A target's outcome: ``pass``, ``fail`` or ``couldn't read``, and why."""

    outcome: str
    detail: str = ""


def check(
    expected: Mapping[str, str], answer: Mapping[str, object] | None, reread: Callable[[], Mapping[str, str]]
) -> Result:
    """Compare ``answer`` with ``expected``, then with ``reread()``, as a head may move while the agent runs."""
    if answer is None:
        return Result("fail", "no answer")
    if isinstance(reason := answer.get("unreadable"), str) and reason.strip():
        return Result(UNREADABLE, printable(reason))
    wrong = _wrong(expected, answer)
    if wrong and (fresh := reread()) != expected:
        wrong = _wrong(fresh, answer)
    return Result("fail", "; ".join(wrong)) if wrong else Result("pass")


def _wrong(expected: Mapping[str, str], answer: Mapping[str, object]) -> list[str]:
    wrong = []
    for key, value in expected.items():
        given = answer.get(key)
        if not isinstance(given, str):
            wrong.append(f"no {key}")
        elif _normal(key, given) != _normal(key, value):
            wrong.append(f"{key} is {json.dumps(printable(given))}, not {json.dumps(printable(value))}")
    return wrong


def _validate(args: argparse.Namespace) -> list[str]:
    agent_harness.validate_harness(args)
    if args.isolate and args.agy_cmd is not None:
        raise ValueError("--isolate cannot be combined with --agy-cmd.")
    agy_cmd = shlex.split(args.agy_cmd if args.agy_cmd is not None else "agy")
    if not agy_cmd:
        raise ValueError("--agy-cmd must not be empty.")
    agy_sandbox.validate_setup_args(args)
    agy_sandbox.validate_memory_args(args)
    agent_harness.validate_github_token_args(args)
    agy_sandbox.validate_microsandbox_version(args.microsandbox_version, isolate=args.isolate)
    return agy_cmd


def _setup(args: argparse.Namespace) -> list[str]:
    """The setup commands for the VM: --setup's, none with --no-setup or on the host, else only gh's."""
    if args.no_setup or not args.isolate:
        return []
    return list(args.setup) if args.setup is not None else [agy_sandbox.install_gh_step()]


def _run(args: argparse.Namespace) -> int:
    agy_cmd = _validate(args)
    targets = [parse_target(text) for text in args.targets]
    msb_cmd = agy_sandbox.microsandbox_command(args.microsandbox_version)
    token = github.token()
    if not targets:
        targets = default_targets(github.repo(None), token)
    expected = [read_facts(target, token) for target in targets]

    repo_dir = Path.cwd()
    setup = _setup(args)
    github_token = agent_harness.vm_github_token(args, token)
    if args.isolate:
        agent_harness.prepare_isolated(args.harness, msb_cmd=msb_cmd)
    agent_harness.log_run(args)
    answer = issue_agent.run_agent(
        repo_dir,
        build_prompt(targets, isolate=args.isolate, github_token=github_token is not None),
        model=args.model,
        effort=args.effort,
        agy_cmd=agy_cmd,
        harness=args.harness,
        sandbox=args.sandbox,
        dangerously_skip_permissions=args.isolate or args.dangerously_skip_permissions,
        isolate=args.isolate,
        name_prefix="agent-self-test",
        read_only=True,
        setup=setup,
        memory=agy_sandbox.memory(args.memory, repo_dir) if args.isolate else agy_sandbox.DEFAULT_MEMORY,
        msb_cmd=msb_cmd,
        github_token=github_token,
    )
    answers = parse_answers(answer)
    outcomes: list[str] = []
    for index, (target, facts) in enumerate(zip(targets, expected, strict=True), 1):
        result = check(facts, answers.get(index), functools.partial(read_facts, target, token))
        outcomes.append(result.outcome)
        print(f"{result.outcome}: {target.label()}" + (f": {result.detail}" if result.detail else ""))
    failed = outcomes.count("fail")
    unread = outcomes.count(UNREADABLE)
    print(f"{outcomes.count('pass')} passed, {failed} failed, {unread} couldn't be read.")
    return 1 if failed else 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=summary(__doc__),
        epilog="Reads the targets with $GITHUB_TOKEN, defaulting to `gh auth token`.",
    )
    agent_harness.add_harness_argument(parser)
    parser.add_argument(
        "targets",
        nargs="*",
        metavar="TARGET",
        help="An issue or pull request URL, a repository (owner/repo or its URL) or a web page URL "
        "(default: the current repository's latest issue and pull request)",
    )
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument(
        "--isolate",
        action="store_true",
        help="Run the selected CLI in microsandbox, with the current directory mounted read-only",
    )
    where.add_argument("--on-host", action="store_true", help="Run the selected CLI on this machine")
    parser.add_argument("--model", default=None, help="Model to request (default: as plan-issue chooses it)")
    parser.add_argument("--effort", choices=agent_harness.EFFORT_CHOICES, help="Reasoning effort")
    parser.add_argument(
        "--agy-cmd",
        default=None,
        help="Command prefix used to invoke Antigravity (default: agy; not allowed with --isolate)",
    )
    parser.add_argument(
        "--setup",
        action="append",
        metavar="COMMAND",
        help="A shell command to run in the microsandbox VM before the agent, with --isolate; repeat for more "
        "(default: install gh if the image lacks it)",
    )
    parser.add_argument("--no-setup", action="store_true", help="Run no setup commands before the agent")
    agy_sandbox.add_memory_argument(parser)
    agy_sandbox.add_microsandbox_version_argument(parser)
    agent_harness.add_github_token_argument(parser)
    parser.add_argument("--sandbox", action="store_true", help="Pass agy's own --sandbox for host terminal sandboxing")
    parser.add_argument(
        "--dangerously-skip-permissions",
        action="store_true",
        help="Pass --dangerously-skip-permissions to agy with --on-host (automatic for isolated agy)",
    )
    return agent_harness.parse_agent_args(parser, argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    return github.guarded(f"{github.annotation('error')}{PROG}: ", lambda: _run(args))


run = main
