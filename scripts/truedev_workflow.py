#!/usr/bin/env python3
"""TrueDev Workflow runner and Antigravity lifecycle hooks (stdlib only)."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterator

STATE_DIR_NAME = ".truedev"
PROJECT_CONFIG_FILE = "truedev.project.json"
WORKFLOW_FILES = {
    "project-init": "project-init.json",
    "lifecycle": "lifecycle.json",
}

PROJECT_INIT_STEPS = (
    "INPUT_VALIDATION",
    "PRD",
    "ARCHITECTURE",
    "PLANNING",
    "DECOMPOSITION",
    "FINALIZE",
)
PROJECT_INIT_GATES = {"PRD", "ARCHITECTURE", "PLANNING", "DECOMPOSITION", "FINALIZE"}

LIFECYCLE_STEPS = (
    "CONTEXT_CHECK",
    "SCOPE",
    "PLAN",
    "COMPONENTS",
    "IMPLEMENT",
    "TEST",
    "VERIFY",
    "REVIEW",
    "DOCUMENT",
    "CLOSE",
)
LIFECYCLE_GATES = {"SCOPE", "COMPONENTS", "VERIFY", "REVIEW", "CLOSE"}

READ_ONLY_TOOLS = {
    "read_file",
    "search_web",
    "list_resources",
    "read_resource",
    "list_plugin_accounts",
    "update_focus",
    "update_steps",
    "ask_question",
}

SHELL_META_RE = re.compile(r"[;|&><`$%^{}\r\n]")
ALLOWED_RUNNER_RE = re.compile(
    r"^\s*(?:py\s+-3(?:\.\d+)?|python(?:\.exe)?)\s+"
    r"(?:\"[^\"]*truedev_workflow\.py\"|[^\s\"']*truedev_workflow\.py)"
    r"(?:\s+.*)?$",
    re.IGNORECASE,
)
USER_CONFIRMED_SUBCMDS = {"approve", "skip-compact", "abandon", "recover"}


class WorkflowError(Exception):
    """Domain error in workflow state or transition."""


def _configure_stdio() -> None:
    """Ensure UTF-8 stdio on Windows regardless of console codepage."""
    for stream_name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            with contextlib.suppress(Exception):
                stream.reconfigure(encoding="utf-8", errors="replace")


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _plugin_root() -> Path:
    env_root = os.environ.get("PLUGIN_ROOT", "").strip()
    if env_root:
        return Path(env_root).resolve()
    return Path(__file__).resolve().parent.parent


def _is_reparse_point(path: Path) -> bool:
    """Detect symlinks and Windows NTFS junctions/reparse points."""
    if not path.exists() and not path.is_symlink():
        return False
    if path.is_symlink():
        return True
    try:
        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except OSError:
        return False


def _run_git(
    repo_root: Path,
    args: list[str],
    env_extra: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run git safely with hooks/external-diff/fsmonitor disabled."""
    cmd = [
        "git",
        "-C",
        str(repo_root),
        "-c",
        "core.fsmonitor=false",
        "-c",
        "diff.external=",
        "-c",
        "core.quotePath=false",
        *args,
    ]
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=15,
    )
    if check and proc.returncode != 0:
        raise WorkflowError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc


def find_repo_root(start: Path | str | None = None) -> Path | None:
    """Walk upwards from start to locate the git root or .truedev directory."""
    cur = Path(start) if start else Path.cwd()
    try:
        cur = cur.resolve()
    except OSError:
        return None
    if cur.is_file():
        cur = cur.parent
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists() or (candidate / STATE_DIR_NAME).is_dir():
            return candidate
    return None


def related_roots(repo_root: Path) -> list[Path]:
    """Return repo_root plus any linked git worktrees (to prevent worktree gate bypass)."""
    roots = [repo_root]
    if not (repo_root / ".git").exists():
        return roots
    proc = _run_git(repo_root, ["worktree", "list", "--porcelain"], check=False)
    if proc.returncode != 0:
        return roots
    for line in proc.stdout.splitlines():
        if line.startswith("worktree "):
            wt = Path(line[9:].strip())
            if wt.exists() and wt not in roots:
                roots.append(wt)
    return roots


