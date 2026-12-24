"""The comment that the report job of ``fix-push.yml`` posts on the pull request.

Called by ``repoutils autofix report``, which the ``autofix-report`` action
runs. It chooses the sentence from how the fix run (or relock run) ended and
how the push run's ``resolve`` and ``push`` jobs went, so a change to the
wording reaches every project with a repoutils upgrade.
"""

KINDS = ("fix", "relock")


def push_report(
    *,
    kind: str,
    start_sha: str,
    fix_conclusion: str,
    fix_url: str,
    resolve_result: str,
    push_result: str,
    run_url: str,
) -> str:
    """The Markdown to post on the pull request.

    `kind` is fix or relock, `fix_conclusion` and `fix_url` are the fix run's
    (or the relock job's) conclusion and page, `resolve_result` and
    `push_result` are the results of the push run's jobs, and `run_url` is the
    push run's page."""
    if kind not in KINDS:
        raise ValueError(f"kind must be fix or relock, not {kind!r}")
    # The push job is skipped only when resolve found no bundle. Any other
    # result means the fixes weren't pushed, whether a check refused them (the
    # branch moved on, say) or something failed.
    nothing_to_push = resolve_result == "success" and push_result == "skipped"
    if kind == "relock":
        if fix_conclusion != "success":
            text = f"/autofix [couldn't relock actions.lock]({fix_url}) on {start_sha}, so nothing was pushed."
        elif nothing_to_push:
            text = f"/autofix [relocked actions.lock]({fix_url}) on {start_sha}, but that changed nothing."
        else:
            text = f"/autofix relocked actions.lock on {start_sha}, but [didn't push it]({run_url})."
    elif fix_conclusion != "success":
        text = f"PR Fixes [failed]({fix_url}) on {start_sha}, so nothing was pushed."
    elif resolve_result == "success" and push_result == "success":
        text = f"PR Fixes [pushed its fixes]({run_url}) on top of {start_sha}."
    elif nothing_to_push:
        text = f"PR Fixes [found nothing to fix]({fix_url}) on {start_sha}."
    else:
        text = f"PR Fixes ran on {start_sha}, but [didn't push its fixes]({run_url})."
    return text + "\n"
