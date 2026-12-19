---
name: interpeer
description: Quick cross-AI peer review — auto-detects host agent and calls the other for a second opinion
argument-hint: "[files or description to review]"
---

# Cross-AI Peer Review

Get a quick second opinion from the other AI.

## Arguments

<review_target> #$ARGUMENTS </review_target>

**If empty:** Review the most recently changed files (`git diff --name-only HEAD~1..HEAD`).

## Execution

Load the `interflux:interpeer-engine` (`interpeer-engine`) skill and follow its workflow.

*(Compatibility shim: `/interpeer:interpeer` remains valid while the standalone `interpeer` plugin is installed.)*

## Escalation

If the user wants deeper review, switch modes within `interpeer-engine`:
- **"go deeper"** or **"use Oracle"** → Switch to `deep` mode
- **"get consensus"** or **"council"** → Switch to `council` mode
- **"what do they disagree on?"** → Switch to `mine` mode
