#!/usr/bin/env python3
"""TrueDev Workflow runner and Antigravity lifecycle hooks (stdlib only)."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import re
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

# Antigravity stops a hook after 15 s (hooks.json) and then lets the tool run, so Git calls
# made by a hook get a shorter limit: see main().
GIT_TIMEOUT_SECONDS = 15

# A shorter list fits a refusal; `status --all-changes` prints every path.
CHANGED_FILES_LIMIT = 20

# hooks.json lies in this plugin, but only Antigravity knows whether it runs, so `status` says no more.
ENFORCEMENT = (
    "the runner checks steps, branch and changed files; edits and commands are refused by the hooks of "
    "this plugin, and the runner cannot see whether Antigravity loaded them"
)

# Longest text the runner writes into the snapshot of a gate, and so the longest it accepts there.
SNAPSHOT_TEXT_LIMIT = 500

STATUSES = {"in_progress", "awaiting_approval"}
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
OBJECT_ID_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
# Files that usually hold secrets; `inspect` names them and does not print them. The names are
# those of TrueDev for Codex and a few more; is_secret_path() lowers the case before it compares.
SECRET_NAME_RE = re.compile(
    r"\.env|\.env\..*|.*\.env|\.envrc|\.npmrc|\.pypirc|\.netrc|\.git-credentials|auth\.json|kubeconfig|terraform\.tfstate\.backup"
    r"|credentials(?:\.(?:json|ya?ml|toml|ini))?|application_default_credentials\.json"
    r"|(?:client_secret|service[-_]?account).*\.json|id_(?:rsa|dsa|ecdsa|ed25519)(?!\.pub).*"
    r"|.*\.(?:key|pem|p12|pfx|jks|keystore|tfstate|tfvars)",
    re.DOTALL,
)
ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}
# `secrets.yaml`, and anything in a folder `secrets`, unless it is a program, a text or a sample.
SECRET_DATA_RE = re.compile(r"secrets?(?:\..*)?\.(?:cfg|conf|env|ini|json|properties|toml|txt|ya?ml)", re.DOTALL)
NOT_SECRET_RE = re.compile(
    r".*\.(?:adoc|bash|c|cc|cjs|clj|cpp|cs|css|erl|exs?|go|gradle|h|hpp|html|java|js|json5|jsx|kts?|lock|lua|mdx?|mjs"
    r"|php|pl|ps1|psm1|pyi?|r|rb|rs|rst|scala|scss|sh|sql|svelte|swift|tf|tsx?|vue|zsh)"
    r"|[^.]*\.(?:.*\.)?(?:dist|example|fixtures?|mock|sample|schema|spec|template|tests?)\..*",
    re.DOTALL,
)
# How much of a changed file may come from a changed secret file before it is hidden as its copy.
SECRET_COPY_SIMILARITY = "20%"

# The only form of a slice path that is repeated in a message to the model.
SLICE_IN_CONTEXT_RE = re.compile(r"(?:[A-Za-z0-9._-]+/){0,6}slice-[A-Za-z0-9._-]{1,80}\.md")

# A runner call is one plain command: interpreter, quoted or bare script path, arguments.
# The characters are an allowlist, so nothing in it can start a second command or be
# expanded in PowerShell or sh; brackets, ' and & are plain text only inside double quotes.
# A backslash may not end an argument: it would escape the quote or the space after it.
_QUOTED = r'"[\w ./\\:=+~,?#@()\[\]\'&\-\u2013\u2014]*(?<!\\)"'
_ARGUMENT = r"(?:(?:--[a-z-]+=)?" + _QUOTED + r"|[\w./\\:=+~\-]+(?<!\\))"
RUNNER_CALL_RE = re.compile(
    r"[ \t]*(?:python(?:3(?:\.\d+)?)?(?:\.exe)?|py(?:\.exe)?(?:[ \t]+-3(?:\.\d+)?)?)"
    r"[ \t]+(?P<script>" + _ARGUMENT + r")(?P<args>(?:[ \t]+" + _ARGUMENT + r")*)[ \t]*",
    re.IGNORECASE,
)
ARGUMENT_RE = re.compile(_ARGUMENT)
USER_CONFIRMED_SUBCMDS = {"approve", "reopen", "skip-compact", "abandon", "recover"}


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


def runner_command(*args: str) -> str:
    """The literal command line that the pre-tool hook recognizes as this runner."""
    interpreter = "python" if os.name == "nt" else "python3"
    return " ".join([interpreter, f'"{Path(__file__).resolve()}"', *args])


def _is_reparse_point(path: Path) -> bool:
    """Detect symlinks and NTFS junctions, broken ones included.

    On Windows both carry a reparse tag with the name-surrogate bit. Other tags, such as
    OneDrive's on every synced folder, do not lead to another place.
    """
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_reparse_tag", 0) & 0x20000000)


def _run_git(
    repo_root: Path,
    args: list[str],
    env_extra: dict[str, str] | None = None,
    check: bool = True,
    stdin_text: str | None = None,
    errors: str = "replace",
    config: tuple[str, ...] = (),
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
        "-c",
        "diff.relative=false",
        *config,
        *args,
    ]
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    if env_extra:
        env.update(env_extra)
    source: dict[str, Any] = {"stdin": subprocess.DEVNULL} if stdin_text is None else {"input": stdin_text}
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors=errors,
            env=env,
            timeout=GIT_TIMEOUT_SECONDS,
            **source,
        )
    except subprocess.TimeoutExpired as exc:
        raise WorkflowError(f"git {args[0]} did not finish within {GIT_TIMEOUT_SECONDS} s") from exc
    except OSError as exc:
        raise WorkflowError(f"cannot run git: {exc}") from exc
    if check and proc.returncode != 0:
        raise WorkflowError(f"git {args[0]} failed: {proc.stderr.strip()}")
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
    marker = repo_root / ".git"
    if not marker.is_file() and not (marker / "worktrees").is_dir():
        return roots  # an ordinary single checkout: do not spawn Git on every tool call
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
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def read_json(path: Path) -> dict[str, Any]:
    if _is_reparse_point(path):
        raise WorkflowError(f"{path.name} is a symlink/junction")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise WorkflowError(f"failed to read {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise WorkflowError(f"invalid JSON object in {path.name}")
    return data


def validate_state(state: dict[str, Any], workflow: str) -> None:
    """Accept only what the runner itself writes (0.1.0 included).

    The file can come from somebody else's repository, so the messages name the field and
    never repeat its value.
    """
    steps, gates = _steps_and_gates(workflow)

    def text(field: str, limit: int) -> str:
        value = state.get(field)
        if not isinstance(value, str) or len(value) > limit or CONTROL_CHARS_RE.search(value):
            raise WorkflowError(f"'{field}' must be one line of text, up to {limit} characters")
        return value

    if state.get("workflow") != workflow:
        raise WorkflowError(f"'workflow' does not match {WORKFLOW_FILES[workflow]}")
    if state.get("step") not in steps:
        raise WorkflowError(f"'step' is not a {workflow} step")
    if state.get("status") not in STATUSES:
        raise WorkflowError("'status' is not a known status")
    if not text("branch", 255):
        raise WorkflowError("'branch' is empty")
    text("slice", 500)
    text("plan_conversation_id", 200)
    if not isinstance(state.get("awaiting_compact"), bool):
        raise WorkflowError("'awaiting_compact' must be true or false")
    if state["awaiting_compact"] and state["step"] != "COMPONENTS":
        raise WorkflowError("'awaiting_compact' is only possible right after PLAN")
    history = state.get("history")
    if not isinstance(history, list) or not all(isinstance(item, dict) for item in history):
        raise WorkflowError("'history' must be a list of events")
    if state["status"] == "awaiting_approval":
        if state["step"] not in gates:
            raise WorkflowError("this step has no user gate")
        snapshot = state.get("integrity")
        if not isinstance(snapshot, dict) or not all(isinstance(v, str) for v in snapshot.values()):
            raise WorkflowError("an open gate must have an 'integrity' snapshot")
        if any(len(v) > SNAPSHOT_TEXT_LIMIT for v in snapshot.values()):
            raise WorkflowError("the 'integrity' snapshot has too long a text")
        if "error" not in snapshot and not OBJECT_ID_RE.fullmatch(snapshot.get("tree_sha", "")):
            raise WorkflowError("the 'integrity' snapshot has no tree")


def own_workflows(repo_root: Path) -> list[tuple[str, Path, dict[str, Any]]]:
    """Return (workflow_name, path, state_dict) for the state kept in this very checkout."""
    sdir = _state_dir(repo_root)
    if _is_reparse_point(sdir):
        raise WorkflowError(f"{sdir} is a symlink/junction; the user has to remove it by hand")
    found: list[tuple[str, Path, dict[str, Any]]] = []
    for wf_name, fname in WORKFLOW_FILES.items():
        fpath = sdir / fname
        if not os.path.lexists(fpath):  # a broken link is damage, not absence
            continue
        try:
            state = read_json(fpath)
            validate_state(state, wf_name)
        except WorkflowError as exc:
            command = runner_command("--repo", f'"{repo_root}"', "abandon", "--workflow", wf_name, "--user-confirmed")
            raise WorkflowError(
                f"{fpath} is not a valid workflow state: {exc}. Tell the user. "
                f"To set the file aside and start again, with the user's consent: {command}"
            ) from exc
        found.append((wf_name, fpath, state))
    return found


def active_workflows(repo_root: Path) -> list[tuple[str, Path, dict[str, Any]]]:
    """Return own_workflows() of repo_root and of every linked worktree.

    Only the pre-tool hook looks this wide: a gate also covers the sibling checkouts.
    Commands and the other hooks change or report nothing but their own checkout.
    """
    found: list[tuple[str, Path, dict[str, Any]]] = []
    seen: set[Path] = set()
    for root in related_roots(repo_root):
        resolved = root.resolve()
        if resolved not in seen:
            seen.add(resolved)
            found.extend(own_workflows(root))
    return found


def get_current_branch(repo_root: Path) -> str:
    if not (repo_root / ".git").exists():
        return "NO_GIT"
    # Unlike rev-parse, this also names the branch of a repository without commits.
    proc = _run_git(repo_root, ["symbolic-ref", "--short", "-q", "HEAD"], check=False)
    if proc.returncode > 1:
        raise WorkflowError(f"cannot read the current branch: {proc.stderr.strip()}")
    return proc.stdout.strip() or "HEAD"


def _on_recorded_branch(repo_root: Path, state: dict[str, Any]) -> bool:
    # 0.1.0 wrote UNBORN when the repository had no commits yet: no branch was recorded.
    return state["branch"] == "UNBORN" or state["branch"] == get_current_branch(repo_root)


def _rebasing_branch(repo_root: Path) -> str | None:
    """The branch an unfinished rebase will return to ("detached HEAD" if none); until then HEAD is detached."""
    if get_current_branch(repo_root) != "HEAD":
        return None
    git_dir = Path(_run_git(repo_root, ["rev-parse", "--absolute-git-dir"]).stdout.strip())
    for backend in ("rebase-merge", "rebase-apply"):
        try:
            ref = (git_dir / backend / "head-name").read_text(encoding="utf-8", errors="replace").strip()
        except FileNotFoundError:
            continue
        return ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
    return None


def _branch_to_bind(repo_root: Path) -> str:
    """The current branch, for a workflow to be bound to; during a rebase there is none."""
    rebasing = _rebasing_branch(repo_root)
    if rebasing is not None:
        raise WorkflowError(
            f"a rebase of '{_one_line(rebasing)}' is not finished, so there is no branch to bind the workflow to. "
            "End it first: git rebase --continue, or git rebase --abort to undo it"
        )
    return get_current_branch(repo_root)


def _branch_advice(repo_root: Path, state: dict[str, Any]) -> str:
    """How to get back to the branch of the workflow when HEAD is not on it."""
    switch_back = f"Switch back to branch '{state['branch']}', or ask the user and run: recover --user-confirmed"
    rebasing = _rebasing_branch(repo_root)
    if rebasing is None:
        return switch_back
    if state["status"] == "awaiting_approval" or state["awaiting_compact"]:
        end_it = (
            "The hooks refuse Git commands while the workflow waits for the user, so ask the user to "
            "end it in their own terminal: git rebase --continue, or git rebase --abort to undo it"
        )
    else:
        end_it = (
            "Resolve what stopped it and run git rebase --continue; or, if the user agrees, "
            "undo it with git rebase --abort"
        )
    then = "" if rebasing == state["branch"] else f". After that: {switch_back}"
    return f"A rebase of '{_one_line(rebasing)}' is not finished. {end_it}{then}"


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


def _one_line(path: str) -> str:
    """A path as one printable line: Git allows line breaks and terminal codes in a name."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in path)


