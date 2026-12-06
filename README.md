# TrueDev Workflow for Antigravity

**English** | [Русский](README.ru.md)

A native Antigravity plugin that keeps long engineering and product tasks from drifting. Inspired by [truedev-codex-workflow](https://github.com/itpartypattaya/truedev-codex-workflow), built natively for Antigravity's plugin loader, camelCase hook contracts, and tool set.

## What you get

| Component | What it does |
| --- | --- |
| `project-init` skill | Turns a specification into requirements, PRD, architecture, plan, and dependency-ordered slices (`docs/plan/slice-NNN-*.md`) |
| `lifecycle` skill | Walks one slice through 10 steps (`CONTEXT_CHECK → SCOPE → PLAN → COMPONENTS → IMPLEMENT → TEST → VERIFY → REVIEW → DOCUMENT → CLOSE`) with 5 user gates |
| Antigravity hooks (`hooks.json`) | Fail-closed `PreToolUse`, `Stop`, and `SessionStart` guards returning `exit 0` + JSON |
| Python runner (`scripts/truedev_workflow.py`) | Stdlib-only state machine with file locks, `.gitignore` enforcement, safe `inspect` subcommands, and `GIT_INDEX_FILE` + `write-tree` integrity checks |
| Scoped rules (`rules/AGENTS.md`) | Active only when `.truedev/` exists or when `project-init` / `lifecycle` is invoked |

## How it works in Antigravity

### Architecture & Fail-Closed Enforcement

```mermaid
flowchart LR
    A["Antigravity Agent"] -->|"Tool call"| H1["PreToolUse Hook"]
    A -->|"Turn end"| H2["Stop Hook"]
    A -->|"New session"| H3["SessionStart Hook"]

    H1 -->|"stdin JSON (exit 0 + allow/deny/force_ask)"| R["truedev_workflow.py"]
    H2 -->|"stdin JSON (exit 0 + continue/{})"| R
    H3 -->|"stdin JSON (exit 0 + injectSteps)"| R

    R -->|"File lock + atomic write"| S[".truedev/ (project-init.json, lifecycle.json)"]
    R -->|"Temp GIT_INDEX_FILE + write-tree"| G["Git Working Tree & HEAD"]
```

### Workflow & User Gates

```mermaid
flowchart TD
    subgraph Init["project-init (once per spec)"]
        I1["INPUT_VALIDATION"] --> I2["PRD (gate)"]
        I2 --> I3["ARCHITECTURE (gate)"]
        I3 --> I4["PLANNING (gate)"]
        I4 --> I5["DECOMPOSITION (gate)"]
        I5 --> I6["FINALIZE (gate)"]
    end

    I6 -->|"docs/plan/slice-NNN-*.md"| L1

    subgraph Slice["lifecycle (per slice)"]
        L1["CONTEXT_CHECK"] --> L2["SCOPE (gate)"]
        L2 --> L3["PLAN"]
        L3 --> L4{"Compact Checkpoint"}
        L4 -->|"New session or skip-compact"| L5["COMPONENTS (gate / skip non-ui)"]
        L5 --> L6["IMPLEMENT"]
        L6 --> L7["TEST"]
        L7 --> L8["VERIFY (gate)"]
        L8 --> L9["REVIEW (gate)"]
        L9 --> L10["DOCUMENT"]
        L10 --> L11["CLOSE (gate)"]
        L11 --> L12["Archive to .truedev/archive/"]
    end
```

### Gate Protection & Tree Integrity

```mermaid
sequenceDiagram
    participant U as User
    participant A as Antigravity Agent
    participant H as PreToolUse Hook
    participant R as truedev_workflow.py

    A->>H: edit_file / write_file / mcp_* (while gate open)
    H->>R: Check .truedev/, PLUGIN_ROOT, gate state
    R-->>H: Gate open -> exit 0 + {"decision": "deny"}
    H-->>A: Tool blocked

    A->>U: Present evidence & ask for explicit approval
    U-->>A: Approves gate
    A->>H: run_command: truedev_workflow.py approve --user-confirmed
    H-->>U: decision: "force_ask" (UI confirmation)
    U-->>R: Confirmed
    R->>R: Verify head_sha + tree_sha (temp GIT_INDEX_FILE)
    R-->>A: Advance to next step
```

- **Fail-closed `PreToolUse` (`exit 0` + `{"decision": "deny"}`)**: In Antigravity, non-zero hook exit codes fail open. On any gate, compact checkpoint, or hook error, `PreToolUse` exits `0` with `decision: "deny"`.
- **Full tool & bypass coverage**: Intercepts file edits (`edit_file`, `write_file`), shell commands (`run_command`), subagents/swarms (`invoke_subagent`, `define_subagent`, `send_message`, `post_message`, `swarm`, `run_workflow`), background tasks/schedules (`manage_task`, `schedule`), eager/lazy MCP (`call_mcp_tool`, `mcp_.*`), image generation, and browser actions.
- **Unconditional state & plugin protection**: Direct edits to `.truedev/`, `truedev.project.json`, `PLUGIN_ROOT`, or `~/.gemini/config/hooks.json` are blocked on **every** step, not only when a gate is open.
- **Multi-workspace & worktree aware**: Resolves `.truedev/` across `cwd`, `workspacePaths`, target `Path` arguments, and linked `git worktree` checkouts.
- **Compact checkpoint after `PLAN`**: Sets `awaiting_compact = true` and records `plan_conversation_id`. Opens a fresh non-subagent session (auto-released by `SessionStart` on first user input) or releases manually after `/compact` with `skip-compact --user-confirmed`.
- **Tree integrity check**: Captures `head_sha` + `tree_sha` via a temporary `GIT_INDEX_FILE` and `git write-tree` when a gate opens; `approve` refuses to pass if anything changed unless `--accept-changes` is explicitly passed.

## Requirements

- Antigravity with plugin & hook support
- Git
- Python 3.9+ (standard library only, no third-party dependencies)

## Install

Clone and link (or copy) into Antigravity's global plugins directory (`~/.gemini/config/plugins/`):

```powershell
git clone https://github.com/itpartypattaya/truedev-agy-workflow.git "$HOME\Documents\truedev-agy-workflow"
New-Item -ItemType Junction -Path "$HOME\.gemini\config\plugins\truedev-agy-workflow" -Target "$HOME\Documents\truedev-agy-workflow"
agy plugin validate "$HOME\.gemini\config\plugins\truedev-agy-workflow" --strict
```

Start a new Antigravity session so the hooks, skills, and rules load.

## Runner commands

```powershell
$RUNNER = "$HOME\.gemini\config\plugins\truedev-agy-workflow\scripts\truedev_workflow.py"

python $RUNNER detect
python $RUNNER status
python $RUNNER init --workflow project-init
python $RUNNER init --workflow lifecycle --slice docs/plan/slice-001-example.md
python $RUNNER inspect git-status
python $RUNNER inspect git-diff
python $RUNNER finish --step CONTEXT_CHECK
python $RUNNER approve --step SCOPE --user-confirmed
python $RUNNER skip --step COMPONENTS --reason non-ui
python $RUNNER skip-compact --user-confirmed
```

## Tests

```powershell
python -m unittest discover -s tests -v
agy plugin validate . --strict
```
