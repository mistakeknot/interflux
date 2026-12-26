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

Load the `pollard:pollard-peer` skill in `peer` mode (read `skills/pollard-peer/modes/peer.md`; full guide at `skills/interpeer-engine/GUIDE.md`) and follow its workflow.

*(Compatibility shims: `pollard:interpeer-engine` forwards here, and `/interpeer:interpeer` remains valid while the standalone `interpeer` plugin is installed.)*

## Escalation

If the user wants deeper review, switch sub-modes within `pollard:pollard-peer` (`peer` mode):
- **"go deeper"** or **"use Oracle"** → Switch to `deep` mode
- **"get consensus"** or **"council"** → Switch to `council` mode
- **"what do they disagree on?"** → Switch to `mine` mode
