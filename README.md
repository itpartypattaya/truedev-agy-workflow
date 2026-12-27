# TrueDev Workflow for Antigravity

**English** | [Русский](README.ru.md)

An Antigravity plugin that keeps the agent from running ahead of you. It splits a specification into small slices and walks each one through fixed steps. At the key points the agent has to stop: until you approve, the plugin's hooks refuse its edits and commands. Inspired by [truedev-codex-workflow](https://github.com/itpartypattaya/truedev-codex-workflow), built for Antigravity's plugins and hooks.

## Quick start

```powershell
agy plugin install https://github.com/itpartypattaya/truedev-agy-workflow
```

Open a new Antigravity session in your Git repository, add `.truedev/` to its `.gitignore`, and ask in plain words:

> Use the project-init skill for SPEC.md.

> Use the lifecycle skill for docs/plan/slice-001-example.md.

The agent works up to the first gate, shows what it has done and waits. Reply "I approve SCOPE" or say what to change. Antigravity then asks you to confirm the runner's `approve` command: that click is your signature.

## What you get

| Component | What it does |
| --- | --- |
| `project-init` skill | Turns a specification into requirements, PRD, architecture, plan, and dependency-ordered slices (`docs/plan/slice-NNN-*.md`) |
| `lifecycle` skill | Walks one slice through 10 steps (`CONTEXT_CHECK → SCOPE → PLAN → COMPONENTS → IMPLEMENT → TEST → VERIFY → REVIEW → DOCUMENT → CLOSE`) with 5 user gates |
| Antigravity hooks (`hooks.json`) | Fail-closed `PreToolUse` guard; `Stop` and `SessionStart` reminders. All return `exit 0` + JSON |
| Python runner (`scripts/truedev_workflow.py`) | Stdlib-only state machine with file locks, `.gitignore` enforcement, safe `inspect` subcommands, and `GIT_INDEX_FILE` + `write-tree` integrity checks |
| Scoped rules (`rules/AGENTS.md`) | Active only when `.truedev/` exists or when `project-init` / `lifecycle` is invoked |

## How it works in Antigravity

### Architecture & Enforcement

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
        direction LR
        I1["INPUT_VALIDATION"] --> I2["PRD (gate)"] --> I3["ARCHITECTURE (gate)"] --> I4["PLANNING (gate)"] --> I5["DECOMPOSITION (gate)"] --> I6["FINALIZE (gate)"]
    end

    subgraph SlicePlan["lifecycle: Plan & Gate (per slice)"]
        direction LR
        L1["CONTEXT_CHECK"] --> L2["SCOPE (gate)"] --> L3["PLAN"] --> L4{"Compact"} --> L5["COMPONENTS (gate / skip)"]
    end

    subgraph SliceExec["lifecycle: Build, Verify & Close"]
        direction LR
        L6["IMPLEMENT"] --> L7["TEST"] --> L8["VERIFY (gate)"] --> L9["REVIEW (gate)"] --> L10["DOCUMENT"] --> L11["CLOSE (gate)"] --> L12["Archive"]
    end

    Init -->|"docs/plan/slice-NNN-*.md"| SlicePlan
    SlicePlan --> SliceExec
```

### Gate Protection & Tree Integrity

```mermaid
sequenceDiagram
    participant U as User
    participant A as Antigravity Agent
    participant H as PreToolUse Hook
    participant R as truedev_workflow.py

    A->>R: gate --step X (the work of the step is done)
    R->>R: Record head_sha + tree_sha
    A->>H: edit_file / write_file / mcp_* (while gate open)
    H->>R: Check .truedev/, PLUGIN_ROOT, gate state
    R-->>H: Gate open -> exit 0 + {"decision": "deny"}
    H-->>A: Tool blocked

    A->>U: Present evidence & ask for explicit approval
    U-->>A: Approves gate
    A->>H: run_command: truedev_workflow.py approve --step X --user-confirmed
    H-->>U: decision: "force_ask" (UI confirmation)
    U-->>R: Confirmed
    R->>R: Verify head_sha + tree_sha (temp GIT_INDEX_FILE)
    R-->>A: Advance to next step
