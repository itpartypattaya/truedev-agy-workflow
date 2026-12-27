# Changelog

## 0.4.0 — 2026-12-27

Findings carried over from TrueDev for Codex 1.3.0 to 1.3.2, and what turned up beside them. Each was reproduced here first and has a test that fails without the fix. Tested live in Antigravity CLI 1.6.4 on Windows; not in the desktop app.

### Security

- On Windows the runner no longer starts a `git.exe` that lies in the project folder. Windows looks in the current directory first, so a cloned repository could bring its own program. The hooks were not affected: they run in the plugin folder.
- `inspect git-diff` and `inspect file` name files that usually hold secrets (`.env`, keys, `credentials.json` and the like) and do not print them, also when such a file was renamed. `read_file` of the agent is not affected.

### Changed

- `approve` and `status` name the files that changed since the gate opened, up to 20; the new `status --all-changes` lists them all. A moved HEAD with the same files is told apart. Line breaks and control characters in a file name are shown escaped.
- `enforcement` in `status` no longer reads `antigravity-hooks`. The runner cannot see whether Antigravity loaded the hooks, and now says so.
- `init --slice` needs a file that exists inside the repository. A typo used to start a workflow for nothing. Workflows already started are not affected.
- `next_action` at the compact checkpoint says what to do if a new session did not release it.

### Fixed

- Changed files in a submodule no longer pass as intact. The check cannot compare them, so it now says "not checked" with the name of the submodule, and `approve` needs `--accept-changes`. The same goes for a new commit in a submodule with `ignore = all`.
- A rebase that stopped on a conflict is no longer reported as another branch. `status` advises `git rebase --continue` or `--abort`, and `Stop` stays silent. Steps still cannot move on until the rebase ends.
- `recover` and `init` are refused during a rebase. They used to bind the workflow to a branch named `HEAD`.

### Known limits

- Hiding secrets goes by the name of the file and guards against showing them by accident, no more. A copy of a secret file that did not change itself is printed, and so is one moved over a file of less than 400 bytes.
- In a submodule, files that are ignored or marked `assume-unchanged` or `skip-worktree` are not covered by the check. If Antigravity is opened in the submodule itself, the hook does not see a gate of the repository around it.

## 0.3.0 — 2026-12-26

### Added

- The agent can no longer approve its own gate in the turn that opened it, even where Antigravity does not ask for a confirmation (`agy -p` with `always-proceed`). The desktop app asks in every mode, Turbo included; the first notes of this release said otherwise. While a gate or the compact checkpoint is open, `approve`, `reopen`, `skip-compact`, `abandon` and `recover` are refused until the user has written in the conversation, or answered a question of the agent, after it was opened. A subagent can never decide.

### What you will notice

- **Every gate needs a message from you.** A request such as "do the whole slice and approve everything yourself" now stops at each gate. Any message continues the work.

### Known limits

- The hook checks that you wrote something, not what you wrote. If you ask for changes and the agent approves anyway, only the permission question of Antigravity stops it.
- The time of your message comes from the conversation log of Antigravity, whose format is not documented. If the log cannot be read, the hook asks for a confirmation, as before.

## 0.2.1 — 2026-12-26

Fixes from two independent reviews. Each one was reproduced first and has a test that fails without the fix.

### Fixed

- `recover` no longer accepts changed files. It took a new snapshot of an open gate, so `approve` then passed without `--accept-changes`. Now `recover` only rebinds the branch.
- An open gate is seen when Antigravity is opened in the folder that holds the repository. Before, a command such as `cd repo; ...` or a subagent passed.
- `inspect git-diff` shows staged changes too. It was empty after `git add`.
- Paths with brackets, `'` and `&` work in double quotes: `inspect file "src/[slug]/page.tsx"`, and the way out of a damaged state in a folder like `my app (v2)`.
- A project's own `hooks.json` can be used in commands. Only the global one in `~/.gemini/config` is protected.
- With `project-init` and `lifecycle` both active, the commands that `next_action` advises work without `--workflow`.
- A refusal caused by a gate in another checkout names the `--repo` to use.
- Only symlinks and junctions are refused as `.truedev/`, broken ones included. Other Windows reparse tags, such as those of synced folders, are accepted. This was tested with simulated tags, not in a real OneDrive folder.

### Tests

- The tool matcher in `hooks.json` and the silence of `Stop` after its own reminder are now covered: breaking either used to leave the tests green.

## 0.2.0 — 2026-12-26

The first release tested inside a live Antigravity (CLI 1.6.4 on Windows).

### Changed

- A step starts open for work, and `gate --step X` closes it. In 0.1.0 a gate opened on entering the step, so `project-init` could not write its documents. **`gate` is now required before `approve`.**
- The hook accepts only the installed runner, called by its literal absolute path as one plain command. A call through `$RUNNER` or `$env:...` is refused, and the refusal shows the right form.
- `integrity_ok` in `status` can be `null`: the tree could not be checked. `approve` then needs `--accept-changes`.
- The skills tell the agent to run runner commands one at a time. In a live run the agent sent the test command and `finish --step TEST` together and closed the step before it saw the result.

### Added

- `reopen` sends an open gate back to work, `abandon` sets a damaged or unwanted workflow aside.
- Every command says in `next_action` what the workflow is waiting for.

### Fixed

- Every decision of the user asks for a confirmation, whatever the order of the flags.
- A state file from another repository is validated, and its free text does not reach the system message.
- Linked worktrees do not touch each other's state.
- A subagent is recognized by `rootConversationId`, the field that Antigravity sends. The previous check looked for a field that does not exist.
- On another branch `status` advises switching back or `recover`, not an `approve` that would be refused.

### Known limits

- With `--dangerously-skip-permissions` or `toolPermission: "always-proceed"` `agy -p` does not show the confirmation the hook asks for. See "What it does not promise" in the README.

## 0.1.0 — 2026-12-07

Initial release.