def compute_tree_fingerprint(repo_root: Path) -> dict[str, str]:
    """Hash HEAD and every non-ignored file through a temporary copy of the index.

    Returns head_sha + tree_sha, and in "submodules" the names of those with changes that the
    tree does not hold: of a submodule it records only the commit. When Git cannot do it, returns "error" instead of
    tree_sha: the caller must treat that as "not checked", never as "unchanged".
    """
    if not (repo_root / ".git").exists():
        return {"head_sha": "NO_GIT", "error": "this directory is not a Git repository"}
    fd, tmp_index_name = tempfile.mkstemp(prefix="truedev_idx_", suffix=".idx")
    os.close(fd)
    tmp_index = Path(tmp_index_name)
    # Settings under which Git may trust the index instead of looking at the file.
    config = ("-c", "core.ignoreStat=false", "-c", "core.untrackedCache=false")
    head_sha = ""
    try:
        head_sha = get_head_sha(repo_root)
        real_index = repo_root / _run_git(repo_root, ["rev-parse", "--git-path", "index"]).stdout.strip()
        if real_index.is_file():
            shutil.copy2(real_index, tmp_index)
        else:
            tmp_index.unlink()
        env = {"GIT_INDEX_FILE": str(tmp_index)}
        # The copied index keeps assume-unchanged and skip-worktree, and `git add` would then
        # not look at those files. `ls-files -v` tags them in lower case and with S. Each bit
        # needs its own update-index call: given both, Git applies only one.
        listed = _run_git(repo_root, ["ls-files", "-v", "-z"], env_extra=env, errors="surrogateescape")
        records = [record for record in listed.stdout.split("\0") if record]
        for flag, paths in (
            ("--no-assume-unchanged", [r[2:] for r in records if r[0].islower()]),
            ("--no-skip-worktree", [r[2:] for r in records if r[0] in "Ss"]),
        ):
            if paths:
                _run_git(
                    repo_root,
                    ["update-index", flag, "-z", "--stdin"],
                    env_extra=env,
                    stdin_text="\0".join(paths) + "\0",
                    errors="surrogateescape",
                )
        _run_git(repo_root, ["add", "-A", "--", "."], env_extra=env, config=config)
        # The index is fresh now, so what still differs in a submodule is not in it.
        differs = _run_git(
            repo_root,
            ["diff-files", "--ignore-submodules=none", "--raw", "-z"],
            env_extra=env,
            errors="surrogateescape",
            config=("-c", "status.showUntrackedFiles=normal"),
        ).stdout.split("\0")
        dirty = [_one_line(path) for meta, path in zip(differs[::2], differs[1::2]) if meta.startswith(":160000")]
        tree_proc = _run_git(repo_root, ["write-tree"], env_extra=env)
        result = {"head_sha": head_sha, "tree_sha": tree_proc.stdout.strip()}
        return {**result, "submodules": ", ".join(dirty)[:SNAPSHOT_TEXT_LIMIT]} if dirty else result
    except (WorkflowError, OSError) as exc:
        reason = str(exc)
        if "does not have a commit checked out" in reason:
            reason = (
                "a nested Git repository without commits is in the way; commit inside it, "
                f"remove it or add it to .gitignore ({reason})"
            )
        return {"head_sha": head_sha, "error": CONTROL_CHARS_RE.sub(" ", reason)[:SNAPSHOT_TEXT_LIMIT]}
    finally:
        tmp_index.unlink(missing_ok=True)


