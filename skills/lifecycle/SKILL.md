---
name: lifecycle
description: Walk one slice through CONTEXT_CHECK, SCOPE, PLAN, COMPONENTS, IMPLEMENT, TEST, VERIFY, REVIEW, DOCUMENT, and CLOSE with fail-closed user gates and tree integrity checks.
---

# TrueDev `lifecycle` (Antigravity)

Runner path:
`python "$env:USERPROFILE\.gemini\config\plugins\truedev-agy-workflow\scripts\truedev_workflow.py"`

## Flow

`CONTEXT_CHECK → SCOPE (gate) → PLAN → [compact checkpoint] → COMPONENTS (gate, or skip --reason non-ui) → IMPLEMENT → TEST → VERIFY (gate) → REVIEW (gate) → DOCUMENT → CLOSE (gate)`

## Procedure

1. Run `status` (and `detect` if starting fresh).
2. To start a slice:
   `python "<RUNNER>" init --workflow lifecycle --slice docs/plan/slice-001-example.md`
3. At `CONTEXT_CHECK`, inspect the slice and codebase, then run `finish --step CONTEXT_CHECK` (opens `SCOPE` gate).
4. At `PLAN`, write the implementation plan inside the slice or plan doc, then run `finish --step PLAN`.
   - This opens `awaiting_compact = true` so implementation does not carry the planning context.
   - Ask the user to either open a **new session** (which auto-releases the checkpoint on the first user turn) or run `/compact` followed by `skip-compact --user-confirmed`.
5. At `COMPONENTS`: if the slice has no UI components, run `skip --step COMPONENTS --reason non-ui`; otherwise wait for explicit user approval.
6. At `IMPLEMENT` and `TEST`: write code and tests (`run_command`, `edit_file`, `write_file`), run `finish --step IMPLEMENT`, then `finish --step TEST` (opens `VERIFY` gate).
7. At every gate (`SCOPE`, `COMPONENTS`, `VERIFY`, `REVIEW`, `CLOSE`):
   - Present the exact evidence (test output, `inspect git-status`, `inspect git-diff`).
   - Stop and wait for explicit user approval naming the gate.
   - Run `approve --step <STEP> --user-confirmed` (never modify files after opening a gate; if legitimate edits happened, ask the user before `--accept-changes`).
