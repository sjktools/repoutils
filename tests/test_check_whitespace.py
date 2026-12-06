import contextlib
import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, skipIf

from repoutils.commands.check_whitespace import _problems
from repoutils.commands.check_whitespace import main as whitespace_main


class CheckWhitespaceTests(TestCase):
    def test_problems(self) -> None:
        cases = [
            (b"", []),
            (b"a\nb\n", []),
            (b"a\n\nb\n", []),
            (b"\n", [(None, "has only newlines; an empty file should have none")]),
            (b"\n\n", [(None, "has only newlines; an empty file should have none")]),
            (b"a", [(None, "no newline at end of file")]),
            (b"a\n\n", [(None, "more than one newline at end of file")]),
            (b"\na\n", [(1, "starts with a blank line")]),
            (
                b"a \nb\nc\t\nd\r\n",
                [
                    (1, "trailing whitespace"),
                    (3, "trailing whitespace"),
                    (4, "CRLF line ending"),
                ],
            ),
            (
                b"\na \n\n",
                [
                    (1, "starts with a blank line"),
                    (2, "trailing whitespace"),
                    (None, "more than one newline at end of file"),
                ],
            ),
            (
                b"a\r\nb\r\n",
                [
                    (1, "CRLF line ending"),
                    (2, "CRLF line ending"),
                ],
            ),
            (b"a\nb\r\nc\n", [(2, "CRLF line ending")]),
            (
                b"a \r\n",
                [
                    (1, "CRLF line ending"),
                    (1, "trailing whitespace"),
                ],
            ),
            (
                b"a\r\r\n",
                [
                    (1, "CRLF line ending"),
                    (1, "carriage return"),
                ],
            ),
            (b"a\rb\n", [(1, "carriage return")]),
            (
                b"a\rb",
                [
                    (1, "carriage return"),
                    (None, "no newline at end of file"),
                ],
            ),
            (
                b"a\r",
                [
                    (1, "carriage return"),
                    (None, "no newline at end of file"),
                ],
            ),
            (
                b"a \r",
                [
                    (1, "carriage return"),
                    (1, "trailing whitespace"),
                    (None, "no newline at end of file"),
                ],
            ),
            (
                b"\r",
                [
                    (1, "carriage return"),
                    (None, "no newline at end of file"),
                ],
            ),
            (
                b"\r\n",
                [
                    (1, "starts with a blank line"),
                    (1, "CRLF line ending"),
                ],
            ),
            (
                b"\r\na\r\n",
                [
                    (1, "starts with a blank line"),
                    (1, "CRLF line ending"),
                    (2, "CRLF line ending"),
                ],
            ),
            (
                b"a\r\n\r\n",
                [
                    (1, "CRLF line ending"),
                    (2, "CRLF line ending"),
                    (None, "more than one newline at end of file"),
                ],
            ),
            (
                b"a\n\r\n",
                [
                    (2, "CRLF line ending"),
                    (None, "more than one newline at end of file"),
                ],
            ),
            (
                b"a\r\n\n",
                [
                    (1, "CRLF line ending"),
                    (None, "more than one newline at end of file"),
                ],
            ),
        ]
        for data, expected in cases:
            with self.subTest(data):
                self.assertEqual(_problems(data), expected)

    def _run(self, files: dict[str, bytes], untracked: dict[str, bytes]) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            for name, data in (files | untracked).items():
                (path / name).write_bytes(data)
            subprocess.run(["git", "init", "-q"], cwd=path, check=True)
            subprocess.run(["git", "add", *files], cwd=path, check=True)
            stdout = io.StringIO()
            with contextlib.chdir(path), contextlib.redirect_stdout(stdout):
                code = whitespace_main()
        return code, stdout.getvalue()

    def test_clean_files_pass(self) -> None:
        code, stdout = self._run(
            {"empty.py": b"", "ok.md": b"# Title\n\ntext\n"},
            {"untracked.txt": b"bad \n\n"},
        )
        self.assertEqual(code, 0)
        self.assertIn("clean whitespace", stdout)

    @skipIf(sys.platform == "darwin", "macOS file systems only allow UTF-8 file names")
    def test_non_utf8_path(self) -> None:
        code, stdout = self._run_bytes_name(b"caf\xe9.txt", b"bad \n")
        self.assertEqual(code, 1)
        self.assertIn(":1: trailing whitespace", stdout)

    def _run_bytes_name(self, name: bytes, data: bytes) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / os.fsdecode(name)).write_bytes(data)
            subprocess.run(["git", "init", "-q"], cwd=path, check=True)
            subprocess.run(["git", "add", "-A"], cwd=path, check=True)
            stdout = io.StringIO()
            with contextlib.chdir(path), contextlib.redirect_stdout(stdout):
                code = whitespace_main()
        return code, stdout.getvalue()

    def test_problems_reported_and_binary_skipped(self) -> None:
        code, stdout = self._run(
            {
                "logo.svg": b"<svg/>",
                "notes.md": b"ok\nbad \n",
                "image.png": b"\x89PNG\x00\r\n\n",
                "blob.bin": bytes(range(1, 256)),
                "ctrl.bin": b"\x01\x02\x03",
            },
            {},
        )
        self.assertEqual(code, 1)
        self.assertIn("- logo.svg: no newline at end of file", stdout)
        self.assertIn("- notes.md:2: trailing whitespace", stdout)
        self.assertNotIn("image.png", stdout)
        self.assertNotIn("blob.bin", stdout)
        self.assertNotIn("ctrl.bin", stdout)

    def test_symlinks_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "ok.txt").write_bytes(b"ok\n")
            (path / "link.txt").symlink_to("ok.txt")
            subprocess.run(["git", "init", "-q"], cwd=path, check=True)
            subprocess.run(["git", "add", "ok.txt", "link.txt"], cwd=path, check=True)
            stdout = io.StringIO()
            with contextlib.chdir(path), contextlib.redirect_stdout(stdout):
                code = whitespace_main()
        self.assertEqual(code, 0)
        self.assertIn("clean whitespace", stdout.getvalue())

    def test_crlf_and_carriage_return_reported(self) -> None:
        code, stdout = self._run(
            {
                "crlf.txt": b"one\r\ntwo\r\n",
                "mixed.txt": b"one\ntwo\r\n",
                "lone_cr.txt": b"one\rtwo\n",
                "old_mac.txt": b"one\rtwo",
            },
            {},
        )
        self.assertEqual(code, 1)
        self.assertIn("- crlf.txt:1: CRLF line ending", stdout)
        self.assertIn("- crlf.txt:2: CRLF line ending", stdout)
        self.assertIn("- mixed.txt:2: CRLF line ending", stdout)
        self.assertIn("- lone_cr.txt:1: carriage return", stdout)
        self.assertIn("- old_mac.txt:1: carriage return", stdout)
        self.assertIn("- old_mac.txt: no newline at end of file", stdout)
        self.assertNotIn("trailing whitespace", stdout)