def _changed_files(repo_root: Path, old_tree: str, new_tree: str) -> list[str]:
    """List "M path" lines (M, A, D or T); empty if Git cannot tell."""
    args = ["diff-tree", "-r", "-z", "--no-renames", "--name-status", "--ignore-submodules=none", old_tree, new_tree]
    try:
        fields = _run_git(repo_root, args, errors="surrogateescape").stdout.split("\0")
    except WorkflowError:  # `git gc` may have pruned the tree of an old gate
        return []
    return [f"{status} {_one_line(path)}" for status, path in zip(fields[::2], fields[1::2])]


def check_integrity(repo_root: Path, snapshot: dict[str, str]) -> tuple[str, str, list[str]]:
    """Compare the tree with a gate snapshot: ("intact" | "changed" | "unchecked", reason, changed files)."""
    if "error" in snapshot:
        return "unchecked", f"no snapshot was taken when the gate opened: {_one_line(snapshot['error'])}", []
    now = compute_tree_fingerprint(repo_root)
    if "error" in now:
        return "unchecked", now["error"], []
    # Changes made before the gate count too: undone since, they leave other files than the user saw.
    opened, current = _one_line(snapshot.get("submodules", "")), now.get("submodules", "")
    beside = ""
    if opened or current:
        when = "" if current else " when the gate opened"
        beside = (
            f"the files in a submodule were not checked: {current or opened} {'has' if current else 'had'} "
            f"changes{when} that this repository does not record"
        )
    head = "HEAD moved" if now["head_sha"] != snapshot.get("head_sha") else ""
    if now["tree_sha"] == snapshot["tree_sha"]:
        if not head:
            return ("unchecked", beside, []) if beside else ("intact", "", [])
        reason = f"{head} since the gate opened, but the files are the same"
        return "changed", f"{reason}; {beside}" if beside else reason, []
    files = _changed_files(repo_root, snapshot["tree_sha"], now["tree_sha"])
    what = f"{len(files)} file{'s' if len(files) != 1 else ''} changed" if files else "files changed"
    reason = f"{head + ' and ' if head else ''}{what} since the gate opened"
    if not files:
        reason += ", but Git could not list them"
    return "changed", f"{reason}; {beside}" if beside else reason, files


def _steps_and_gates(workflow: str) -> tuple[tuple[str, ...], set[str]]:
    if workflow == "project-init":
        return PROJECT_INIT_STEPS, PROJECT_INIT_GATES
    if workflow == "lifecycle":
        return LIFECYCLE_STEPS, LIFECYCLE_GATES
    raise WorkflowError(f"unknown workflow: {workflow}")


