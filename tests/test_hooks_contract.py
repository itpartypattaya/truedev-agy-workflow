"""Contract and security bypass tests for Antigravity hooks via cmd.exe."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
HOOKS_JSON = json.loads((PLUGIN_DIR / "hooks.json").read_text(encoding="utf-8"))

import sys

sys.path.insert(0, str(PLUGIN_DIR / "scripts"))
import truedev_workflow as td  # noqa: E402


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)


def _init_repo(tmp: Path, name: str = "repo") -> Path:
    repo = tmp / name
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "t@e.com")
    _git(repo, "config", "user.name", "T")
    (repo / ".gitignore").write_text(".truedev/\n", encoding="utf-8")
    (repo / "a.txt").write_text("1\n", encoding="utf-8")
    (repo / "docs" / "plan").mkdir(parents=True)
    (repo / "docs" / "plan" / "slice-001.md").write_text("# Slice 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo


def _run_hook_cmd(command: str, payload: str) -> subprocess.CompletedProcess[str]:
    if os.name == "nt":
        shell_cmd = ["cmd.exe", "/d", "/c", command]
    else:
        shell_cmd = ["sh", "-c", command]
    return subprocess.run(
        shell_cmd,
        cwd=str(PLUGIN_DIR),
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )


class TestHooksContract(unittest.TestCase):
    def test_antigravity_calls_the_hook_for_every_tool_that_changes_something(self) -> None:
        matcher = HOOKS_JSON["truedev-agy-workflow"]["PreToolUse"][0]["matcher"]
        # Names seen in Antigravity transcripts and in the payloads of live runs.
        for name in (
            "run_command", "write_file", "edit_file", "write_to_file", "replace_file_content",
            "multi_replace_file_content", "invoke_subagent", "define_subagent", "run_workflow", "send_message",
            "manage_task", "schedule", "generate_image", "call_mcp_tool", "mcp_holographic_memory_add", "browser_click",
        ):
            self.assertRegex(name, re.compile(matcher))
        self.assertNotRegex("read_file", re.compile(matcher))

    def test_pre_tool_fail_closed_with_exit_zero_on_bad_json(self) -> None:
        cmd = HOOKS_JSON["truedev-agy-workflow"]["PreToolUse"][0]["hooks"][0]["command"]
        proc = _run_hook_cmd(cmd, "{not valid json")
        self.assertEqual(proc.returncode, 0)
        resp = json.loads(proc.stdout)
        self.assertEqual(resp["decision"], "deny")

    def test_pre_tool_blocks_all_bypass_vectors_on_gate_and_allows_safe(self) -> None:
        cmd = HOOKS_JSON["truedev-agy-workflow"]["PreToolUse"][0]["hooks"][0]["command"]
        with tempfile.TemporaryDirectory() as td_dir:
            tmp = Path(td_dir)
            repo = _init_repo(tmp)
            clean_dir = tmp / "clean"
            clean_dir.mkdir()
            td.cmd_init(repo, "project-init")
            td.cmd_finish(repo, "INPUT_VALIDATION")
            td.cmd_gate(repo, "PRD")

            blocked_calls = [
                {"name": "edit_file", "args": {"Path": str(repo / "a.txt")}},
                {"name": "write_file", "args": {"Path": str(repo / "b.txt")}},
                {"name": "mcp_holographic_memory_add", "args": {"text": "x"}},
                {"name": "send_message", "args": {"Recipient": "id", "Message": "hi"}},
                {"name": "post_message", "args": {"message": "hi"}},
                {"name": "manage_task", "args": {"Action": "send_input", "TaskId": "1", "Input": "x"}},
                {"name": "schedule", "args": {"DurationSeconds": 10, "Prompt": "x"}},
                {"name": "generate_image", "args": {"Prompt": "x"}},
                {"name": "browser_click", "args": {}},
                {"name": "run_command", "args": {"CommandLine": "git status"}},
                {"name": "run_command", "args": {"CommandLine": "python scripts/truedev_workflow.py status; rm a.txt"}},
                {"name": "run_command", "args": {"CommandLine": "python -c \"print(1)\""}},
            ]
            for tc in blocked_calls:
                payload = json.dumps({"cwd": str(repo), "workspacePaths": [str(repo)], "toolCall": tc})
                proc = _run_hook_cmd(cmd, payload)
                self.assertEqual(proc.returncode, 0, msg=f"bad rc for {tc}")
                resp = json.loads(proc.stdout)
                self.assertEqual(resp["decision"], "deny", msg=f"expected deny for {tc}, got {resp}")

            # Cross-repo bypass: cwd is clean, target Path is inside gated repo
            cross_payload = json.dumps(
                {
                    "cwd": str(clean_dir),
                    "workspacePaths": [str(clean_dir)],
                    "toolCall": {"name": "edit_file", "args": {"Path": str(repo / "a.txt")}},
                }
            )
            self.assertEqual(json.loads(_run_hook_cmd(cmd, cross_payload).stdout)["decision"], "deny")

            # Safe tools allowed
            for tc in [
                {"name": "read_file", "args": {"Path": str(repo / "a.txt")}},
                {"name": "manage_task", "args": {"Action": "list"}},
                {"name": "run_command", "args": {"CommandLine": f'python "{PLUGIN_DIR / "scripts" / "truedev_workflow.py"}" status'}},
            ]:
                payload = json.dumps({"cwd": str(repo), "toolCall": tc})
                self.assertEqual(json.loads(_run_hook_cmd(cmd, payload).stdout)["decision"], "allow")

            # User-confirmed command prompts via force_ask
            ask_payload = json.dumps(
                {
                    "cwd": str(repo),
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": f'python "{PLUGIN_DIR / "scripts" / "truedev_workflow.py"}" approve --step PRD --user-confirmed'},
                    },
                }
            )
            self.assertEqual(json.loads(_run_hook_cmd(cmd, ask_payload).stdout)["decision"], "force_ask")

    def test_unconditional_state_and_plugin_protection_without_open_gate(self) -> None:
        cmd = HOOKS_JSON["truedev-agy-workflow"]["PreToolUse"][0]["hooks"][0]["command"]
        with tempfile.TemporaryDirectory() as td_dir:
            repo = _init_repo(Path(td_dir))
            td.cmd_init(repo, "project-init")  # INPUT_VALIDATION is in_progress (NO gate open)

            for protected in [
                str(repo / ".truedev" / "project-init.json"),
                str(PLUGIN_DIR / "scripts" / "truedev_workflow.py"),
                str(Path.home() / ".gemini" / "config" / "hooks.json"),
            ]:
                payload = json.dumps(
                    {"cwd": str(repo), "toolCall": {"name": "edit_file", "args": {"Path": protected}}}
                )
                resp = json.loads(_run_hook_cmd(cmd, payload).stdout)
                self.assertEqual(resp["decision"], "deny", msg=f"expected deny for {protected}")

    def test_stop_and_session_start_compact_subagent_guard(self) -> None:
        stop_cmd = HOOKS_JSON["truedev-agy-workflow"]["Stop"][0]["command"]
        start_cmd = HOOKS_JSON["truedev-agy-workflow"]["SessionStart"][0]["command"]
        with tempfile.TemporaryDirectory() as td_dir:
            repo = _init_repo(Path(td_dir))
            td.cmd_init(repo, "lifecycle", slice_path="docs/plan/slice-001.md")
            td.cmd_finish(repo, "CONTEXT_CHECK")
            td.cmd_gate(repo, "SCOPE")
            td.cmd_approve(repo, "SCOPE", user_confirmed=True)
            os.environ["ANTIGRAVITY_CONVERSATION_ID"] = "plan-conv"
            try:
                td.cmd_finish(repo, "PLAN")
            finally:
                os.environ.pop("ANTIGRAVITY_CONVERSATION_ID", None)

            # Subagent SessionStart must NOT release awaiting_compact. Antigravity marks a subagent by a
            # rootConversationId that differs from its own conversationId (seen in agy 1.6.4).
            subagent_start = json.dumps(
                {
                    "cwd": str(repo),
                    "conversationId": "sub-conv",
                    "rootConversationId": "plan-conv",
                    "lastUserInput": "do something",
                }
            )
            proc = _run_hook_cmd(start_cmd, subagent_start)
            self.assertEqual(proc.returncode, 0)
            self.assertTrue(td.read_json(repo / ".truedev" / "lifecycle.json")["awaiting_compact"])

            # Genuine new user session DOES release awaiting_compact
            new_user_start = json.dumps(
                {
                    "cwd": str(repo),
                    "conversationId": "impl-conv",
                    "rootConversationId": "impl-conv",
                    "lastUserInput": "continue slice",
                }
            )
            proc = _run_hook_cmd(start_cmd, new_user_start)
            self.assertEqual(proc.returncode, 0)
            self.assertIn("injectSteps", json.loads(proc.stdout))
            self.assertFalse(td.read_json(repo / ".truedev" / "lifecycle.json")["awaiting_compact"])

            # On another branch Stop speaks once; it stays silent when its own reminder is being handled,
            # and when the turn did not end by itself.
            _git(repo, "switch", "-c", "elsewhere")
            for active, reason, speaks in (
                (False, "NO_TOOL_CALL", True), (True, "NO_TOOL_CALL", False), (False, "USER_CANCELED", False),
            ):
                stop_payload = json.dumps({"cwd": str(repo), "continuationActive": active, "terminationReason": reason})
                proc = _run_hook_cmd(stop_cmd, stop_payload)
                self.assertEqual(proc.returncode, 0)
                self.assertEqual("decision" in json.loads(proc.stdout), speaks, msg=f"{active} {reason}")


if __name__ == "__main__":
    unittest.main()