```

- **Work first, then the gate**: every step starts `in_progress`, when files can be changed. `gate --step X` says the work of a gate step is done, records the tree and locks changes. `approve` moves on; `reopen` sends the step back to work. Both need the user.
- **Fail-closed `PreToolUse` (`exit 0` + `{"decision": "deny"}`)**: In Antigravity, non-zero hook exit codes fail open. On any gate, compact checkpoint, or hook error, `PreToolUse` exits `0` with `decision: "deny"`. `Stop` and `SessionStart` only remind: if they fail, they stay silent.
- **Tool coverage**: Intercepts file edits (`edit_file`, `write_file`), shell commands (`run_command`), subagents/swarms (`invoke_subagent`, `define_subagent`, `send_message`, `post_message`, `swarm`, `run_workflow`), background tasks/schedules (`manage_task`, `schedule`), eager/lazy MCP (`call_mcp_tool`, `mcp_.*`), image generation, and browser actions.
- **User decisions are asked for in the UI** (except in headless runs that skip all questions, see below): `approve`, `reopen`, `skip-compact`, `abandon`, `recover`, any `--user-confirmed` or `--accept-changes`, and `skip` with a reason other than `non-ui` return `force_ask`. The hook reads the command with the runner's own parser and accepts only this installed script, called by its literal absolute path.
- **A decision needs your word**: while a gate or the compact checkpoint is open, these commands are refused until you have written in the conversation, or answered a question of the agent, after it was opened. A subagent can never decide. The hook reads the time from the conversation log of Antigravity (`transcriptPath`); if it cannot, it asks for the confirmation as usual.
- **State & plugin protection**: While a workflow is active, direct edits to `.truedev/`, `truedev.project.json`, `PLUGIN_ROOT`, or `~/.gemini/config/hooks.json` are blocked on **every** step, not only when a gate is open.
- **Checked state file**: `.truedev/*.json` may come from somebody else's repository, so its fields are checked and none of its free text reaches a system message. A damaged file blocks changes; `abandon --user-confirmed` sets it aside.
- **Multi-workspace & worktree aware**: The guard looks for `.truedev/` across `cwd`, `workspacePaths`, target `Path` arguments, and linked `git worktree` checkouts, so an open gate covers all of them. If the workspace is a folder that holds several repositories, a call that names none of them is refused while a gate is open in one of them. Commands, `Stop` and `SessionStart` work only with the checkout they run in.
- **Bound to a branch**: `finish`, `gate`, `approve`, `reopen` and `skip` refuse on a branch other than the one the workflow was started on; `recover --user-confirmed` rebinds it. A rebase of that branch that stopped on a conflict is not another branch: `status` advises `git rebase --continue` or `--abort`, and `recover` waits until the rebase ends. At an open gate the hook refuses these Git commands to the agent, so end the rebase in your own terminal. `recover` does not accept changed files: if they differ from the snapshot of an open gate, `approve` still needs `--accept-changes`.
- **Compact checkpoint after `PLAN`**: Sets `awaiting_compact = true` and blocks changes. Release it with `skip-compact --user-confirmed` after `/compact`. A new non-subagent session releases it by itself only if Antigravity passed `ANTIGRAVITY_CONVERSATION_ID` to the `finish --step PLAN` command; the output of that command says which case it is. The release is the work of the `SessionStart` hook: if the checkpoint is still open in the new session, the hook did not run, and `skip-compact` is the way out.
- **Tree integrity check**: Captures `head_sha` + `tree_sha` via a temporary `GIT_INDEX_FILE` and `git write-tree` when a gate opens; `approve` refuses to pass if anything changed, or if the tree could not be checked (`integrity_ok: null` in `status`), unless `--accept-changes` is explicitly passed. The refusal and `status` name the changed files, up to 20; `status --all-changes` lists them all. If only HEAD moved and the files are the same, they say so. Ignored files are not covered, and of a nested repository or submodule only its commit is recorded: if the files in it have changes, before or after the gate opened, the check says "not checked" and names it, and `approve` needs `--accept-changes`. In a submodule, files that are ignored or marked `assume-unchanged` or `skip-worktree` are not covered. Hashing leaves unreferenced objects in `.git/objects`; `git gc` prunes them later.

### What it does not promise

This is a guard against an agent that drifts, not a sandbox. Between gates the agent has an ordinary shell and could reach the state in roundabout ways; at an open gate the hook sees only what Antigravity sends it. If the hook cannot start or takes longer than 15 seconds, Antigravity lets the tool run.

The runner cannot see whether Antigravity loaded the hooks, and `status` says so in `enforcement`. Without them nothing refuses an edit at an open gate; the runner still keeps the order of steps, and `approve` still notices changed files. To check, ask the agent to edit any file at an open gate: the refusal has to name `TrueDev`.

If Antigravity is opened in a submodule itself, the hook does not see a gate that is open in the repository around it, and lets the edit pass.

`inspect git-diff` and `inspect file` do not print files that usually hold secrets, such as `.env`, `*.pem`, `credentials.json` or `secrets/`: they name the file and hide its content, also when it was renamed in the diff. Templates such as `.env.example` are shown. This goes by the name and covers only the `inspect` commands: the agent can still open such a file with `read_file`.

The hook sees one call at a time. If the agent sends `gate` or `finish --step PLAN` in one batch with an edit, the edit may pass before the lock is set; the skills tell it to run runner commands one by one. The plugin cannot guard work on its own source: it protects its own folder.

**Where nobody is asked.** The headless mode `agy -p` with `--dangerously-skip-permissions` or `"toolPermission": "always-proceed"` runs `approve --user-confirmed` without a question, although the hook demands one. An open gate still blocks edits and commands there, and the agent cannot approve it in the turn that opened it: the hook refuses until you have written something after that. But it does not read what you wrote: if you ask for changes and the agent approves anyway, only the question would stop it. The desktop app shows the question in Turbo mode too: Turbo runs ordinary commands without asking, but not the decisions about a gate.

### What was tested live

Versions 0.2.0 to 0.3.0 were run inside Antigravity CLI 1.6.4 on Windows, with Gemini models:

- a slice from start to archive, with the compact checkpoint released by a new session, and `project-init` through its first two gates;
- at an open gate: writing and editing files, shell commands, a branch switch, a subagent and a direct edit of `.truedev/` were all refused, reading was allowed;
- the confirmation of `approve`: "Deny" leaves the gate closed, and there is no "always allow" choice;
- the `Stop` reminder on another branch, and hooks inside a subagent;
- a gate seen from the parent folder, and `recover` followed by `approve` with changed files (refused);
- with `always-proceed`: `approve` in the turn that opened the gate (refused), and after the next message (done).

The changes after 0.3.0 were run in the same CLI, on throwaway repositories:

- `init` with a missing slice (refused), a write and a command at an open gate (refused), `approve` in the turn that opened the gate (refused);
- files changed behind the agent: `status` and `approve` named them, `inspect` hid the content of `.env`;
- a change only inside a submodule: `approve` refused with "not checked", and passed with `--accept-changes`;
- a rebase stopped on a conflict: the right advice, a refused `recover`, no `Stop` reminder, and the work went on after `git rebase --continue`;
- the compact checkpoint blocked a write and was released by a new session.

In the desktop app 2.43.1 on Windows, versions 0.2.1 and 0.3.0:

- at an open gate, writing and editing a file, a command and a subagent were refused, reading was allowed;
- when questions are on, `approve` shows the plugin's explanation and only a one-time "yes"; unanswered, it waited, and a refusal left the gate closed;
- in Turbo mode with version 0.3.0: `approve` in the turn that opened the gate was refused; after a message, or an answer to a question of the agent, the app still showed the confirmation and waited for it.

Not tested live: the changes after 0.3.0 in the desktop app, the IDE, macOS and Linux, MCP and browser tools at an open gate. The unit tests send recorded forms of the payload to the hook; they do not start Antigravity.

## Requirements

- Antigravity with plugin & hook support
- Git
- Python 3.9+ (standard library only, no third-party dependencies), available as `python` or `python3`
- Tested on Windows. The hooks also try `python3`, so macOS and Linux should work, but nobody has tested them there yet
- Paths without shell characters such as `$`, `%`, `!`, `;`, `{` and backticks, for the plugin and for the arguments of the runner: the hook refuses such a command

## Install and update

```powershell
agy plugin install https://github.com/itpartypattaya/truedev-agy-workflow
```

The same command updates the plugin: it replaces the installed copy. Start a new Antigravity session afterwards, so the hooks, skills and rules load. Check with `agy plugin list`; remove with `agy plugin uninstall truedev-agy-workflow`.

To work on the plugin itself, clone it and link the folder instead:

```powershell
git clone https://github.com/itpartypattaya/truedev-agy-workflow.git "$HOME\Documents\truedev-agy-workflow"
New-Item -ItemType Junction -Path "$HOME\.gemini\config\plugins\truedev-agy-workflow" -Target "$HOME\Documents\truedev-agy-workflow"
```

## Runner commands

`<RUNNER>` is the literal absolute path of the script, for example `C:\Users\<you>\.gemini\config\plugins\truedev-agy-workflow\scripts\truedev_workflow.py`. While a workflow is active, the hook accepts the runner only as one plain command with that path in double quotes: no variables, brackets, pipes or single quotes. `python3` and `py -3` work as well, and `--repo "<path>"` may stand before the command.

```text
python "<RUNNER>" detect
python "<RUNNER>" status
python "<RUNNER>" status --all-changes
python "<RUNNER>" init --workflow project-init
python "<RUNNER>" init --workflow lifecycle --slice docs/plan/slice-001-example.md
python "<RUNNER>" inspect git-status
python "<RUNNER>" inspect git-diff
python "<RUNNER>" inspect file docs/PRD.md
python "<RUNNER>" finish --step CONTEXT_CHECK
python "<RUNNER>" gate --step SCOPE
python "<RUNNER>" approve --step SCOPE --user-confirmed
python "<RUNNER>" reopen --step SCOPE --user-confirmed
python "<RUNNER>" skip --step COMPONENTS --reason non-ui
python "<RUNNER>" skip-compact --user-confirmed
python "<RUNNER>" recover --user-confirmed
python "<RUNNER>" abandon --workflow lifecycle --user-confirmed
```

## Updating from 0.1.0

Version 0.1.0 opened a gate on entering a step, before its document could be written. A workflow it left at such a gate stays locked, and `status` shows in `next_action` how to go on: if the work of the step is missing, `reopen --step X --user-confirmed`, do it, then `gate --step X`; if it is there, `approve` as usual. All changes are in the [changelog](CHANGELOG.md).

## Tests

```powershell
python -m unittest discover -s tests -v
agy plugin validate . --strict
```

## License

[MIT](LICENSE).
