import contextlib
import io
import tempfile
import textwrap
from pathlib import Path
from unittest import TestCase

from repoutils.commands.check_sentence_per_line import _problems as sentence_per_line_problems
from repoutils.commands.check_sentence_per_line import main as sentence_per_line_main
from repoutils.commands.check_sentence_per_line import run as sentence_per_line_run


class CheckSentencePerLineTests(TestCase):
    def test_problem_detection_respects_exceptions(self) -> None:
        text = textwrap.dedent("""\
            This is one sentence.
            This line has two sentences. Another starts here.
            This line mentions e.g. A thing and is still one sentence.
            1. Ordered list marker is ignored.
            # Heading. Another heading sentence.
            | Column. One | Column Two. |
            <p>HTML. Another sentence.</p>
            Ellipsis ... (still one sentence).
            `Code. Another sentence.`
            ```python
            print("Sentence. Another")
            ```

            ~~~
            Tilde fence. Another sentence.
            ~~~
            Prose with `a | b` in code. Another sentence.
            Two spaces.  Another sentence.
            Done. `Code` starts this one.
            A stray ` backtick. Another sentence.
            ```
            ```text
            Still code. Not prose.
            ```
            ``Code with ` inside. Still code`` is one sentence.
            - 1. Bulleted ordered marker is ignored.
            > 1. Quoted ordered marker is ignored.
            A word like fetc. Is not an abbreviation.
            Capitalised E.g. Still an abbreviation.
            “Curly quotes.” Another sentence.
            """)
        self.assertEqual(
            sentence_per_line_problems(text),
            [
                (2, "This line has two sentences. Another starts here."),
                (17, "Prose with `a | b` in code. Another sentence."),
                (18, "Two spaces.  Another sentence."),
                (19, "Done. `Code` starts this one."),
                (20, "A stray ` backtick. Another sentence."),
                (28, "A word like fetc. Is not an abbreviation."),
                (30, "“Curly quotes.” Another sentence."),
            ],
        )

    def _run(self, files: dict[str, str | bytes]) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            for name, contents in files.items():
                (path / name).write_bytes(contents.encode() if isinstance(contents, str) else contents)
            stdout = io.StringIO()
            with contextlib.chdir(path), contextlib.redirect_stdout(stdout):
                code = sentence_per_line_main()
        return code, stdout.getvalue()

    def test_main_passes(self) -> None:
        code, stdout = self._run({"AGENTS.md": "One sentence.\n", "README.md": "Another sentence.\n"})
        self.assertEqual(code, 0)
        self.assertIn("one-sentence-per-line formatting", stdout)

    def test_main_reads_docs_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "docs").mkdir()
            (path / "docs" / "how.md").write_text("One sentence. Another sentence.\n")
            stdout = io.StringIO()
            with contextlib.chdir(path), contextlib.redirect_stdout(stdout):
                code = sentence_per_line_main()
        self.assertEqual(code, 1)
        self.assertIn("docs/how.md:1: sentence boundary mid-line", stdout.getvalue())

    def test_main_reports_a_file_it_cannot_read_and_checks_the_rest(self) -> None:
        code, stdout = self._run({"AGENTS.md": b"Caf\xe9.\n", "README.md": "One sentence. Another sentence.\n"})
        self.assertEqual(code, 1)
        self.assertEqual(
            stdout.splitlines(),
            [
                "One-sentence-per-line check failed:",
                "- AGENTS.md: cannot read (not valid UTF-8)",
                "- README.md:1: sentence boundary mid-line: One sentence. Another sentence.",
            ],
        )

    def test_main_reports_failures(self) -> None:
        code, stdout = self._run(
            {
                "AGENTS.md": "One sentence. Another sentence.\n",
                "README.md": "Only one sentence.\n",
            }
        )
        self.assertEqual(code, 1)
        self.assertIn("AGENTS.md:1: sentence boundary mid-line", stdout)
        self.assertNotIn("README.md:1", stdout)

    def test_run_checks_only_the_files_named(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), contextlib.redirect_stdout(io.StringIO()):
            Path("AGENTS.md").write_text("One sentence. Another sentence.\n", encoding="utf-8")
            Path("README.md").write_text("One sentence.\n", encoding="utf-8")
            self.assertEqual(sentence_per_line_run(["README.md"]), 0)
            self.assertEqual(sentence_per_line_run([]), 1)

    def test_run_rejects_a_named_path_that_is_not_a_file(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.chdir(tmp),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
            self.assertRaises(SystemExit) as error,
        ):
            sentence_per_line_run(["missing.md"])
        self.assertEqual(error.exception.code, 2)
        self.assertIn("missing.md is not a file", stderr.getvalue())