def _archive_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _archive_state(repo_root: Path, state_path: Path, state: dict[str, Any]) -> Path:
    archive_dir = _ensure_safe_state_dir(repo_root) / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    dest = archive_dir / f"{_archive_stamp()}-{state_path.name}"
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
    steps, _gates = _steps_and_gates(workflow)
    slice_path = (slice_path or "").replace("\\", "/")
    if workflow == "lifecycle" and not slice_path:
        raise WorkflowError("lifecycle workflow requires --slice <path>")
    if slice_path.startswith("/") or ":" in slice_path or ".." in slice_path.split("/"):
        raise WorkflowError("--slice must be a path inside the repository, relative to its root")
    if slice_path:
        try:
            slice_file = (repo_root / slice_path).resolve()
        except (OSError, RuntimeError) as exc:  # a loop of links
            raise WorkflowError(f"cannot read the slice {slice_path}: {exc}") from exc
        if repo_root.resolve() not in (slice_file, *slice_file.parents):
            raise WorkflowError("--slice must be a file inside the repository; this path leads out of it through a link")
        if not slice_file.is_file():
            raise WorkflowError(f"there is no slice file {slice_path}. Check the path, or write the slice first")
    with workflow_lock(repo_root):
        sdir = _ensure_safe_state_dir(repo_root)
        target = sdir / WORKFLOW_FILES[workflow]
        if target.exists():
            raise WorkflowError(f"{workflow} is already active at {target}")
        first_step = steps[0]
        state: dict[str, Any] = {
            "workflow": workflow,
            "step": first_step,
            "status": "in_progress",
            "branch": _branch_to_bind(repo_root),
            "head_sha": get_head_sha(repo_root),
            "slice": slice_path,
            "awaiting_compact": False,
            "plan_conversation_id": "",
            "integrity": None,
            "history": [{"at": _utc_now(), "event": "init", "step": first_step}],
        }
        validate_state(state, workflow)
        atomic_write_json(target, state)
        return state


def _next_action(state: dict[str, Any]) -> str:
    """Tell the agent what the current state is waiting for."""
    step = state["step"]
    if state["awaiting_compact"]:
        if state["plan_conversation_id"]:
            return (
                "Ask the user to open a new session, where the SessionStart hook releases the checkpoint on their "
                "first message, or to run /compact. If it is still open in the new session, the hook did not run. "
                "Then, or after /compact, with their consent: skip-compact --user-confirmed"
            )
        return (
            "ANTIGRAVITY_CONVERSATION_ID was not set, so a new session will NOT release the compact "
            "checkpoint by itself. Ask the user to open a new session or run /compact; then, with "
            "their consent: skip-compact --user-confirmed"
        )
    if state["status"] == "awaiting_approval":
        after = f"approve --step {step} --user-confirmed; or, to change anything first: reopen --step {step} --user-confirmed"
        if not any(e.get("event") == "gate" and e.get("step") == step for e in state["history"]):
            # 0.1.0 opened a gate on entering the step, when nothing was there to approve yet.
            skip = "; for work without UI: skip --step COMPONENTS --reason non-ui --user-confirmed"
            return (
                f"This gate was opened by version 0.1.0 before the work of {step} could be done. If that work "
                f"is missing, ask the user, run reopen --step {step} --user-confirmed, do it, then gate --step {step}. "
                f"If it is there, with the user's explicit approval: {after}" + (skip if step == "COMPONENTS" else "")
            )
        return f"Show the evidence and wait. With the user's explicit decision: {after}"
    if step in _steps_and_gates(state["workflow"])[1]:
        skip = " (no UI in this slice: skip --step COMPONENTS --reason non-ui)" if step == "COMPONENTS" else ""
        return f"Do the work of {step}, then open its gate: gate --step {step}{skip}"
    return f"Do the work of {step}, then: finish --step {step}"


def cmd_status(repo_root: Path, all_changes: bool = False) -> dict[str, Any]:
    wfs = own_workflows(repo_root)
    if not wfs:
        return {"active": False, "enforcement": ENFORCEMENT, "repo_root": str(repo_root)}
    items = []
    for wf_name, fpath, state in wfs:
        integrity, detail, files = "no open gate", "", []
        if state["status"] == "awaiting_approval":
            integrity, detail, files = check_integrity(repo_root, state["integrity"])
        if len(files) > CHANGED_FILES_LIMIT and not all_changes:
            files = files[:CHANGED_FILES_LIMIT]
            detail += f"; the first {CHANGED_FILES_LIMIT} are listed, see all with status --all-changes"
        branch_ok = _on_recorded_branch(repo_root, state)
        items.append(
            {
                "workflow": wf_name,
                "path": str(fpath),
                "step": state["step"],
                "status": state["status"],
                "awaiting_compact": state["awaiting_compact"],
                "slice": state["slice"],
                "branch": state["branch"],
                "branch_ok": branch_ok,
                "integrity": integrity,
                "integrity_detail": detail,
                # null means "not checked", which is not the same as true
                "integrity_ok": {"intact": True, "changed": False}.get(integrity),
                **({"changed_files": files} if files else {}),
                "next_action": _next_action(state)
                if branch_ok
                else _branch_advice(repo_root, state),
            }
        )
    return {
        "active": True,
        "enforcement": ENFORCEMENT,
        "runner": runner_command(),
        "workflows": items,
    }


def is_secret_path(path: str) -> bool:
    """Whether the name says that the file holds secrets."""
    # Windows opens the same file whatever the case, with dots or spaces at the end, and by `name::$DATA`;
    # elsewhere a colon is a part of the name.
    if ":" in path and is_secret_path(re.sub(r":[^/\\]*", "", path)):
        return True
    parts = [part.rstrip(" .") for part in path.lower().replace("\\", "/").split("/")]
    name = parts[-1]
    if name in ENV_TEMPLATES:
        return False
    if SECRET_NAME_RE.fullmatch(name) or parts[-2:] == [".docker", "config.json"]:
        return True
    return not NOT_SECRET_RE.fullmatch(name) and ("secrets" in parts[:-1] or bool(SECRET_DATA_RE.fullmatch(name)))


def _hidden_in_diff(repo_root: Path, base: str) -> dict[str, str]:
    """Changed files that a diff must not print, with the status letter of each.

    A changed secret file that got an ordinary name is found by its content, and so is the reverse.
    Not found are a copy of a secret file that did not change itself, and one moved over a file so
    small that Git does not look for a rewrite there (400 bytes).
    """
    def names(*options: str) -> list[str]:
        args = ["diff", "--no-ext-diff", "--name-status", "-z", *options, base]
        return _run_git(repo_root, args, errors="surrogateescape").stdout.split("\0")[:-1]

    fields = names("--no-renames")
    changed = dict(zip(fields[1::2], fields[::2]))
    hidden = {path for path in changed if is_secret_path(path)}
    if hidden:
        left = iter(names("-B", f"-C{SECRET_COPY_SIMILARITY}", "-l0"))
        for status in left:
            paths = [next(left) for _ in range(2 if status[0] in "RC" else 1)]
            if any(is_secret_path(path) for path in paths):
                hidden.update(paths)
    return {path: status for path, status in changed.items() if path in hidden}


