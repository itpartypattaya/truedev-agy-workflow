---
name: project-init
description: Turn a specification into requirements, PRD, architecture decisions, phases, and dependency-ordered slices (`docs/plan/slice-NNN-*.md`) with user gates at every major milestone.
---

# TrueDev `project-init` (Antigravity)

`<RUNNER>` is the absolute path of `scripts/truedev_workflow.py` in this plugin: `../../scripts/truedev_workflow.py` from the folder of this file. Write that path out in full, in double quotes, and give every command as one plain line: no variables (`$RUNNER`, `$env:...`), brackets, pipes or single quotes, or the hook refuses it. `python3` and `py -3` work as well. If a command is refused, the refusal shows the exact form to use.

## Flow

`INPUT_VALIDATION → PRD → ARCHITECTURE → PLANNING → DECOMPOSITION → FINALIZE`

Steps with a user gate: `PRD`, `ARCHITECTURE`, `PLANNING`, `DECOMPOSITION`, `FINALIZE`. Each starts `in_progress`, so its document can be written; `gate` then locks the files and waits for the user.

Run runner commands one at a time, never in one batch with other tool calls: read the result, then decide on the next one. `finish` and `gate` say that the work is done, so they come after its result, not together with it.

The hooks of this plugin refuse changes at an open gate, but the runner cannot see whether Antigravity loaded them. Stop at a gate by yourself, and if an edit goes through at an open gate, tell the user.

## Procedure

1. Run `python "<RUNNER>" detect` and `python "<RUNNER>" status` first. Ensure `.truedev/` is listed in `.gitignore`.
2. Initialize if not active:
   `python "<RUNNER>" init --workflow project-init`
3. At `INPUT_VALIDATION`, read the specification/repo, list ambiguities/risks, and run `python "<RUNNER>" finish --step INPUT_VALIDATION`.
4. At each gate step (`PRD`, `ARCHITECTURE`, `PLANNING`, `DECOMPOSITION`, `FINALIZE`):
   - Draft or update the corresponding doc (`docs/PRD.md`, `docs/ARCHITECTURE.md`, `docs/PLAN.md`, `docs/plan/slice-NNN-*.md`).
   - Run `python "<RUNNER>" gate --step PRD` (with the current step). From here on files are locked.
   - Stop and present a concise summary + file path to the user. Wait for explicit approval naming the step/document. The hook refuses any decision about the gate until the user has written after it was opened, even if they told you beforehand to approve it yourself.
   - Approved: `python "<RUNNER>" approve --step PRD --user-confirmed`. Antigravity asks the user to confirm the command.
   - The user wants changes: `python "<RUNNER>" reopen --step PRD --user-confirmed`, make them, then run `gate` again.
   - `approve` refuses if files changed after the gate was opened, or if that could not be checked. Tell the user the reason and which files the refusal names (`status --all-changes` lists them all); add `--accept-changes` only if they accept it.
5. When `FINALIZE` is approved, `project-init.json` is archived automatically and slices are ready for `lifecycle`.

The `next_action` field in the output of every command says what the workflow is waiting for. If it says that the gate was opened by version 0.1.0, follow it: that version opened gates before the document could be written. A damaged state, or a plan that is given up, is set aside with the user's consent: `python "<RUNNER>" abandon --workflow project-init --user-confirmed`.