def _state_dir(repo_root: Path) -> Path:
    return repo_root / STATE_DIR_NAME


def _ensure_safe_state_dir(repo_root: Path) -> Path:
    sdir = _state_dir(repo_root)
    if _is_reparse_point(sdir):
        raise WorkflowError(f"{sdir} is a symlink/junction, refusing to use it")
    sdir.mkdir(parents=True, exist_ok=True)
    return sdir


@contextlib.contextmanager
def workflow_lock(repo_root: Path) -> Iterator[None]:
    """Acquire an exclusive lock on .truedev/.lock."""
    sdir = _ensure_safe_state_dir(repo_root)
    lock_path = sdir / ".lock"
    with open(lock_path, "a+", encoding="utf-8") as fh:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Atomically write JSON via temp file in same directory + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise WorkflowError(f"failed to read {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise WorkflowError(f"invalid JSON object in {path.name}")
    return data


def active_workflows(repo_root: Path) -> list[tuple[str, Path, dict[str, Any]]]:
    """Return active (workflow_name, path, state_dict) across repo_root and related worktrees."""
    found: list[tuple[str, Path, dict[str, Any]]] = []
    seen_paths: set[Path] = set()
    for root in related_roots(repo_root):
        sdir = _state_dir(root)
        if not sdir.is_dir():
            continue
        if _is_reparse_point(sdir):
            raise WorkflowError(f"{sdir} is a symlink/junction")
        for wf_name, fname in WORKFLOW_FILES.items():
            fpath = sdir / fname
            if fpath.is_file():
                resolved = fpath.resolve()
                if resolved not in seen_paths:
                    seen_paths.add(resolved)
                    found.append((wf_name, fpath, read_json(fpath)))
    return found


def get_current_branch(repo_root: Path) -> str:
    if not (repo_root / ".git").exists():
        return "NO_GIT"
    proc = _run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], check=False)
    if proc.returncode != 0:
        return "UNBORN"
    return proc.stdout.strip() or "HEAD"


def get_head_sha(repo_root: Path) -> str:
    if not (repo_root / ".git").exists():
        return "NO_GIT"
    proc = _run_git(repo_root, ["rev-parse", "HEAD"], check=False)
    if proc.returncode != 0:
        return "UNBORN"
    return proc.stdout.strip()


def require_state_ignored(repo_root: Path) -> None:
    if not (repo_root / ".git").exists():
        return
    proc = _run_git(repo_root, ["check-ignore", "-q", f"{STATE_DIR_NAME}/"], check=False)
    if proc.returncode != 0:
        raise WorkflowError(
            f"'{STATE_DIR_NAME}/' is not ignored by git. Add '{STATE_DIR_NAME}/' to .gitignore first."
        )


def compute_tree_fingerprint(repo_root: Path) -> dict[str, str]:
    """Compute tamper-resistant snapshot using temp GIT_INDEX_FILE + write-tree + head_sha."""
    if not (repo_root / ".git").exists():
        raise WorkflowError("integrity check requires a git repository")
    head_sha = get_head_sha(repo_root)
    git_dir_proc = _run_git(repo_root, ["rev-parse", "--git-path", "index"])
    real_index = Path(git_dir_proc.stdout.strip())
    if not real_index.is_absolute():
        real_index = (repo_root / real_index).resolve()

    fd, tmp_index_name = tempfile.mkstemp(prefix="truedev_idx_", suffix=".idx")
    os.close(fd)
    tmp_index = Path(tmp_index_name)
    try:
        if real_index.is_file():
            shutil.copy2(real_index, tmp_index)
        else:
            tmp_index.unlink(missing_ok=True)
        env = {"GIT_INDEX_FILE": str(tmp_index)}
        _run_git(
            repo_root,
            ["update-index", "--no-assume-unchanged", "--no-skip-worktree", "--", "."],
            env_extra=env,
            check=False,
        )
        _run_git(repo_root, ["add", "-A", "--", "."], env_extra=env)
        tree_proc = _run_git(repo_root, ["write-tree"], env_extra=env)
        return {"head_sha": head_sha, "tree_sha": tree_proc.stdout.strip()}
    finally:
        tmp_index.unlink(missing_ok=True)


