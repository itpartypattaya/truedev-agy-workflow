# Changelog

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

- With `--dangerously-skip-permissions` or `toolPermission: "always-proceed"` Antigravity does not show the confirmation the hook asks for. See "What it does not promise" in the README.

## 0.1.0 — 2026-12-07

Initial release.
