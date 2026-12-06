---
name: project-init
description: Turn a specification into requirements, PRD, architecture decisions, phases, and dependency-ordered slices (`docs/plan/slice-NNN-*.md`) with user gates at every major milestone.
---

# TrueDev `project-init` (Antigravity)

Runner path:
`python "$env:USERPROFILE\.gemini\config\plugins\truedev-agy-workflow\scripts\truedev_workflow.py"`

## Flow

`INPUT_VALIDATION → PRD → ARCHITECTURE → PLANNING → DECOMPOSITION → FINALIZE`

User gates (`awaiting_approval`): `PRD`, `ARCHITECTURE`, `PLANNING`, `DECOMPOSITION`, `FINALIZE`.

## Procedure

1. Run `detect` and `status` first. Ensure `.truedev/` is listed in `.gitignore`.
2. Initialize if not active:
   `python "<RUNNER>" init --workflow project-init`
3. At `INPUT_VALIDATION`, read the specification/repo, list ambiguities/risks, and run `finish --step INPUT_VALIDATION` to open the `PRD` gate.
4. At each gate (`PRD`, `ARCHITECTURE`, `PLANNING`, `DECOMPOSITION`, `FINALIZE`):
   - Draft or update the corresponding doc (`docs/PRD.md`, `docs/ARCHITECTURE.md`, `docs/PLAN.md`, `docs/plan/slice-NNN-*.md`).
   - Stop and present a concise summary + file path to the user.
   - Wait for explicit approval naming the step/document.
   - Only after explicit approval, run `approve --step <STEP> --user-confirmed`.
5. When `FINALIZE` is approved, `project-init.json` is archived automatically and slices are ready for `lifecycle`.