def cmd_inspect(repo_root: Path, sub: str, target: str | None = None) -> dict[str, Any]:
    if sub == "git-status":
        proc = _run_git(repo_root, ["status", "--porcelain=v1", "--untracked-files=all"])
        return {"stdout": proc.stdout}
    if sub == "git-diff":
        base = "--cached" if get_head_sha(repo_root) == "UNBORN" else "HEAD"
        hidden = _hidden_in_diff(repo_root, base)
        listed = [f"{status} {_one_line(path)}" for path, status in hidden.items()]
        # Git names the files from the top of the repository, which may lie above repo_root.
        leave_out = ["--", ":(top)", *(f":(top,exclude,literal){path}" for path in hidden)] if hidden else []
        not_utf8 = any("\udc80" <= c <= "\udcff" for path in hidden for c in path)
        if os.name == "nt" and (not_utf8 or sum(map(len, leave_out)) > 20_000):
            raise WorkflowError(
                f"the diff is not shown: it has {len(hidden)} files with secrets, and Git on Windows cannot leave them "
                f"out ({'a name is not UTF-8' if not_utf8 else 'too many names'}): {', '.join(listed[:CHANGED_FILES_LIMIT])}"
                ". Use inspect git-status, and inspect file for the other files"
            )
        # diff.submodule=diff would print the files of a submodule, with its secrets.
        proc = _run_git(repo_root, ["diff", "--no-ext-diff", "--submodule=short", base, *leave_out])
        return {"stdout": proc.stdout, **({"hidden_files": listed} if listed else {})}
    if sub == "file":
        if not target:
            raise WorkflowError("inspect file requires a path")
        resolved = (repo_root / target).resolve()
        root_resolved = repo_root.resolve()
        if resolved != root_resolved and root_resolved not in resolved.parents:
            raise WorkflowError("inspect file path escapes repository root")
        if not resolved.is_file():
            raise WorkflowError(f"file not found: {target}")
        relative = resolved.relative_to(root_resolved).as_posix()
        # The name that was asked for counts too: a link may lead from `secrets/` to an ordinary folder.
        asked = Path(target).name if Path(target).is_absolute() else os.path.normpath(target)
        if is_secret_path(relative) or is_secret_path(asked):
            raise WorkflowError(f"{_one_line(relative)} looks like a file with secrets, so it is not shown")
        return {"path": str(resolved), "content": resolved.read_text(encoding="utf-8", errors="replace")}
    raise WorkflowError(f"unknown inspect subcommand: {sub}")


def _get_single_workflow(repo_root: Path, workflow: str | None) -> tuple[Path, dict[str, Any]]:
    wfs = own_workflows(repo_root)
    if not wfs:
        raise WorkflowError(f"no active workflow in {repo_root}")
    if workflow:
        for wf_name, fpath, state in wfs:
            if wf_name == workflow:
                return fpath, state
        raise WorkflowError(f"workflow '{workflow}' is not active")
    if len(wfs) > 1:
        raise WorkflowError("multiple active workflows; specify --workflow")
    return wfs[0][1], wfs[0][2]


def _load_step(repo_root: Path, workflow: str | None, step: str) -> tuple[Path, dict[str, Any]]:
    """Load the state for a step transition: right step, right branch, no open checkpoint."""
    if workflow is None and len(own_workflows(repo_root)) > 1:
        # No step name belongs to both workflows, so the step tells which one is meant.
        workflow = next((name for name in WORKFLOW_FILES if step in _steps_and_gates(name)[0]), None)
    fpath, state = _get_single_workflow(repo_root, workflow)
    if state["awaiting_compact"]:
        raise WorkflowError(f"compact checkpoint is open after PLAN. {_next_action(state)}")
    if state["step"] != step:
        raise WorkflowError(f"expected step {state['step']}, got {step}")
    if not _on_recorded_branch(repo_root, state):
        raise WorkflowError(
            f"this workflow was started on branch '{state['branch']}', the current one is "
            f"'{get_current_branch(repo_root)}'. {_branch_advice(repo_root, state)}"
        )
    return fpath, state


def _enter_next_step(state: dict[str, Any]) -> str:
    steps, _gates = _steps_and_gates(state["workflow"])
    state["step"] = steps[steps.index(state["step"]) + 1]
    state["status"] = "in_progress"
    state["integrity"] = None
    return state["step"]


def cmd_finish(repo_root: Path, step: str, workflow: str | None = None) -> dict[str, Any]:
    with workflow_lock(repo_root):
        fpath, state = _load_step(repo_root, workflow, step)
        if step in _steps_and_gates(state["workflow"])[1]:
            raise WorkflowError(f"{step} is a user gate and cannot be finished directly. {_next_action(state)}")
        next_step = _enter_next_step(state)
        state["history"].append({"at": _utc_now(), "event": "finish", "step": step, "next": next_step})
        if step == "PLAN":
            state["awaiting_compact"] = True
            state["plan_conversation_id"] = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
        atomic_write_json(fpath, state)
        return state


def cmd_gate(repo_root: Path, step: str, workflow: str | None = None) -> dict[str, Any]:
    """The work of a gate step is done: snapshot the tree and wait for the user."""
    # A tracked state file would change the very tree it is a snapshot of.
    require_state_ignored(repo_root)
    with workflow_lock(repo_root):
        fpath, state = _load_step(repo_root, workflow, step)
        if step not in _steps_and_gates(state["workflow"])[1]:
            raise WorkflowError(f"{step} has no user gate. {_next_action(state)}")
        if state["status"] == "awaiting_approval":
            raise WorkflowError(f"the gate of {step} is already open. {_next_action(state)}")
        state["status"] = "awaiting_approval"
        state["integrity"] = compute_tree_fingerprint(repo_root)
        state["history"].append({"at": _utc_now(), "event": "gate", "step": step})
        atomic_write_json(fpath, state)
        return state