def _steps_and_gates(workflow: str) -> tuple[tuple[str, ...], set[str]]:
    if workflow == "project-init":
        return PROJECT_INIT_STEPS, PROJECT_INIT_GATES
    if workflow == "lifecycle":
        return LIFECYCLE_STEPS, LIFECYCLE_GATES
    raise WorkflowError(f"unknown workflow: {workflow}")


def _archive_state(repo_root: Path, state_path: Path, state: dict[str, Any]) -> Path:
    archive_dir = _ensure_safe_state_dir(repo_root) / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest = archive_dir / f"{ts}-{state_path.name}"
    atomic_write_json(dest, state)
    state_path.unlink(missing_ok=True)
    return dest


# ---------------------------------------------------------------------------
# Workflow CLI Commands
# ---------------------------------------------------------------------------


def cmd_detect(repo_root: Path) -> dict[str, Any]:
    """Inspect repository stack, package managers, and test configs without hardcoding."""
    files = {
        "pyproject.toml": (repo_root / "pyproject.toml").is_file(),
        "package.json": (repo_root / "package.json").is_file(),
        "Cargo.toml": (repo_root / "Cargo.toml").is_file(),
        "go.mod": (repo_root / "go.mod").is_file(),
        "Makefile": (repo_root / "Makefile").is_file(),
    }
    scripts: dict[str, str] = {}
    if files["package.json"]:
        with contextlib.suppress(Exception):
            pkg = read_json(repo_root / "package.json")
            if isinstance(pkg.get("scripts"), dict):
                scripts = {str(k): str(v) for k, v in pkg["scripts"].items()}
    return {
        "repo_root": str(repo_root),
        "branch": get_current_branch(repo_root),
        "head_sha": get_head_sha(repo_root),
        "markers": {k: v for k, v in files.items() if v},
        "npm_scripts": scripts,
        "has_state_dir": _state_dir(repo_root).is_dir(),
    }


def cmd_init(
    repo_root: Path,
    workflow: str,
    slice_path: str | None = None,
) -> dict[str, Any]:
    require_state_ignored(repo_root)
    steps, gates = _steps_and_gates(workflow)
    if workflow == "lifecycle" and not slice_path:
        raise WorkflowError("lifecycle workflow requires --slice <path>")
    with workflow_lock(repo_root):
        sdir = _ensure_safe_state_dir(repo_root)
        target = sdir / WORKFLOW_FILES[workflow]
        if target.exists():
            raise WorkflowError(f"{workflow} is already active at {target}")
        first_step = steps[0]
        state: dict[str, Any] = {
            "workflow": workflow,
            "step": first_step,
            "status": "awaiting_approval" if first_step in gates else "in_progress",
            "branch": get_current_branch(repo_root),
            "head_sha": get_head_sha(repo_root),
            "slice": slice_path or "",
            "awaiting_compact": False,
            "plan_conversation_id": "",
            "integrity": compute_tree_fingerprint(repo_root) if first_step in gates else None,
            "history": [{"at": _utc_now(), "event": "init", "step": first_step}],
        }
        atomic_write_json(target, state)
        return state


def cmd_status(repo_root: Path) -> dict[str, Any]:
    wfs = active_workflows(repo_root)
    if not wfs:
        return {"active": False, "enforcement": "antigravity-hooks", "repo_root": str(repo_root)}
    items = []
    for wf_name, fpath, state in wfs:
        cur_branch = get_current_branch(repo_root)
        branch_ok = state.get("branch") == cur_branch
        integrity_ok = True
        if state.get("status") == "awaiting_approval" and isinstance(state.get("integrity"), dict):
            with contextlib.suppress(Exception):
                integrity_ok = compute_tree_fingerprint(repo_root) == state["integrity"]
        items.append(
            {
                "workflow": wf_name,
                "path": str(fpath),
                "step": state.get("step"),
                "status": state.get("status"),
                "awaiting_compact": bool(state.get("awaiting_compact")),
                "slice": state.get("slice"),
                "branch_ok": branch_ok,
                "integrity_ok": integrity_ok,
            }
        )
    return {"active": True, "enforcement": "antigravity-hooks", "workflows": items}


