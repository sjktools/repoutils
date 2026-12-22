import base64
import os
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import override
from unittest import TestCase, mock

from repoutils.checkout import git_env
from repoutils.commands import push_bundle
from repoutils.commands.push_bundle import denied_paths


class DeniedPathsTests(TestCase):
    def test_no_rules_allow_everything(self) -> None:
        self.assertEqual(denied_paths(["a", "b/c"], [], []), [])

    def test_allow_paths_alone_deny_every_other_path(self) -> None:
        changed = ["pyproject.toml", "uv.lock", "src/a.py", "uv.lock.bak"]
        self.assertEqual(denied_paths(changed, ["pyproject.toml", "uv.lock"], []), ["src/a.py", "uv.lock.bak"])

    def test_deny_paths_with_allowed_exceptions(self) -> None:
        changed = [".github/workflows/ci.yml", ".github/workflows/actions.lock", ".github/actions/x.yml", "a.py"]
        denied = denied_paths(changed, [".github/workflows/actions.lock"], [".github/workflows/"])
        self.assertEqual(denied, [".github/workflows/ci.yml"])

    def test_the_root_covers_every_path(self) -> None:
        for root in (".", "/", "./"):
            self.assertEqual(denied_paths(["a", "b/c"], ["b"], [root]), ["a"], root)

    def test_refuses_an_empty_rule(self) -> None:
        for allow, deny in (([""], []), ([], [""])):
            with self.assertRaises(push_bundle.Refused):
                denied_paths(["a"], allow, deny)

    def test_paths_are_normalized(self) -> None:
        self.assertEqual(denied_paths(["src/a", "b"], [], ["./src/"]), ["src/a"])

    def test_a_directory_covers_only_paths_under_it(self) -> None:
        self.assertEqual(denied_paths(["src", "src/a", "srcs/a"], [], ["src"]), ["src", "src/a"])