def cmd_reopen(repo_root: Path, step: str, user_confirmed: bool, workflow: str | None = None) -> dict[str, Any]:
    """Send an open gate back to work; earlier approvals stay."""
    if not user_confirmed:
        raise WorkflowError("reopen requires --user-confirmed")
    with workflow_lock(repo_root):
        fpath, state = _load_step(repo_root, workflow, step)
        if state["status"] != "awaiting_approval":
            raise WorkflowError(f"the gate of {step} is not open. {_next_action(state)}")
        state["status"] = "in_progress"
        state["integrity"] = None
        state["history"].append({"at": _utc_now(), "event": "reopen", "step": step})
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
        fpath, state = _load_step(repo_root, workflow, step)
        if state["status"] != "awaiting_approval":
            raise WorkflowError(f"step {step} is not awaiting approval. {_next_action(state)}")
        verdict, reason, files = check_integrity(repo_root, state["integrity"])
        if verdict != "intact" and not accept_changes:
            shown = files[:CHANGED_FILES_LIMIT]
            if len(files) > len(shown):
                shown.append(f"... and {len(files) - len(shown)} more, see all with status --all-changes")
            raise WorkflowError(
                f"integrity {verdict}: {reason}. Tell the user{' which files' if files else ''}; only if they "
                "accept it, approve again with --user-confirmed --accept-changes"
                + "".join(f"\n  {line}" for line in shown)
            )
        state["history"].append({"at": _utc_now(), "event": "approve", "step": step, "integrity": verdict})
        if step == _steps_and_gates(state["workflow"])[0][-1]:
            state["status"] = "completed"
            state["integrity"] = None
            archived = _archive_state(repo_root, fpath, state)
            return {"completed": True, "archived_to": str(archived), "state": state}
        _enter_next_step(state)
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
    if not user_confirmed and reason != "non-ui":
        raise WorkflowError("skipping COMPONENTS with custom reason requires --user-confirmed")
    with workflow_lock(repo_root):
        fpath, state = _load_step(repo_root, workflow, step)
        if state["status"] == "awaiting_approval" and not user_confirmed:
            raise WorkflowError("the gate of COMPONENTS is open; skipping it now requires --user-confirmed")
        _enter_next_step(state)
        state["history"].append({"at": _utc_now(), "event": "skip", "step": step, "reason": reason})
        atomic_write_json(fpath, state)
        return state


def cmd_skip_compact(repo_root: Path, user_confirmed: bool, workflow: str | None = None) -> dict[str, Any]:
    if not user_confirmed:
        raise WorkflowError("skip-compact requires --user-confirmed")
    with workflow_lock(repo_root):
        fpath, state = _get_single_workflow(repo_root, workflow or "lifecycle")  # only it has a checkpoint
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
        # The file is moved as it is, unread: this is the way out of a damaged state.
        present = [
            _state_dir(repo_root) / fname
            for name, fname in WORKFLOW_FILES.items()
            if workflow in (None, name) and os.path.lexists(_state_dir(repo_root) / fname)
        ]
        if not present:
            raise WorkflowError(f"no active workflow in {repo_root}")
        if len(present) > 1:
            raise WorkflowError("multiple active workflows; specify --workflow")
        archive_dir = _state_dir(repo_root) / "archive"
        archive_dir.mkdir(exist_ok=True)
        archived = archive_dir / f"{_archive_stamp()}-abandoned-{present[0].name}"
        os.replace(present[0], archived)
        return {"abandoned": True, "archived_to": str(archived)}


def cmd_recover(repo_root: Path, user_confirmed: bool, workflow: str | None = None) -> dict[str, Any]:
    if not user_confirmed:
        raise WorkflowError("recover requires --user-confirmed")
    with workflow_lock(repo_root):
        fpath, state = _get_single_workflow(repo_root, workflow)
        state["branch"] = _branch_to_bind(repo_root)
        state["head_sha"] = get_head_sha(repo_root)
        # The snapshot of an open gate stays: files that differ need --accept-changes in approve.
        state["history"].append({"at": _utc_now(), "event": "recover"})
        atomic_write_json(fpath, state)
        return state


# ---------------------------------------------------------------------------
# Antigravity Hooks (always exit 0 with JSON on stdout)
# ---------------------------------------------------------------------------


# Injected as a system message: fixed text, nothing from the file or its path.
INVALID_STATE_MESSAGE = (
    "TrueDev: the workflow state in .truedev/ is damaged or was not written by this plugin, so "
    "changes are blocked. Run the runner's status command and show its message to the user."
)


def _read_hook_payload() -> dict[str, Any]:
    raw = sys.stdin.read()
    if not raw.strip():
        raise WorkflowError("empty hook stdin")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise WorkflowError("hook stdin is not a JSON object")
    return data


