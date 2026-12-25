# Changelog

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
