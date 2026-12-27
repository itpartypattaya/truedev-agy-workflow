---
name: lifecycle
description: Walk one slice through CONTEXT_CHECK, SCOPE, PLAN, COMPONENTS, IMPLEMENT, TEST, VERIFY, REVIEW, DOCUMENT, and CLOSE with fail-closed user gates and tree integrity checks.
---

# TrueDev `lifecycle` (Antigravity)

`<RUNNER>` is the absolute path of `scripts/truedev_workflow.py` in this plugin: `../../scripts/truedev_workflow.py` from the folder of this file. Write that path out in full, in double quotes, and give every command as one plain line: no variables (`$RUNNER`, `$env:...`), brackets, pipes or single quotes, or the hook refuses it. `python3` and `py -3` work as well. If a command is refused, the refusal shows the exact form to use.

## Flow

`CONTEXT_CHECK → SCOPE (gate) → PLAN → [compact checkpoint] → COMPONENTS (gate, or skip --reason non-ui) → IMPLEMENT → TEST → VERIFY (gate) → REVIEW (gate) → DOCUMENT → CLOSE (gate)`

Every step starts `in_progress`: files can be changed. A step without a gate ends with `finish`. A gate step ends with `gate` (the work is done, files are locked, the user decides) and then `approve`. The `next_action` field in the output of every command says what the workflow is waiting for.

Run runner commands one at a time, never in one batch with other tool calls: read the result, then decide on the next one. `finish` and `gate` say that the work is done, so they come after its result, not together with it. For example, run the tests, read their output, and only then `finish --step TEST`.

The hooks of this plugin refuse changes at an open gate, but the runner cannot see whether Antigravity loaded them. Stop at a gate by yourself, and if an edit goes through at an open gate, tell the user.

## Procedure

1. Run `python "<RUNNER>" status` (and `python "<RUNNER>" detect` if starting fresh). Ensure `.truedev/` is listed in `.gitignore`.
2. To start a slice, whose file has to exist already (written by `project-init`, or by you with the user):
   `python "<RUNNER>" init --workflow lifecycle --slice docs/plan/slice-001-example.md`
3. At `CONTEXT_CHECK`, inspect the slice and codebase, then run `python "<RUNNER>" finish --step CONTEXT_CHECK`.
4. At `SCOPE`, write the agreed scope into the slice, then go through the gate (step 8).
5. At `PLAN`, write the implementation plan inside the slice or plan doc, then run `python "<RUNNER>" finish --step PLAN`.
   - This opens the compact checkpoint, so that implementation does not carry the planning context. Changes are blocked until it is released.
   - Read `next_action`. If it says that a new session releases the checkpoint, ask the user to open one or to run `/compact`. If it says the checkpoint will NOT be released by itself, a new session is not enough.
   - After `/compact`, or whenever the checkpoint is still open, run `python "<RUNNER>" skip-compact --user-confirmed` with the user's consent.
6. At `COMPONENTS`: if the slice has no UI components, run `python "<RUNNER>" skip --step COMPONENTS --reason non-ui` before opening the gate. Otherwise build the components, then go through the gate.
7. At `IMPLEMENT`, `TEST` and `DOCUMENT`: do the work, then `finish` the step. At `VERIFY` run the checks, at `REVIEW` review the diff and fix what you find, at `CLOSE` finish the paperwork: all three end with a gate.
8. At every gate step (`SCOPE`, `COMPONENTS`, `VERIFY`, `REVIEW`, `CLOSE`):
   - Do the work of the step first. Then run `python "<RUNNER>" gate --step SCOPE` (with the current step).
   - Present the exact evidence (test output, `python "<RUNNER>" inspect git-status`, `python "<RUNNER>" inspect git-diff`). If the diff has `hidden_files`, name them to the user: they changed, but hold secrets.
   - End your turn and wait for explicit user approval naming the gate. The hook refuses any decision about the gate until the user has written after it was opened, even if they told you beforehand to approve it yourself.
   - Approved: `python "<RUNNER>" approve --step SCOPE --user-confirmed`. Antigravity asks the user to confirm the command.
   - The user wants changes: `python "<RUNNER>" reopen --step SCOPE --user-confirmed`, make them, then run `gate` again.
   - `approve` refuses if files changed after the gate was opened, or if that could not be checked. Tell the user the reason and which files the refusal names (`status --all-changes` lists them all); add `--accept-changes` only if they accept it.

## When something is stuck

- Another branch is checked out: switch back, or, with the user's consent, `python "<RUNNER>" recover --user-confirmed` binds the workflow to the current branch. It does not accept changed files: `approve` still checks them.
- A rebase stopped on a conflict: `next_action` says so. Resolve it and run `git rebase --continue`, or `git rebase --abort` with the user's consent; do not run `recover`. At an open gate or compact checkpoint the hook refuses these commands, so ask the user to run them in their own terminal.
- The state file is damaged, or the slice is given up: with the user's consent, `python "<RUNNER>" abandon --workflow lifecycle --user-confirmed` moves the state to `.truedev/archive/`.
- `next_action` says that the gate was opened by version 0.1.0: follow it. That version opened gates before the work of the step could be done.
