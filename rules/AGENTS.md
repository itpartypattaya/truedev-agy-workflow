# TrueDev Workflow Rules (Antigravity)

> Apply these rules **ONLY** when the current repository contains `.truedev/` (`project-init.json` or `lifecycle.json`) or when the user explicitly invokes `project-init` or `lifecycle`. Do not apply to unrelated repositories.

1. Never edit, create, or delete anything inside `.truedev/`, `truedev.project.json`, or the plugin directory directly — always use `scripts/truedev_workflow.py`.
2. At any user gate (`awaiting_approval`) or `awaiting_compact`, stop, present the evidence/artifact, state the exact next step, and wait for explicit user confirmation naming what is approved.
3. Never pass `--user-confirmed` unless the user explicitly confirmed that specific action in the current conversation.
4. During an open gate, use `read_file` or `truedev_workflow.py inspect git-status|git-diff|file` instead of raw git or shell file commands.
