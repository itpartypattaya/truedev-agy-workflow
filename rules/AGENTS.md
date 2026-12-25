# TrueDev Workflow Rules (Antigravity)

> Apply these rules **ONLY** when the current repository contains `.truedev/` (`project-init.json` or `lifecycle.json`) or when the user explicitly invokes `project-init` or `lifecycle`. Do not apply to unrelated repositories.

1. Never edit, create, or delete anything inside `.truedev/`, `truedev.project.json`, or the plugin directory directly. The state in `.truedev/` changes only through `scripts/truedev_workflow.py`; `truedev.project.json` is the user's.
2. Do the work of a gate step first, then run `gate --step <STEP>`. At an open user gate (`awaiting_approval`) or `awaiting_compact`, stop, present the evidence/artifact, state the exact next step, and wait for explicit user confirmation naming what is approved.
3. Never pass `--user-confirmed` unless the user explicitly confirmed that specific action in the current conversation, after the gate was opened.
4. During an open gate, use `read_file` or `truedev_workflow.py inspect git-status|git-diff|file` instead of raw git or shell file commands. To change anything, get the user's consent and run `reopen --step <STEP> --user-confirmed`.
5. Call the runner as one plain command with its literal absolute path in double quotes, without variables, brackets or pipes: the hook refuses anything else. One runner command at a time, never in one batch with other tool calls, and `finish` or `gate` only after you have seen the result of the work.