def cmd_inspect(repo_root: Path, sub: str, target: str | None = None) -> dict[str, Any]:
    if sub == "git-status":
        proc = _run_git(repo_root, ["status", "--porcelain=v1", "--untracked-files=all"])
        return {"stdout": proc.stdout}
    if sub == "git-diff":
        proc = _run_git(repo_root, ["diff", "--no-ext-diff"])
        return {"stdout": proc.stdout}
    if sub == "file":
        if not target:
            raise WorkflowError("inspect file requires a path")
        resolved = (repo_root / target).resolve()
        root_resolved = repo_root.resolve()
        if resolved != root_resolved and root_resolved not in resolved.parents:
            raise WorkflowError("inspect file path escapes repository root")
        if not resolved.is_file():
            raise WorkflowError(f"file not found: {target}")
        return {"path": str(resolved), "content": resolved.read_text(encoding="utf-8", errors="replace")}
    raise WorkflowError(f"unknown inspect subcommand: {sub}")


def _get_single_workflow(repo_root: Path, workflow: str | None) -> tuple[Path, dict[str, Any]]:
    wfs = active_workflows(repo_root)
    if not wfs:
        raise WorkflowError("no active workflow")
    if workflow:
        for wf_name, fpath, state in wfs:
            if wf_name == workflow:
                return fpath, state
        raise WorkflowError(f"workflow '{workflow}' is not active")
    if len(wfs) > 1:
        raise WorkflowError("multiple active workflows; specify --workflow")
    return wfs[0][1], wfs[0][2]


def _check_not_blocked_by_compact(state: dict[str, Any]) -> None:
    if state.get("awaiting_compact"):
        raise WorkflowError(
            "compact checkpoint is open after PLAN; open a new session or run "
            "'skip-compact --user-confirmed' after /compact"
        )


def cmd_finish(repo_root: Path, step: str, workflow: str | None = None) -> dict[str, Any]:
    with workflow_lock(repo_root):
        fpath, state = _get_single_workflow(repo_root, workflow)
        _check_not_blocked_by_compact(state)
        if state.get("step") != step:
            raise WorkflowError(f"expected step {state.get('step')}, got {step}")
        if state.get("status") == "awaiting_approval":
            raise WorkflowError(f"step {step} is awaiting user approval; cannot finish directly")
        steps, gates = _steps_and_gates(state["workflow"])
        idx = steps.index(step)
        if idx + 1 >= len(steps):
            raise WorkflowError(f"step {step} is final; use approve --user-confirmed to close")
        next_step = steps[idx + 1]
        state["step"] = next_step
        state["history"].append({"at": _utc_now(), "event": "finish", "step": step, "next": next_step})
        if step == "PLAN" and state["workflow"] == "lifecycle":
            state["awaiting_compact"] = True
            state["plan_conversation_id"] = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")
        if next_step in gates:
            state["status"] = "awaiting_approval"
            state["integrity"] = compute_tree_fingerprint(repo_root)
        else:
            state["status"] = "in_progress"
            state["integrity"] = None
        atomic_write_json(fpath, state)
        return state