class PushBundleTests(TestCase):
    @override
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.remote = self.root / "remote.git"
        self.git(self.root, "init", "-q", "--bare", "-b", "main", str(self.remote))
        # The job that made the bundle, and the push job's checkout.
        self.maker = self.root / "maker"
        self.git(self.root, "clone", "-q", str(self.remote), str(self.maker))
        self.write("a.txt", "a\n")
        self.start = self.commit("start")
        self.git(self.maker, "push", "-q", "origin", "HEAD:refs/heads/main", "HEAD:refs/heads/topic")
        self.bundle = self.root / "fixes.bundle"
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        self.checkout = self.root / "checkout"
        self.git(self.root, "clone", "-q", str(self.remote), str(self.checkout))
        os.chdir(self.checkout)

    def git(self, directory: Path, *args: str, check: bool = True, input: str | None = None) -> str:
        git = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args]
        result = subprocess.run(
            git, cwd=directory, input=input, check=check, capture_output=True, text=True, env=git_env()
        )
        return result.stdout.strip()

    def write(self, path: str, content: str) -> None:
        (self.maker / path).parent.mkdir(parents=True, exist_ok=True)
        (self.maker / path).write_text(content)

    def commit(self, message: str) -> str:
        self.git(self.maker, "add", "-A")
        self.git(self.maker, "commit", "-qm", message)
        return self.git(self.maker, "rev-parse", "HEAD")

    def make_bundle(self, since: str | None = None) -> str:
        self.git(self.maker, "bundle", "create", "-q", str(self.bundle), f"{since or self.start}..HEAD")
        return self.git(self.maker, "rev-parse", "HEAD")

    def commit_and_bundle(self) -> str:
        self.commit("fix")
        return self.make_bundle()

    def branch_head(self, branch: str = "topic") -> str:
        return self.git(self.remote, "rev-parse", f"refs/heads/{branch}")

    def advance_main(self) -> str:
        """Commit b.txt on main and push it, leaving the maker on topic's start."""
        self.git(self.maker, "checkout", "-qb", "main-work")
        self.write("b.txt", "b\n")
        base = self.commit("on main")
        self.git(self.maker, "push", "-q", "origin", "HEAD:refs/heads/main")
        self.git(self.maker, "checkout", "-q", self.start)
        self.git(self.checkout, "fetch", "-q", "origin")
        return base

    def push(
        self,
        *,
        expected_head: str | None = None,
        single_commit: bool = False,
        clean_merge_of: str | None = None,
        allow_conflict_paths: Sequence[str] = (),
        allow_paths: Sequence[str] = (),
        deny_paths: Sequence[str] = (),
    ) -> int:
        return push_bundle.main(
            self.bundle,
            "topic",
            self.start,
            str(self.remote),
            "secret",
            expected_head=expected_head,
            single_commit=single_commit,
            clean_merge_of=clean_merge_of,
            allow_conflict_paths=allow_conflict_paths,
            allow_paths=allow_paths,
            deny_paths=deny_paths,
        )

    def test_pushes_commits_that_add_to_the_start(self) -> None:
        self.write("a.txt", "fixed\n")
        self.commit("one")
        self.write("c.txt", "c\n")
        head = self.make_bundle()
        with mock.patch("sys.stdout") as stdout:
            self.assertEqual(self.push(), 0)
        self.assertEqual(self.branch_head(), head)
        stdout.write.assert_any_call(f"Pushed {head} to topic.")

    def test_the_token_goes_in_an_extra_header_and_no_hooks_run(self) -> None:
        with mock.patch.object(push_bundle, "_git", return_value="") as git:
            push_bundle.push("h" * 40, "topic", "s" * 40, "https://github.com/o/r.git", "secret")
        args = git.call_args.args
        env = git.call_args.kwargs["env"]
        self.assertEqual(args[:2], ("-c", "core.hooksPath=/dev/null"))
        self.assertIn(f"--force-with-lease=refs/heads/topic:{'s' * 40}", args)
        self.assertFalse(any("secret" in arg for arg in args))
        credentials = base64.b64encode(b"x-access-token:secret").decode()
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "http.https://github.com/o/r.git.extraheader")
        self.assertEqual(env["GIT_CONFIG_VALUE_0"], f"AUTHORIZATION: basic {credentials}")

    def test_refuses_a_head_that_adds_nothing(self) -> None:
        self.git(self.maker, "commit", "-q", "--allow-empty", "-m", "x")
        self.git(self.maker, "reset", "-q", "--hard", self.start)
        self.git(self.maker, "bundle", "create", "-q", str(self.bundle), "HEAD")
        self.assertEqual(self.push(), 1)
        self.assertEqual(self.branch_head(), self.start)

    def test_refuses_a_head_that_doesnt_descend_from_the_start(self) -> None:
        self.git(self.maker, "checkout", "-q", "--orphan", "other")
        self.write("x.txt", "x\n")
        self.commit("unrelated")
        self.git(self.maker, "bundle", "create", "-q", str(self.bundle), "HEAD")
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(), 1)
        self.assertIn("doesn't add commits", "".join(c.args[0] for c in stderr.write.call_args_list))

    def test_refuses_an_unexpected_head(self) -> None:
        self.write("a.txt", "fixed\n")
        self.commit("one")
        self.make_bundle()
        self.assertEqual(self.push(expected_head=self.start), 1)
        self.assertEqual(self.branch_head(), self.start)

    def test_expected_head(self) -> None:
        self.write("a.txt", "fixed\n")
        head = self.commit("one")
        self.make_bundle()
        self.assertEqual(self.push(expected_head=head), 0)

    def test_single_commit(self) -> None:
        self.write("a.txt", "fixed\n")
        self.commit("one")
        self.make_bundle()
        self.assertEqual(self.push(single_commit=True), 0)

    def test_refuses_more_than_one_commit_with_single_commit(self) -> None:
        self.write("a.txt", "fixed\n")
        self.commit("one")
        self.write("a.txt", "fixed again\n")
        self.commit("two")
        self.make_bundle()
        self.assertEqual(self.push(single_commit=True), 1)

    def test_refuses_a_denied_path(self) -> None:
        self.write("pyproject.toml", "x\n")
        self.write("src/a.py", "x\n")
        self.commit_and_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(allow_paths=["pyproject.toml", "uv.lock"]), 1)
        self.assertIn("src/a.py", "".join(c.args[0] for c in stderr.write.call_args_list))
        self.assertEqual(self.branch_head(), self.start)

    def test_a_path_that_isnt_utf_8(self) -> None:
        # Into the index only, as macOS refuses such a file name.
        blob = self.git(self.maker, "hash-object", "-w", "--stdin", input="x\n")
        info = f"100644 {blob}\t".encode() + b"caf\xe9.txt\n"
        subprocess.run(["git", "update-index", "--index-info"], cwd=self.maker, input=info, check=True, env=git_env())
        self.git(self.maker, "commit", "-qm", "not UTF-8")
        self.make_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(allow_paths=["a.txt"]), 1)
        self.assertIn(os.fsdecode(b"caf\xe9.txt"), "".join(c.args[0] for c in stderr.write.call_args_list))

    def test_a_path_with_a_leading_space_isnt_the_path_without_it(self) -> None:
        self.write(" uv.lock", "x\n")
        self.commit_and_bundle()
        self.assertEqual(self.push(allow_paths=["uv.lock"]), 1)

    def test_the_lease_is_on_the_start_commit_not_its_name(self) -> None:
        self.write("a.txt", "fixed\n")
        head = self.commit_and_bundle()
        self.git(self.checkout, "tag", "start", self.start)
        with mock.patch.object(push_bundle, "push") as push:
            result = push_bundle.main(self.bundle, "topic", "start", str(self.remote), "secret")
        self.assertEqual(result, 0)
        push.assert_called_once_with(head, "topic", self.start, str(self.remote), "secret")

    def test_a_path_with_a_carriage_return_isnt_another_path(self) -> None:
        # Into the index only, as not every file system allows such a name.
        blob = self.git(self.maker, "hash-object", "-w", "--stdin", input="x\n")
        info = f"100644 {blob}\tuv.lock\r\n".encode()
        subprocess.run(["git", "update-index", "--index-info"], cwd=self.maker, input=info, check=True, env=git_env())
        self.git(self.maker, "commit", "-qm", "carriage return")
        self.make_bundle()
        self.assertEqual(self.push(allow_paths=["uv.lock\n"]), 1)

    def test_a_file_moved_out_of_a_denied_path_is_denied(self) -> None:
        self.git(self.maker, "mv", "a.txt", "b.txt")
        self.commit_and_bundle()
        self.assertEqual(self.push(allow_paths=["b.txt"]), 1)

    def test_refuses_a_push_once_the_branch_has_moved(self) -> None:
        self.write("a.txt", "fixed\n")
        self.commit_and_bundle()
        self.git(self.maker, "push", "-q", "--force", "origin", "HEAD:refs/heads/topic")
        self.git(self.maker, "commit", "-q", "--allow-empty", "-m", "later")
        later = self.git(self.maker, "rev-parse", "HEAD")
        self.git(self.maker, "push", "-q", "origin", "HEAD:refs/heads/topic")
        self.assertEqual(self.push(), 1)
        self.assertEqual(self.branch_head(), later)

    def test_refuses_a_bundle_it_cant_verify(self) -> None:
        self.bundle.write_text("not a bundle")
        self.assertEqual(self.push(), 1)

    def test_clean_merge_and_one_fix(self) -> None:
        self.advance_main()
        self.git(self.maker, "merge", "-q", "--no-ff", "--no-edit", "origin/main")
        self.write(".github/workflows/actions.lock", "lock\n")
        head = self.commit_and_bundle()
        self.assertEqual(
            self.push(
                clean_merge_of="origin/main",
                allow_paths=[".github/workflows/actions.lock"],
                deny_paths=[".github/workflows"],
            ),
            0,
        )
        self.assertEqual(self.branch_head(), head)

    def test_clean_merge_alone(self) -> None:
        self.write("t.txt", "topic\n")
        self.start = self.commit("topic work")
        self.git(self.maker, "push", "-q", "origin", "HEAD:refs/heads/topic")
        topic = self.start
        self.git(self.maker, "checkout", "-qb", "main-work", "origin/main")
        self.write("b.txt", "b\n")
        self.commit("on main")
        self.git(self.maker, "push", "-q", "origin", "HEAD:refs/heads/main")
        self.git(self.maker, "checkout", "-q", topic)
        self.git(self.checkout, "fetch", "-q", "origin")
        self.git(self.maker, "merge", "-q", "--no-edit", "main-work")
        self.make_bundle()
        # The merge brings in main's b.txt, which the path rules don't cover.
        self.assertEqual(self.push(clean_merge_of="origin/main", deny_paths=["b.txt"]), 0)

    def test_a_fast_forward_to_the_base_and_a_fix(self) -> None:
        self.advance_main()
        self.git(self.maker, "merge", "-q", "--ff-only", "origin/main")
        self.write("a.txt", "fixed\n")
        self.commit_and_bundle()
        self.assertEqual(self.push(clean_merge_of="origin/main", deny_paths=["b.txt"]), 0)

    def test_the_fix_commit_is_checked_against_the_path_rules(self) -> None:
        self.advance_main()
        self.git(self.maker, "merge", "-q", "--no-ff", "--no-edit", "origin/main")
        self.write(".github/workflows/ci.yml", "evil\n")
        self.commit_and_bundle()
        self.assertEqual(
            self.push(
                clean_merge_of="origin/main",
                allow_paths=[".github/workflows/actions.lock"],
                deny_paths=[".github/workflows"],
            ),
            1,
        )

    def test_refuses_a_merge_that_changes_more_than_the_merge(self) -> None:
        self.advance_main()
        self.git(self.maker, "merge", "-q", "--no-ff", "--no-commit", "origin/main")
        self.write("extra.txt", "x\n")
        self.git(self.maker, "add", "-A")
        self.git(self.maker, "commit", "-q", "--no-edit")
        self.make_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(clean_merge_of="origin/main"), 1)
        self.assertIn("isn't exactly what merging", "".join(c.args[0] for c in stderr.write.call_args_list))

    def test_refuses_a_merge_of_a_commit_not_on_the_base(self) -> None:
        self.git(self.maker, "checkout", "-qb", "side")
        self.write("s.txt", "s\n")
        self.commit("side")
        self.git(self.maker, "checkout", "-q", self.start)
        self.git(self.maker, "merge", "-q", "--no-ff", "--no-edit", "side")
        self.make_bundle()
        self.assertEqual(self.push(clean_merge_of="origin/main"), 1)

    def test_refuses_two_fix_commits_after_a_merge(self) -> None:
        self.advance_main()
        self.git(self.maker, "merge", "-q", "--no-ff", "--no-edit", "origin/main")
        self.write("a.txt", "one\n")
        self.commit("fix one")
        self.write("a.txt", "two\n")
        self.commit_and_bundle()
        self.assertEqual(self.push(clean_merge_of="origin/main"), 1)

    def test_refuses_a_merge_whose_merge_conflicts(self) -> None:
        self.git(self.maker, "checkout", "-qb", "main-work")
        self.write("a.txt", "main\n")
        self.commit("on main")
        self.git(self.maker, "push", "-q", "origin", "HEAD:refs/heads/main")
        self.git(self.maker, "checkout", "-q", self.start)
        self.git(self.checkout, "fetch", "-q", "origin")
        self.write("a.txt", "topic\n")
        self.commit("topic")
        topic_start = self.git(self.maker, "rev-parse", "HEAD")
        self.git(self.maker, "push", "-q", "--force", "origin", "HEAD:refs/heads/topic")
        self.git(self.checkout, "fetch", "-q", "origin")
        self.start = topic_start
        # Resolve the conflict by hand, as no clean merge could.
        self.git(self.maker, "merge", "-q", "main-work", check=False)
        self.write("a.txt", "resolved\n")
        self.git(self.maker, "add", "-A")
        self.git(self.maker, "commit", "-q", "--no-edit")
        self.make_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(clean_merge_of="origin/main"), 1)
        self.assertIn("conflicts", "".join(c.args[0] for c in stderr.write.call_args_list))

    def test_refuses_a_base_that_isnt_a_commit(self) -> None:
        self.write("a.txt", "fixed\n")
        self.commit_and_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(clean_merge_of="origin/nope"), 1)
        self.assertIn("origin/nope isn't a commit", "".join(c.args[0] for c in stderr.write.call_args_list))

    def diverge_conflict(self, main_files: dict[str, str], topic_files: dict[str, str]) -> None:
        """Create diverging commits on main and topic, updating self.start and fetching."""
        self.git(self.maker, "checkout", "-qb", "main-work")
        for path, content in main_files.items():
            self.write(path, content)
        self.commit("on main")
        self.git(self.maker, "push", "-q", "origin", "HEAD:refs/heads/main")
        self.git(self.maker, "checkout", "-q", self.start)
        for path, content in topic_files.items():
            self.write(path, content)
        self.start = self.commit("on topic")
        self.git(self.maker, "push", "-q", "--force", "origin", "HEAD:refs/heads/topic")
        self.git(self.checkout, "fetch", "-q", "origin")

    def test_allows_conflict_in_allowlisted_path_alone(self) -> None:
        self.diverge_conflict({"uv.lock": "main\n"}, {"uv.lock": "topic\n"})
        self.git(self.maker, "merge", "-q", "main-work", check=False)
        self.write("uv.lock", "resolved\n")
        self.git(self.maker, "add", "uv.lock")
        self.git(self.maker, "commit", "-q", "--no-edit")
        head = self.make_bundle()
        self.assertEqual(
            self.push(clean_merge_of="origin/main", allow_conflict_paths=["uv.lock"]),
            0,
        )
        self.assertEqual(self.branch_head(), head)

    def test_allows_conflict_in_allowlisted_paths_and_fix_commit(self) -> None:
        self.diverge_conflict(
            {"uv.lock": "main\n", ".github/workflows/actions.lock": "main\n"},
            {"uv.lock": "topic\n", ".github/workflows/actions.lock": "topic\n"},
        )
        self.git(self.maker, "merge", "-q", "main-work", check=False)
        self.write("uv.lock", "resolved-uv\n")
        self.write(".github/workflows/actions.lock", "main\n")
        self.git(self.maker, "add", "-A")
        self.git(self.maker, "commit", "-q", "--no-edit")
        self.write(".github/workflows/actions.lock", "regenerated\n")
        head = self.commit_and_bundle()
        self.assertEqual(
            self.push(
                clean_merge_of="origin/main",
                allow_conflict_paths=["uv.lock", ".github/workflows/actions.lock"],
                allow_paths=[".github/workflows/actions.lock"],
                deny_paths=[".github/workflows"],
            ),
            0,
        )
        self.assertEqual(self.branch_head(), head)

    def test_refuses_conflict_in_disallowed_path_alongside_allowlisted(self) -> None:
        self.diverge_conflict(
            {"uv.lock": "main\n", "a.txt": "main\n"},
            {"uv.lock": "topic\n", "a.txt": "topic\n"},
        )
        self.git(self.maker, "merge", "-q", "main-work", check=False)
        self.write("uv.lock", "resolved\n")
        self.write("a.txt", "resolved\n")
        self.git(self.maker, "add", "-A")
        self.git(self.maker, "commit", "-q", "--no-edit")
        self.make_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(clean_merge_of="origin/main", allow_conflict_paths=["uv.lock"]), 1)
        self.assertIn("a.txt", "".join(c.args[0] for c in stderr.write.call_args_list))

    def test_refuses_merge_that_changes_unconflicted_path_when_conflict_allowed(self) -> None:
        self.diverge_conflict({"uv.lock": "main\n"}, {"uv.lock": "topic\n"})
        self.git(self.maker, "merge", "-q", "main-work", check=False)
        self.write("uv.lock", "resolved\n")
        self.write(".github/workflows/actions.lock", "smuggled\n")
        self.git(self.maker, "add", "-A")
        self.git(self.maker, "commit", "-q", "--no-edit")
        self.make_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(
                self.push(
                    clean_merge_of="origin/main",
                    allow_conflict_paths=["uv.lock", ".github/workflows/actions.lock"],
                ),
                1,
            )
        self.assertIn(".github/workflows/actions.lock", "".join(c.args[0] for c in stderr.write.call_args_list))

    def test_refuses_clean_merge_that_alters_allowlisted_path(self) -> None:
        self.advance_main()
        self.git(self.maker, "merge", "-q", "--no-ff", "--no-commit", "origin/main")
        self.write("uv.lock", "tampered\n")
        self.git(self.maker, "add", "-A")
        self.git(self.maker, "commit", "-q", "--no-edit")
        self.make_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(clean_merge_of="origin/main", allow_conflict_paths=["uv.lock"]), 1)
        self.assertIn("isn't exactly what merging", "".join(c.args[0] for c in stderr.write.call_args_list))

    def test_refuses_file_directory_conflict_under_allowlisted_path(self) -> None:
        self.diverge_conflict({"uv.lock": "main\n"}, {"uv.lock/evil": "evil\n"})
        self.git(self.maker, "merge", "-q", "main-work", check=False)
        self.git(self.maker, "rm", "-qf", "uv.lock", check=False)
        self.write("uv.lock/evil", "evil\n")
        self.git(self.maker, "add", "-A")
        self.git(self.maker, "commit", "-q", "--no-edit")
        self.make_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(clean_merge_of="origin/main", allow_conflict_paths=["uv.lock"]), 1)
        self.assertIn("conflicts in paths it may not resolve", "".join(c.args[0] for c in stderr.write.call_args_list))

    def test_allow_conflict_path_uses_exact_match_not_directory_prefix(self) -> None:
        self.diverge_conflict({"uv.lock/evil": "main\n"}, {"uv.lock/evil": "topic\n"})
        self.git(self.maker, "merge", "-q", "main-work", check=False)
        self.write("uv.lock/evil", "resolved\n")
        self.git(self.maker, "add", "-A")
        self.git(self.maker, "commit", "-q", "--no-edit")
        self.make_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(clean_merge_of="origin/main", allow_conflict_paths=["uv.lock"]), 1)
        self.assertIn("uv.lock/evil", "".join(c.args[0] for c in stderr.write.call_args_list))

    def test_refuses_allow_conflict_path_without_clean_merge_of(self) -> None:
        self.write("a.txt", "fixed\n")
        self.commit_and_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(allow_conflict_paths=["uv.lock"]), 1)
        self.assertIn("--clean-merge-of", "".join(c.args[0] for c in stderr.write.call_args_list))

    def test_refuses_empty_allow_conflict_path(self) -> None:
        self.advance_main()
        self.git(self.maker, "merge", "-q", "--no-ff", "--no-edit", "origin/main")
        self.make_bundle()
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(self.push(clean_merge_of="origin/main", allow_conflict_paths=[""]), 1)
        self.assertIn("empty", "".join(c.args[0] for c in stderr.write.call_args_list))


