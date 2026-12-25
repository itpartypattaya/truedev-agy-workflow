"""Unit and integration tests for TrueDev state machine and GIT_INDEX_FILE integrity."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_DIR / "scripts"))

import truedev_workflow as td  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(tmp: Path, with_gitignore: bool = True) -> Path:
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    if with_gitignore:
        (repo / ".gitignore").write_text(".truedev/\n", encoding="utf-8")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo


class TestStateMachine(unittest.TestCase):
    def test_init_requires_gitignore(self) -> None:
        with tempfile.TemporaryDirectory() as td_dir:
            repo = _init_git_repo(Path(td_dir), with_gitignore=False)
            with self.assertRaises(td.WorkflowError):
                td.cmd_init(repo, "project-init")

    def test_full_lifecycle_and_archive(self) -> None:
        with tempfile.TemporaryDirectory() as td_dir:
            repo = _init_git_repo(Path(td_dir))
            (repo / "docs" / "plan").mkdir(parents=True)
            slice_file = "docs/plan/slice-001-demo.md"
            (repo / slice_file).write_text("# Slice 1\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "add slice")

            st = td.cmd_init(repo, "lifecycle", slice_path=slice_file)
            self.assertEqual(st["step"], "CONTEXT_CHECK")

            st = td.cmd_finish(repo, "CONTEXT_CHECK")
            self.assertEqual(st["step"], "SCOPE")
            self.assertEqual(st["status"], "in_progress")
            st = td.cmd_gate(repo, "SCOPE")
            self.assertEqual(st["status"], "awaiting_approval")

            with self.assertRaises(td.WorkflowError):
                td.cmd_approve(repo, "SCOPE", user_confirmed=False)

            st = td.cmd_approve(repo, "SCOPE", user_confirmed=True)
            self.assertEqual(st["step"], "PLAN")

            os.environ["ANTIGRAVITY_CONVERSATION_ID"] = "conv-plan-1"
            try:
                st = td.cmd_finish(repo, "PLAN")
            finally:
                os.environ.pop("ANTIGRAVITY_CONVERSATION_ID", None)
            self.assertTrue(st["awaiting_compact"])
            self.assertEqual(st["plan_conversation_id"], "conv-plan-1")

            # Cannot skip COMPONENTS while compact checkpoint is open
            with self.assertRaises(td.WorkflowError):
                td.cmd_skip(repo, "COMPONENTS", "non-ui", user_confirmed=False)

            st = td.cmd_skip_compact(repo, user_confirmed=True)
            self.assertFalse(st["awaiting_compact"])

            st = td.cmd_skip(repo, "COMPONENTS", "non-ui", user_confirmed=False)
            self.assertEqual(st["step"], "IMPLEMENT")

            # Implement & test
            (repo / "app.py").write_text("print('ok')\n", encoding="utf-8")
            st = td.cmd_finish(repo, "IMPLEMENT")
            self.assertEqual(st["step"], "TEST")
            st = td.cmd_finish(repo, "TEST")
            self.assertEqual(st["step"], "VERIFY")
            st = td.cmd_gate(repo, "VERIFY")
            self.assertEqual(st["status"], "awaiting_approval")

            st = td.cmd_approve(repo, "VERIFY", user_confirmed=True)
            self.assertEqual(st["step"], "REVIEW")
            td.cmd_gate(repo, "REVIEW")
            st = td.cmd_approve(repo, "REVIEW", user_confirmed=True)
            self.assertEqual(st["step"], "DOCUMENT")
            st = td.cmd_finish(repo, "DOCUMENT")
            self.assertEqual(st["step"], "CLOSE")
            td.cmd_gate(repo, "CLOSE")

            res = td.cmd_approve(repo, "CLOSE", user_confirmed=True)
            self.assertTrue(res["completed"])
            self.assertTrue(Path(res["archived_to"]).is_file())
            self.assertFalse((repo / ".truedev" / "lifecycle.json").exists())

    def test_integrity_detects_cyrillic_file_and_head_change(self) -> None:
        with tempfile.TemporaryDirectory() as td_dir:
            repo = _init_git_repo(Path(td_dir))
            st = td.cmd_init(repo, "project-init")
            st = td.cmd_finish(repo, "INPUT_VALIDATION")
            self.assertEqual(st["step"], "PRD")
            td.cmd_gate(repo, "PRD")

            # Untracked file with spaces and Cyrillic created after gate opened
            (repo / "тест файл.txt").write_text("изменение", encoding="utf-8")
            with self.assertRaises(td.WorkflowError):
                td.cmd_approve(repo, "PRD", user_confirmed=True)

            # Explicit --accept-changes works
            st = td.cmd_approve(repo, "PRD", user_confirmed=True, accept_changes=True)
            self.assertEqual(st["step"], "ARCHITECTURE")
            td.cmd_gate(repo, "ARCHITECTURE")

            # New commit (HEAD change) also invalidates fingerprint
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "commit during gate")
            with self.assertRaises(td.WorkflowError):
                td.cmd_approve(repo, "ARCHITECTURE", user_confirmed=True)

    def test_inspect_blocks_path_escape(self) -> None:
        with tempfile.TemporaryDirectory() as td_dir:
            repo = _init_git_repo(Path(td_dir))
            (repo.parent / "outside.txt").write_text("outside\n", encoding="utf-8")
            with self.assertRaisesRegex(td.WorkflowError, "escapes"):
                td.cmd_inspect(repo, "file", "../outside.txt")
            out = td.cmd_inspect(repo, "file", "README.md")
            self.assertEqual(out["content"], "hello\n")

    def test_worktree_shares_active_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td_dir:
            tmp = Path(td_dir)
            repo = _init_git_repo(tmp)
            wt = tmp / "wt-branch"
            _git(repo, "worktree", "add", "-b", "feat/wt", str(wt))
            td.cmd_init(repo, "project-init")
            td.cmd_finish(repo, "INPUT_VALIDATION")
            td.cmd_gate(repo, "PRD")
            wfs = td.active_workflows(wt)
            self.assertEqual(len(wfs), 1)
            self.assertEqual((wfs[0][2]["step"], wfs[0][2]["status"]), ("PRD", "awaiting_approval"))


if __name__ == "__main__":
    unittest.main()