def _payload_dirs(payload: dict[str, Any]) -> list[Path]:
    """Directories the call may work in: its Cwd, the agent's cwd, the workspaces.

    The hook process itself runs in the plugin folder, so relative paths of a tool call are
    never resolved against the current directory.
    """
    ws_paths = payload.get("workspacePaths")
    raw = [payload.get("cwd"), *(ws_paths if isinstance(ws_paths, list) else [])]
    dirs = [Path(p.strip()) for p in raw if isinstance(p, str) and p.strip()]
    args = _tool_args(payload)
    for key in ("Cwd", "cwd"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            dirs = [d / val.strip() for d in dirs or [Path()]] + dirs
    return [d for d in dirs if d.is_absolute()]


def _tool_args(payload: dict[str, Any]) -> dict[str, Any]:
    tool_call = payload.get("toolCall")
    args = tool_call.get("args") if isinstance(tool_call, dict) else None
    return args if isinstance(args, dict) else {}


def _target_paths(payload: dict[str, Any], dirs: list[Path]) -> list[Path]:
    """Files named by the tool call; a relative one is taken in every candidate directory."""
    args = _tool_args(payload)
    values = [args.get(key) for key in ("Path", "path", "TargetFile")]
    return [d / v.strip() for v in values if isinstance(v, str) and v.strip() for d in dirs or [Path()]]


def _collect_candidate_roots(payload: dict[str, Any]) -> list[Path]:
    """Resolve all unique repo roots from cwd, workspacePaths, and toolCall target Path."""
    dirs = _payload_dirs(payload)
    roots: list[Path] = []
    for item in [*dirs, *(t for t in _target_paths(payload, dirs) if t.is_absolute())]:
        root = find_repo_root(item)
        if root is not None and root not in roots:
            roots.append(root)
    return roots


def _is_protected_path(target: Path) -> bool:
    """True for .truedev/, truedev.project.json, the plugin folder and the global hooks.json."""
    candidates = [target]
    if target.is_absolute():
        try:
            candidates.append(target.resolve())
        except (OSError, ValueError):
            return True
    for path in candidates:
        # Windows ignores trailing dots and spaces in a name.
        parts = [part.rstrip(". ").lower() for part in re.split(r"[\\/]+", str(path))]
        if STATE_DIR_NAME in parts or parts[-1] == PROJECT_CONFIG_FILE:
            return True
        if parts[-3:] == [".gemini", "config", "hooks.json"]:
            return True
    p_root = _plugin_root()
    return candidates[-1] == p_root or p_root in candidates[-1].parents


def _parse_runner_command(cmd_line: str) -> argparse.Namespace | None:
    """Parse a command line that is exactly one call of this installed runner, else None.

    The arguments go through the parser the runner itself uses, so the hook and the runner
    cannot disagree about what a command does.
    """
    match = RUNNER_CALL_RE.fullmatch(cmd_line)
    if match is None:
        return None
    script = Path(match["script"].strip('"'))
    try:
        if not script.is_absolute() or script.resolve() != Path(__file__).resolve():
            return None
    except (OSError, ValueError):
        return None
    argv = [arg.replace('"', "") for arg in ARGUMENT_RE.findall(match["args"])]
    try:
        with open(os.devnull, "w") as null, contextlib.redirect_stdout(null), contextlib.redirect_stderr(null):
            args = _build_parser().parse_args(argv)
    except SystemExit:
        return None
    # `hook session-start` releases the compact checkpoint: only Antigravity may call it.
    return None if args.command == "hook" else args


def _confirmation_reason(args: argparse.Namespace) -> str | None:
    """Why this runner command needs the user, or None if the agent may run it alone."""
    if getattr(args, "accept_changes", False):
        return (
            "TrueDev: approve a gate although the files changed after it was opened, or could not be "
            "checked. Confirm only if you accept that."
        )
    if (
        args.command in USER_CONFIRMED_SUBCMDS
        or getattr(args, "user_confirmed", False)
        or (args.command == "skip" and args.reason != "non-ui")
    ):
        return f"TrueDev: '{args.command}' is the user's decision. Confirm only if you made it."
    return None


def _parse_time(value: Any) -> dt.datetime | None:
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _lock_opened_at(payload: dict[str, Any], args: argparse.Namespace) -> dt.datetime | None:
    """When the gate or compact checkpoint that this command decides about was opened, if one is open."""
    dirs = _payload_dirs(payload)
    root = find_repo_root(Path(*dirs[:1], args.repo or "."))  # the checkout the runner will use
    try:
        workflows = own_workflows(root) if root else []
    except WorkflowError:
        return None  # damaged: only `abandon` works, and the user is asked about it
    opened = []
    for name, _path, state in workflows:
        if args.workflow not in (None, name) or getattr(args, "step", state["step"]) != state["step"]:
            continue
        if state["awaiting_compact"]:
            event, step = "finish", "PLAN"
        elif state["status"] == "awaiting_approval":
            event, step = "gate", state["step"]
        else:
            continue
        opened += [_parse_time(e.get("at")) for e in state["history"] if (e.get("event"), e.get("step")) == (event, step)]
    return max(filter(None, opened), default=None)


def _user_spoke_at(payload: dict[str, Any]) -> dt.datetime | None:
    """When the user last wrote or answered a question of the agent; None if the log does not tell.

    Antigravity logs every step of a conversation as a line of JSON. The answer to `ask_question`
    is the step after the call, with the text "A1: ...".
    """
    spoke, asked = None, False
    try:
        with open(str(payload.get("transcriptPath") or ""), encoding="utf-8", errors="replace") as log:
            for line in log:
                try:
                    step = json.loads(line)
                except ValueError:  # the last line may be half-written
                    continue
                if not isinstance(step, dict):
                    continue
                if step.get("type") == "PLANNER_RESPONSE":
                    asked = any(c.get("name") == "ask_question" for c in step.get("tool_calls") or [])
                answered = asked and step.get("type") == "GENERIC" and "\nA1: " in str(step.get("content"))
                if answered or (step.get("type"), step.get("source")) == ("USER_INPUT", "USER_EXPLICIT"):
                    spoke = _parse_time(step.get("created_at")) or spoke
    except OSError:
        return None
    return spoke


def _command_touches_protected(cmd_line: str) -> bool:
    low = cmd_line.lower()
    if ".gemini" in low and "hooks.json" in low:  # the global one; a project may have its own
        return True
    return any(tok in low for tok in (STATE_DIR_NAME, PROJECT_CONFIG_FILE, "truedev-agy-workflow"))


def _evaluate_pre_tool(payload: dict[str, Any]) -> dict[str, Any]:
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "deny", "reason": "TrueDev fail-closed: missing toolCall in PreToolUse payload"}
    tool_name = str(tool_call.get("name", ""))
    args = _tool_args(payload)

    if tool_name in READ_ONLY_TOOLS:
        return {"decision": "allow"}

    # The runner comes first: it checks the state itself, and `abandon` has to work on a
    # state that cannot be read.
    cmd_line = str(args.get("CommandLine", "")) if tool_name == "run_command" else ""
    runner_args = _parse_runner_command(cmd_line)
    if runner_args is not None:
        reason = _confirmation_reason(runner_args)
        if reason is None:
            return {"decision": "allow"}
        # `agy -p` does not show the question when its permission mode skips them all, so
        # a decision about an open gate also needs a word of the user that is newer than the gate.
        opened = _lock_opened_at(payload, runner_args)
        if opened:
            is_subagent = payload.get("rootConversationId") not in (None, "", payload.get("conversationId"))
            spoke = _user_spoke_at(payload)
            if is_subagent or (spoke and spoke <= opened):
                return {
                    "decision": "deny",
                    "reason": (
                        f"TrueDev: '{runner_args.command}' is the user's decision, and the user has not written "
                        "anything since this gate or checkpoint was opened. Show the evidence, end your turn and "
                        "wait for the answer."
                    ),
                }
        return {"decision": "force_ask", "reason": reason}

    roots = _collect_candidate_roots(payload)
    # The workspace may be a folder that holds the repositories. A call that names none of them
    # could mean any, so a gate in one of them counts.
    nested = [] if roots else [p.parent for d in _payload_dirs(payload) for p in d.glob(f"*/{STATE_DIR_NAME}")]
    all_wfs: list[tuple[Path, str, dict[str, Any]]] = []
    try:
        for root in [*roots, *nested]:
            for wf_name, fpath, state in active_workflows(root):
                all_wfs.append((fpath.parent.parent, wf_name, state))
    except WorkflowError as exc:
        return {"decision": "deny", "reason": f"TrueDev fail-closed: {exc}"}

    if not all_wfs:
        return {"decision": "allow"}

    # 1. Protection of .truedev/ and PLUGIN_ROOT on ALL steps of an active workflow
    if any(_is_protected_path(target) for target in _target_paths(payload, _payload_dirs(payload))):
        return {
            "decision": "deny",
            "reason": "TrueDev guard: direct edits to .truedev/, plugin files, or hooks.json are forbidden; use truedev_workflow.py.",
        }
    if "truedev_workflow.py" in cmd_line.lower() or "--user-confirmed" in cmd_line.lower():
        return {
            "decision": "deny",
            "reason": (
                "TrueDev guard: this is not a runner call the hook can check. Write it as one plain command with "
                "the literal path: no variables, brackets, pipes or single quotes, with arguments the runner "
                f"accepts. Example: {runner_command('status')}"
            ),
        }
    if _command_touches_protected(cmd_line):
        return {
            "decision": "deny",
            "reason": "TrueDev guard: shell access to .truedev/ or plugin files is forbidden.",
        }

    # 2. Gate & compact checkpoint enforcement
    gated = [
        (root, wf, st)
        for root, wf, st in all_wfs
        if st["status"] == "awaiting_approval" or st["awaiting_compact"]
    ]
    if not gated:
        return {"decision": "allow"}

    if tool_name == "manage_task" and args.get("Action") in {"list", "status"}:
        return {"decision": "allow"}

    root, wf_name, state = gated[0]
    where, advice = f"[{wf_name}]", _next_action(state)
    if root not in roots:
        where = f"[{wf_name}, checkout {root}]"
        advice += f'. Give the runner --repo "{root}" before the command'
    if state["awaiting_compact"]:
        return {
            "decision": "deny",
            "reason": f"TrueDev {where} compact checkpoint is open after PLAN. {advice}",
        }
    return {
        "decision": "deny",
        "reason": (
            f"TrueDev {where} gate '{state['step']}' is awaiting user approval. "
            f"Do not modify files or delegate until the user decides. {advice}"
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
            try:
                workflows = own_workflows(root)
            except WorkflowError:
                resp = {"decision": "continue", "reason": INVALID_STATE_MESSAGE}
                break
            for wf_name, _fpath, state in workflows:
                # In a rebase of its own branch the agent may well stop to ask which side to keep.
                if not _on_recorded_branch(root, state) and _rebasing_branch(root) != state["branch"]:
                    resp = {
                        "decision": "continue",
                        "reason": (
                            f"TrueDev [{wf_name}] branch mismatch: this workflow was started on another branch. "
                            "Run the runner's status command, then switch back or ask the user about recover."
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
        conv_id = str(payload.get("conversationId") or "").strip()
        last_input = str(payload.get("lastUserInput") or "").strip()
        # A subagent has its own conversationId and the rootConversationId of the user's session.
        is_subagent = str(payload.get("rootConversationId") or conv_id).strip() != conv_id
        lines: list[str] = []

        for root in _collect_candidate_roots(payload):
            try:
                workflows = own_workflows(root)
            except WorkflowError:
                lines.append(INVALID_STATE_MESSAGE)
                continue
            for wf_name, fpath, state in workflows:
                # Release compact checkpoint only on a non-subagent new session with user input
                if (
                    state["awaiting_compact"]
                    and conv_id
                    and state["plan_conversation_id"]
                    and conv_id != state["plan_conversation_id"]
                    and not is_subagent
                    and last_input
                ):
                    with workflow_lock(root):
                        fresh = read_json(fpath)
                        validate_state(fresh, wf_name)
                        if fresh["awaiting_compact"]:
                            fresh["awaiting_compact"] = False
                            fresh["history"].append(
                                {"at": _utc_now(), "event": "auto-release-compact", "conversationId": conv_id}
                            )
                            atomic_write_json(fpath, fresh)
                        state = fresh
                # Only known step names and a path of a strict form reach the system message.
                slice_ref = state["slice"] if SLICE_IN_CONTEXT_RE.fullmatch(state["slice"]) else "see status"
                lines.append(
                    f"TrueDev active [{wf_name}]: step={state['step']} status={state['status']} "
                    f"awaiting_compact={state['awaiting_compact']} slice={slice_ref if state['slice'] else '-'}"
                )
        if lines:
            lines.append(f"TrueDev runner, always called in this literal form: {runner_command('status')}")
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
    p_stat = sub.add_parser("status")
    p_stat.add_argument("--all-changes", action="store_true")

    p_init = sub.add_parser("init")
    p_init.add_argument("--workflow", required=True, choices=tuple(WORKFLOW_FILES))
    p_init.add_argument("--slice", default="")

    p_insp = sub.add_parser("inspect")
    p_insp.add_argument("subcommand", choices=("git-status", "git-diff", "file"))
    p_insp.add_argument("target", nargs="?")

    p_fin = sub.add_parser("finish")
    p_fin.add_argument("--step", required=True)
    p_fin.add_argument("--workflow")

    p_gate = sub.add_parser("gate")
    p_gate.add_argument("--step", required=True)
    p_gate.add_argument("--workflow")

    p_reo = sub.add_parser("reopen")
    p_reo.add_argument("--step", required=True)
    p_reo.add_argument("--workflow")
    p_reo.add_argument("--user-confirmed", action="store_true")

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
    # Windows looks for a program in the current directory first, and that is the user's project:
    # without this a git.exe lying there would run instead of the installed Git.
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    args = _build_parser().parse_args(argv)
    if args.command == "hook":
        global GIT_TIMEOUT_SECONDS
        GIT_TIMEOUT_SECONDS = 4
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
            out = cmd_status(repo_root, args.all_changes)
        elif args.command == "init":
            out = cmd_init(repo_root, args.workflow, args.slice or None)
        elif args.command == "inspect":
            out = cmd_inspect(repo_root, args.subcommand, args.target)
        elif args.command == "finish":
            out = cmd_finish(repo_root, args.step, args.workflow)
        elif args.command == "gate":
            out = cmd_gate(repo_root, args.step, args.workflow)
        elif args.command == "reopen":
            out = cmd_reopen(repo_root, args.step, args.user_confirmed, args.workflow)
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
        if "step" in out:
            out = {**out, "next_action": _next_action(out)}
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
        return 0
    except (WorkflowError, OSError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