def cmd_approve(
    repo_root: Path,
    step: str,
    user_confirmed: bool,
    accept_changes: bool = False,
    workflow: str | None = None,
) -> dict[str, Any]:
    if not user_confirmed:
        raise WorkflowError("approve requires --user-confirmed")
    with workflow_lock(repo_root):
        fpath, state = _get_single_workflow(repo_root, workflow)
        _check_not_blocked_by_compact(state)
        if state.get("step") != step or state.get("status") != "awaiting_approval":
            raise WorkflowError(f"step {step} is not awaiting approval (current: {state.get('step')} / {state.get('status')})")
        expected_fp = state.get("integrity")
        if isinstance(expected_fp, dict) and not accept_changes:
            actual_fp = compute_tree_fingerprint(repo_root)
            if actual_fp != expected_fp:
                raise WorkflowError(
                    "working tree or HEAD changed since gate opened; inspect changes or pass --accept-changes"
                )
        steps, gates = _steps_and_gates(state["workflow"])
        idx = steps.index(step)
        state["history"].append({"at": _utc_now(), "event": "approve", "step": step})
        if idx + 1 >= len(steps):
            state["status"] = "completed"
            state["integrity"] = None
            archived = _archive_state(repo_root, fpath, state)
            return {"completed": True, "archived_to": str(archived), "state": state}
        next_step = steps[idx + 1]
        state["step"] = next_step
        if next_step in gates:
            state["status"] = "awaiting_approval"
            state["integrity"] = compute_tree_fingerprint(repo_root)
        else:
            state["status"] = "in_progress"
            state["integrity"] = None
        atomic_write_json(fpath, state)
        return state


def cmd_skip(
    repo_root: Path,
    step: str,
    reason: str,
    user_confirmed: bool,
    workflow: str | None = None,
) -> dict[str, Any]:
    if step != "COMPONENTS" or not reason.strip():
        raise WorkflowError("only COMPONENTS may be skipped with a non-empty --reason")
    if not user_confirmed and reason.strip() != "non-ui":
        raise WorkflowError("skipping COMPONENTS with custom reason requires --user-confirmed")
    with workflow_lock(repo_root):
        fpath, state = _get_single_workflow(repo_root, workflow)
        _check_not_blocked_by_compact(state)
        if state.get("step") != "COMPONENTS":
            raise WorkflowError(f"current step is {state.get('step')}, not COMPONENTS")
        steps, gates = _steps_and_gates(state["workflow"])
        next_step = steps[steps.index("COMPONENTS") + 1]
        state["step"] = next_step
        state["status"] = "awaiting_approval" if next_step in gates else "in_progress"
        state["integrity"] = compute_tree_fingerprint(repo_root) if next_step in gates else None
        state["history"].append({"at": _utc_now(), "event": "skip", "step": step, "reason": reason})
        atomic_write_json(fpath, state)
        return state


def cmd_skip_compact(repo_root: Path, user_confirmed: bool, workflow: str | None = None) -> dict[str, Any]:
    if not user_confirmed:
        raise WorkflowError("skip-compact requires --user-confirmed")
    with workflow_lock(repo_root):
        fpath, state = _get_single_workflow(repo_root, workflow)
        if not state.get("awaiting_compact"):
            raise WorkflowError("compact checkpoint is not open")
        state["awaiting_compact"] = False
        state["history"].append({"at": _utc_now(), "event": "skip-compact"})
        atomic_write_json(fpath, state)
        return state


def cmd_abandon(repo_root: Path, user_confirmed: bool, workflow: str | None = None) -> dict[str, Any]:
    if not user_confirmed:
        raise WorkflowError("abandon requires --user-confirmed")
    with workflow_lock(repo_root):
        fpath, state = _get_single_workflow(repo_root, workflow)
        state["status"] = "abandoned"
        state["history"].append({"at": _utc_now(), "event": "abandon"})
        archived = _archive_state(repo_root, fpath, state)
        return {"abandoned": True, "archived_to": str(archived)}


def cmd_recover(repo_root: Path, user_confirmed: bool, workflow: str | None = None) -> dict[str, Any]:
    if not user_confirmed:
        raise WorkflowError("recover requires --user-confirmed")
    with workflow_lock(repo_root):
        fpath, state = _get_single_workflow(repo_root, workflow)
        state["branch"] = get_current_branch(repo_root)
        state["head_sha"] = get_head_sha(repo_root)
        if state.get("status") == "awaiting_approval":
            state["integrity"] = compute_tree_fingerprint(repo_root)
        state["history"].append({"at": _utc_now(), "event": "recover"})
        atomic_write_json(fpath, state)
        return state


