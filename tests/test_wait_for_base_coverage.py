import contextlib
import http.client
import io
import json
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from typing import Any
from unittest import TestCase, mock

from repoutils.commands.wait_for_base_coverage import base_ci_state, base_status
from repoutils.commands.wait_for_base_coverage import main as wait_for_base_coverage_main
from tests.test_github import NO_REDIRECT_OPEN

DESCRIPTION = "96.52% (2114/2172 lines, 610/650 branches)"


class WaitForBaseCoverageTests(TestCase):
    REPO = "owner/repo"
    SHA = "abc123"

    def _response(self, payload: bytes) -> mock.MagicMock:
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = payload
        return response

    def _http_error(self, status: int, payload: bytes) -> urllib.error.HTTPError:
        return urllib.error.HTTPError("https://example/", status, "Error", Message(), io.BytesIO(payload))

    def _call(
        self, func: Callable[..., Any], result: object, *args: Any
    ) -> tuple[Any, urllib.request.Request, mock.MagicMock]:
        """Call func with each response from GitHub in turn (result, or the
        responses it lists), not sleeping between retries."""
        responses = result if isinstance(result, list) else [result]
        with (
            mock.patch(NO_REDIRECT_OPEN, side_effect=responses) as urlopen,
            mock.patch("repoutils.github.sleep") as sleep,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            outcome = func(self.REPO, self.SHA, *args, 7)
        self.assertEqual(urlopen.call_args.kwargs, {"timeout": 7})
        return outcome, urlopen.call_args.args[0], sleep

    def _statuses(self, *contexts: str) -> mock.MagicMock:
        statuses = [{"context": c, "description": f"{c} says {DESCRIPTION}"} for c in contexts]
        return self._response(json.dumps({"state": "success", "statuses": statuses}).encode())

    def test_base_status_found(self) -> None:
        outcome, request, _ = self._call(
            base_status, self._statuses("lint", "Coverage/Project"), "coverage/project", "t0k"
        )
        self.assertEqual(outcome, (True, f"Coverage/Project says {DESCRIPTION}"))
        self.assertEqual(
            request.full_url, "https://api.github.com/repos/owner/repo/commits/abc123/status?per_page=100&page=1"
        )
        self.assertEqual(request.get_header("Authorization"), "Bearer t0k")

    def test_base_status_missing(self) -> None:
        outcome, request, _ = self._call(base_status, self._statuses("lint"), "coverage/project", "")
        self.assertEqual(outcome, (False, "no coverage/project status yet"))
        self.assertFalse(request.has_header("Authorization"))

    def test_base_status_pages(self) -> None:
        pages = [self._statuses(*(f"s{i}" for i in range(100))), self._statuses("coverage/project")]
        (found, _), request, _ = self._call(base_status, pages, "coverage/project", "")
        self.assertTrue(found)
        self.assertTrue(request.full_url.endswith("&page=2"))

    def test_base_status_errors(self) -> None:
        self.assertEqual(
            self._call(base_status, self._http_error(404, b'{"message": "No commit"}'), "coverage/project", "")[0],
            (False, "HTTP 404"),
        )
        outcome = self._call(base_status, self._response(b"<html>"), "coverage/project", "")[0]
        self.assertEqual(outcome[0], False)
        self.assertTrue(outcome[1].startswith("unexpected response: JSONDecodeError("), outcome[1])
        self.assertEqual(
            self._call(base_status, self._response(b'{"message": "odd"}'), "coverage/project", "")[0],
            (False, "unexpected response: KeyError('statuses')"),
        )

    def test_base_status_retries(self) -> None:
        outcome, _, sleep = self._call(
            base_status,
            [urllib.error.URLError("timed out"), self._http_error(502, b""), self._statuses("coverage/project")],
            "coverage/project",
            "",
        )
        self.assertEqual(outcome, (True, f"coverage/project says {DESCRIPTION}"))
        self.assertEqual(sleep.call_count, 2)
        outcome, _, _ = self._call(base_status, [urllib.error.URLError("timed out")] * 4, "coverage/project", "")
        self.assertEqual(outcome, (False, "request failed: timed out"))

    def _check_runs(self, *runs: dict[str, Any], token: str = "") -> tuple[tuple[str, str], urllib.request.Request]:
        body = json.dumps({"total_count": len(runs), "check_runs": list(runs)}).encode()
        outcome, request, _ = self._call(base_ci_state, self._response(body), "post", token)
        return outcome, request

    def test_base_ci_running(self) -> None:
        outcome, request = self._check_runs({"id": 1, "status": "in_progress", "conclusion": None})
        self.assertEqual(outcome, ("running", "post in_progress"))
        self.assertEqual(
            request.full_url,
            "https://api.github.com/repos/owner/repo/commits/abc123/check-runs?check_name=post&filter=latest",
        )
        self.assertFalse(request.has_header("Authorization"))
        # A job gets its check run only once the jobs it needs have finished.
        self.assertEqual(self._check_runs()[0], ("running", "no post check run yet"))
        self.assertEqual(
            self._check_runs({"id": 1, "status": "in_progress", "conclusion": ""})[0],
            ("running", "post in_progress"),
        )

    def test_base_ci_finished(self) -> None:
        outcome, request = self._check_runs(
            {"id": 2, "status": "completed", "conclusion": "skipped"},
            {"id": 1, "status": "in_progress", "conclusion": None},
            token="t0k",
        )
        self.assertEqual(outcome, ("finished", "post skipped"))
        self.assertEqual(request.get_header("Authorization"), "Bearer t0k")
        self.assertEqual(
            self._check_runs({"id": 1, "status": "completed", "conclusion": "success"})[0],
            ("finished", "post success"),
        )
        self.assertEqual(
            self._check_runs({"id": 1, "status": "in_progress", "conclusion": "success"})[0],
            ("finished", "post success"),
        )

    def test_base_ci_errors(self) -> None:
        self.assertEqual(
            self._call(base_ci_state, self._http_error(403, b'{"message": "no"}'), "post", "")[0],
            ("running", "HTTP 403"),
        )
        self.assertEqual(
            self._call(base_ci_state, [http.client.IncompleteRead(b"")] * 4, "post", "")[0],
            (
                "running",
                "request failed: GET https://api.github.com/repos/owner/repo/commits/abc123/check-runs"
                "?check_name=post&filter=latest: IncompleteRead(0 bytes read)",
            ),
        )
        self.assertEqual(
            self._call(base_ci_state, self._response(b'{"check_runs": [1]}'), "post", "")[0],
            ("running", "unexpected response: AttributeError(\"'int' object has no attribute 'get'\")"),
        )

    def _main(
        self, statuses: list[tuple[bool, str]], ci: list[tuple[str, str]], *args: str, pyproject: str = ""
    ) -> tuple[int, list[float], str, mock.MagicMock, mock.MagicMock]:
        now = [0.0]
        sleeps: list[float] = []

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        out = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.chdir(tmp),
            mock.patch("repoutils.commands.wait_for_base_coverage.base_status", side_effect=statuses) as status_mock,
            mock.patch("repoutils.commands.wait_for_base_coverage.base_ci_state", side_effect=ci) as ci_mock,
            mock.patch.dict("os.environ", {"GITHUB_TOKEN": "t0k"}),
            contextlib.redirect_stdout(out),
        ):
            Path("pyproject.toml").write_text(pyproject, encoding="utf-8")
            code = wait_for_base_coverage_main([self.REPO, self.SHA, *args], clock=lambda: now[0], sleep=sleep)
        return code, sleeps, out.getvalue(), status_mock, ci_mock

    def test_base_already_has_status(self) -> None:
        code, sleeps, out, statuses, ci = self._main([(True, DESCRIPTION)], [])
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [])
        self.assertEqual(out, f"Attempt 1: base commit abc123 has its coverage/project status ({DESCRIPTION})\n")
        self.assertEqual(statuses.call_args.args, (self.REPO, self.SHA, "coverage/project", "t0k", 30))
        ci.assert_not_called()

    def test_configured_status_name(self) -> None:
        _, _, out, statuses, _ = self._main(
            [(True, DESCRIPTION)], [], pyproject='[tool.repoutils.coverage]\nproject-status = "cov"\n'
        )
        self.assertEqual(statuses.call_args.args[2], "cov")
        self.assertIn("its cov status", out)

    def test_waits_for_base_ci(self) -> None:
        code, sleeps, out, _, ci = self._main(
            [(False, "no coverage/project status yet")] * 2 + [(True, DESCRIPTION)],
            [("running", "no post-coverage-status check run yet"), ("running", "post-coverage-status queued")],
        )
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [10, 10])
        self.assertIn(
            "Attempt 1: no coverage/project status yet; base CI: no post-coverage-status check run yet\n", out
        )
        self.assertNotIn("::warning::", out)
        self.assertEqual(ci.call_args.args, (self.REPO, self.SHA, "post-coverage-status", "t0k", 30))

    def test_gives_up_at_once_if_base_ci_finished_without_it(self) -> None:
        code, sleeps, out, statuses, _ = self._main(
            [(False, "no coverage/project status yet")] * 3,
            [("running", "post-coverage-status in_progress"), ("finished", "post-coverage-status skipped")],
            "--check-name",
            "post-coverage-status",
        )
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [10])
        # Read once more after the job finished, in case it posted in between.
        self.assertEqual(statuses.call_count, 3)
        self.assertTrue(
            out.endswith(
                "::warning::Base commit abc123 has no coverage/project status, "
                "and its CI has finished (post-coverage-status skipped)\n"
            )
        )

    def test_status_posted_just_before_the_job_finished(self) -> None:
        code, sleeps, out, _, _ = self._main(
            [(False, "no coverage/project status yet"), (True, DESCRIPTION)],
            [("finished", "post-coverage-status success")],
        )
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [])
        self.assertTrue(out.endswith(f"Base commit abc123 has its coverage/project status ({DESCRIPTION})\n"))

    def test_gives_up_after_timeout(self) -> None:
        code, sleeps, out, _, _ = self._main(
            [(False, "no coverage/project status yet")] * 10,
            [("running", "post-coverage-status in_progress")] * 10,
            "--timeout",
            "25",
        )
        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [10, 10])
        self.assertIn(
            "::warning::Base commit abc123 still has no coverage/project status after 25 seconds "
            "(no coverage/project status yet; base CI: post-coverage-status in_progress)\n",
            out,
        )

    def test_timeout_warning_says_why_the_status_was_missing(self) -> None:
        # E.g. a token without statuses: read, which the attempt lines alone would show.
        _, _, out, _, _ = self._main(
            [(False, "HTTP 403")] * 10, [("running", "post-coverage-status in_progress")] * 10, "--timeout", "5"
        )
        self.assertTrue(out.endswith("after 5 seconds (HTTP 403; base CI: post-coverage-status in_progress)\n"))

    def test_request_timeout_capped_by_deadline(self) -> None:
        now = [0.0]
        timeouts = []

        def request(*args: Any) -> tuple[Any, str]:
            timeouts.append(args[-1])
            now[0] += 4
            return (False if len(timeouts) % 2 else "running"), "slow"

        def sleep(seconds: float) -> None:
            now[0] += seconds

        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.chdir(tmp),
            mock.patch("repoutils.commands.wait_for_base_coverage.base_status", side_effect=request),
            mock.patch("repoutils.commands.wait_for_base_coverage.base_ci_state", side_effect=request),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = wait_for_base_coverage_main(
                [self.REPO, self.SHA, "--timeout", "20", "--interval", "1", "--request-timeout", "15"],
                clock=lambda: now[0],
                sleep=sleep,
            )
        self.assertEqual(code, 0)
        self.assertEqual(timeouts, [15, 15, 11, 7, 2, 1])

    def test_rejects_non_positive_times(self) -> None:
        for option in ("--interval", "--timeout", "--request-timeout"):
            for value in ("0", "-1", "nan"):
                with self.subTest(option=option, value=value), contextlib.redirect_stderr(io.StringIO()) as err:
                    with self.assertRaises(SystemExit):
                        wait_for_base_coverage_main([self.REPO, self.SHA, option, value])
                    self.assertIn("must be a number more than 0", err.getvalue())