class RunTests(TestCase):
    def test_needs_a_token(self) -> None:
        with mock.patch.dict("os.environ", {"GITHUB_REPOSITORY": "o/r"}, clear=True):
            self.assertEqual(push_bundle.run(["b", "--branch", "x", "--start", "s"]), 1)

    def test_needs_a_repository(self) -> None:
        with mock.patch.dict("os.environ", {"GITHUB_TOKEN": "t"}, clear=True), self.assertRaises(SystemExit) as raised:
            push_bundle.run(["b", "--branch", "x", "--start", "s"])
        self.assertEqual(raised.exception.code, 2)

    def test_allow_conflict_path_requires_clean_merge_of(self) -> None:
        environ = {"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "o/r"}
        with mock.patch.dict("os.environ", environ, clear=True), self.assertRaises(SystemExit) as raised:
            push_bundle.run(["b", "--branch", "x", "--start", "s", "--allow-conflict-path", "uv.lock"])
        self.assertEqual(raised.exception.code, 2)

    def test_allow_autofix_conflicts_requires_clean_merge_of(self) -> None:
        environ = {"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "o/r"}
        with mock.patch.dict("os.environ", environ, clear=True), self.assertRaises(SystemExit) as raised:
            push_bundle.run(["b", "--branch", "x", "--start", "s", "--allow-autofix-conflicts"])
        self.assertEqual(raised.exception.code, 2)

    def test_allow_autofix_conflicts_adds_autofix_merge_paths(self) -> None:
        environ = {"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "o/r"}
        with (
            mock.patch.dict("os.environ", environ, clear=True),
            mock.patch.object(push_bundle, "main", return_value=0) as main,
        ):
            argv = ["b", "--branch", "x", "--start", "s", "--clean-merge-of", "origin/main"]
            self.assertEqual(push_bundle.run([*argv, "--allow-conflict-path", "other", "--allow-autofix-conflicts"]), 0)
        self.assertEqual(
            main.call_args.kwargs["allow_conflict_paths"],
            ["other", "pyproject.toml", "uv.lock", ".github/workflows/actions.lock"],
        )

    def test_passes_its_options_on(self) -> None:
        environ = {"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "o/r", "GITHUB_SERVER_URL": "https://example.com"}
        with (
            mock.patch.dict("os.environ", environ, clear=True),
            mock.patch.object(push_bundle, "main", return_value=0) as main,
        ):
            argv = [
                "b",
                "--branch",
                "x",
                "--start",
                "s",
                "--single-commit",
                "--allow-path",
                "uv.lock",
                "--allow-conflict-path",
                "uv.lock",
            ]
            self.assertEqual(push_bundle.run([*argv, "--clean-merge-of", "origin/main", "--deny-path", "d"]), 0)
        main.assert_called_once_with(
            Path("b"),
            "x",
            "s",
            "https://example.com/o/r.git",
            "t",
            expected_head=None,
            single_commit=True,
            clean_merge_of="origin/main",
            allow_conflict_paths=["uv.lock"],
            allow_paths=["uv.lock"],
            deny_paths=["d"],
        )