# ---------------------------------------------------------------------------
# Antigravity Hooks (always exit 0 with JSON on stdout)
# ---------------------------------------------------------------------------


def _read_hook_payload() -> dict[str, Any]:
    raw = sys.stdin.read()
    if not raw.strip():
        raise WorkflowError("empty hook stdin")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise WorkflowError("hook stdin is not a JSON object")
    return data


def _collect_candidate_roots(payload: dict[str, Any]) -> list[Path]:
    """Resolve all unique repo roots from cwd, workspacePaths, and toolCall target Path."""
    candidates: list[str] = []
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        candidates.append(cwd.strip())
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        for p in ws_paths:
            if isinstance(p, str) and p.strip():
                candidates.append(p.strip())
    tool_call = payload.get("toolCall")
    if isinstance(tool_call, dict):
        args = tool_call.get("args")
        if isinstance(args, dict):
            for key in ("Path", "path", "TargetFile", "Cwd", "cwd"):
                val = args.get(key)
                if isinstance(val, str) and val.strip():
                    candidates.append(val.strip())
    roots: list[Path] = []
    seen: set[Path] = set()
    for item in candidates:
        root = find_repo_root(item)
        if root is not None:
            res = root.resolve()
            if res not in seen:
                seen.add(res)
                roots.append(root)
    return roots


def _targets_protected_path(path_str: str, repo_roots: list[Path]) -> bool:
    """Block edits to .truedev/, truedev.project.json, PLUGIN_ROOT, or global hooks.json."""
    if not path_str.strip():
        return False
    norm = path_str.replace("\\", "/").lower()
    if "/.truedev/" in norm or norm.endswith("/.truedev") or norm.endswith(f"/{PROJECT_CONFIG_FILE}"):
        return True
    if norm.endswith("/.gemini/config/hooks.json"):
        return True
    p_root = _plugin_root().resolve()
    try:
        target = Path(path_str).resolve()
        if target == p_root or p_root in target.parents:
            return True
        for r in repo_roots:
            sdir = _state_dir(r).resolve()
            if target == sdir or sdir in target.parents:
                return True
    except OSError:
        return True
    return False


def _is_safe_runner_command(cmd_line: str) -> tuple[bool, bool]:
    """Return (is_safe_runner, is_user_confirmed_cmd)."""
    if not cmd_line or SHELL_META_RE.search(cmd_line):
        return False, False
    if not ALLOWED_RUNNER_RE.match(cmd_line):
        return False, False
    try:
        tokens = shlex.split(cmd_line, posix=False)
    except ValueError:
        return False, False
    # Reject flags between python and script (e.g. python -c ...)
    script_idx = next((i for i, t in enumerate(tokens) if t.lower().strip('"').endswith("truedev_workflow.py")), -1)
    if script_idx < 1:
        return False, False
    for mid in tokens[1:script_idx]:
        if mid.startswith("-"):
            return False, False
    subcmd = tokens[script_idx + 1] if script_idx + 1 < len(tokens) else ""
    return True, (subcmd in USER_CONFIRMED_SUBCMDS)


def _command_touches_protected(cmd_line: str) -> bool:
    low = cmd_line.lower()
    return any(tok in low for tok in (".truedev", PROJECT_CONFIG_FILE, "truedev-agy-workflow", "hooks.json"))


def _evaluate_pre_tool(payload: dict[str, Any]) -> dict[str, Any]:
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "deny", "reason": "TrueDev fail-closed: missing toolCall in PreToolUse payload"}
    tool_name = str(tool_call.get("name", ""))
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}

    if tool_name in READ_ONLY_TOOLS:
        return {"decision": "allow"}

    roots = _collect_candidate_roots(payload)
    all_wfs: list[tuple[Path, str, dict[str, Any]]] = []
    for root in roots:
        for wf_name, _fpath, state in active_workflows(root):
            all_wfs.append((root, wf_name, state))

    if not all_wfs:
        return {"decision": "allow"}

    # 1. Unconditional protection of .truedev/ and PLUGIN_ROOT on ALL steps
    for key in ("Path", "path", "TargetFile"):
        val = args.get(key)
        if isinstance(val, str) and _targets_protected_path(val, roots):
            return {
                "decision": "deny",
                "reason": "TrueDev guard: direct edits to .truedev/, plugin files, or hooks.json are forbidden; use truedev_workflow.py.",
            }

    if tool_name == "run_command":
        cmd_line = str(args.get("CommandLine", ""))
        is_runner, is_user_cmd = _is_safe_runner_command(cmd_line)
        if is_runner:
            if is_user_cmd:
                return {
                    "decision": "force_ask",
                    "reason": "TrueDev user-confirmed command requires explicit user confirmation.",
                }
            return {"decision": "allow"}
        if _command_touches_protected(cmd_line):
            return {
                "decision": "deny",
                "reason": "TrueDev guard: shell access to .truedev/ or plugin files is forbidden.",
            }

    # 2. Gate & compact checkpoint enforcement
    gated = [
        (wf, st)
        for _r, wf, st in all_wfs
        if st.get("status") == "awaiting_approval" or st.get("awaiting_compact")
    ]
    if not gated:
        return {"decision": "allow"}

    wf_name, state = gated[0]
    if tool_name == "manage_task" and args.get("Action") in {"list", "status"}:
        return {"decision": "allow"}

    if state.get("awaiting_compact"):
        return {
            "decision": "deny",
            "reason": (
                f"TrueDev [{wf_name}] compact checkpoint is open after PLAN. "
                "Ask the user to open a new session or run /compact + skip-compact --user-confirmed."
            ),
        }
    return {
        "decision": "deny",
        "reason": (
            f"TrueDev [{wf_name}] gate '{state.get('step')}' is awaiting user approval. "
            "Do not modify files or delegate until the user explicitly approves."
        ),
    }


def cmd_hook_pre_tool() -> int:
    try:
        payload = _read_hook_payload()
        resp = _evaluate_pre_tool(payload)
    except Exception as exc:
        resp = {"decision": "deny", "reason": f"TrueDev fail-closed error: {exc}"}
    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
    return 0


def cmd_hook_stop() -> int:
    resp: dict[str, Any] = {}
    try:
        payload = _read_hook_payload()
        if payload.get("continuationActive") is True:
            sys.stdout.write("{}\n")
            return 0
        if payload.get("terminationReason") not in (None, "", "NO_TOOL_CALL"):
            sys.stdout.write("{}\n")
            return 0
        for root in _collect_candidate_roots(payload):
            cur_branch = get_current_branch(root)
            for wf_name, _fpath, state in active_workflows(root):
                if state.get("branch") and state.get("branch") != cur_branch:
                    resp = {
                        "decision": "continue",
                        "reason": (
                            f"TrueDev [{wf_name}] branch mismatch: state expects '{state.get('branch')}', "
                            f"current is '{cur_branch}'. Run status/recover before finishing."
                        ),
                    }
                    break
            if resp:
                break
    except Exception:
        resp = {}
    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
    return 0


def cmd_hook_session_start() -> int:
    resp: dict[str, Any] = {}
    try:
        payload = _read_hook_payload()
        conv_id = str(payload.get("conversationId", "")).strip()
        last_input = str(payload.get("lastUserInput", "")).strip()
        is_subagent = bool(payload.get("parentConversationId"))
        lines: list[str] = []

        for root in _collect_candidate_roots(payload):
            for wf_name, fpath, state in active_workflows(root):
                # Release compact checkpoint only on a non-subagent new session with user input
                if (
                    state.get("awaiting_compact")
                    and conv_id
                    and state.get("plan_conversation_id")
                    and conv_id != state.get("plan_conversation_id")
                    and not is_subagent
                    and last_input
                ):
                    with workflow_lock(root):
                        fresh = read_json(fpath)
                        if fresh.get("awaiting_compact"):
                            fresh["awaiting_compact"] = False
                            fresh["history"].append(
                                {"at": _utc_now(), "event": "auto-release-compact", "conversationId": conv_id}
                            )
                            atomic_write_json(fpath, fresh)
                            state = fresh
                lines.append(
                    f"TrueDev active [{wf_name}]: step={state.get('step')} "
                    f"status={state.get('status')} awaiting_compact={bool(state.get('awaiting_compact'))} "
                    f"slice={state.get('slice') or '-'}"
                )
        if lines:
            resp = {"injectSteps": [{"systemMessage": {"systemMessage": "\n".join(lines)}}]}
    except Exception:
        resp = {}
    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
    return 0


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="truedev_workflow.py")
    p.add_argument("--repo", help="Optional path inside target repository")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("detect")
    sub.add_parser("status")

    p_init = sub.add_parser("init")
    p_init.add_argument("--workflow", required=True, choices=tuple(WORKFLOW_FILES))
    p_init.add_argument("--slice", default="")

    p_insp = sub.add_parser("inspect")
    p_insp.add_argument("subcommand", choices=("git-status", "git-diff", "file"))
    p_insp.add_argument("target", nargs="?")

    p_fin = sub.add_parser("finish")
    p_fin.add_argument("--step", required=True)
    p_fin.add_argument("--workflow")

    p_app = sub.add_parser("approve")
    p_app.add_argument("--step", required=True)
    p_app.add_argument("--workflow")
    p_app.add_argument("--user-confirmed", action="store_true")
    p_app.add_argument("--accept-changes", action="store_true")

    p_skip = sub.add_parser("skip")
    p_skip.add_argument("--step", required=True)
    p_skip.add_argument("--reason", required=True)
    p_skip.add_argument("--workflow")
    p_skip.add_argument("--user-confirmed", action="store_true")

    p_sc = sub.add_parser("skip-compact")
    p_sc.add_argument("--workflow")
    p_sc.add_argument("--user-confirmed", action="store_true")

    p_ab = sub.add_parser("abandon")
    p_ab.add_argument("--workflow")
    p_ab.add_argument("--user-confirmed", action="store_true")

    p_rec = sub.add_parser("recover")
    p_rec.add_argument("--workflow")
    p_rec.add_argument("--user-confirmed", action="store_true")

    p_hook = sub.add_parser("hook")
    p_hook.add_argument("event", choices=("pre-tool", "stop", "session-start"))
    return p


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    args = _build_parser().parse_args(argv)
    if args.command == "hook":
        if args.event == "pre-tool":
            return cmd_hook_pre_tool()
        if args.event == "stop":
            return cmd_hook_stop()
        return cmd_hook_session_start()

    repo_root = find_repo_root(args.repo)
    if repo_root is None:
        sys.stderr.write("error: could not locate repository root\n")
        return 2
    try:
        if args.command == "detect":
            out = cmd_detect(repo_root)
        elif args.command == "status":
            out = cmd_status(repo_root)
        elif args.command == "init":
            out = cmd_init(repo_root, args.workflow, args.slice or None)
        elif args.command == "inspect":
            out = cmd_inspect(repo_root, args.subcommand, args.target)
        elif args.command == "finish":
            out = cmd_finish(repo_root, args.step, args.workflow)
        elif args.command == "approve":
            out = cmd_approve(repo_root, args.step, args.user_confirmed, args.accept_changes, args.workflow)
        elif args.command == "skip":
            out = cmd_skip(repo_root, args.step, args.reason, args.user_confirmed, args.workflow)
        elif args.command == "skip-compact":
            out = cmd_skip_compact(repo_root, args.user_confirmed, args.workflow)
        elif args.command == "abandon":
            out = cmd_abandon(repo_root, args.user_confirmed, args.workflow)
        elif args.command == "recover":
            out = cmd_recover(repo_root, args.user_confirmed, args.workflow)
        else:
            raise WorkflowError(f"unsupported command: {args.command}")
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
        return 0
    except WorkflowError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
