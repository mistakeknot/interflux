---
name: pollard-brief
description: "Use before a costly or hard-to-undo choice (architecture, data model, naming, vendor, direction) to check past decisions, weigh options with one outside reader, or record a decision and its check date."
user_invocable: true
argument-hint: "<question, target, or record path>"
---

# Pollard Brief — Look Back, Weigh Options, One Outside Reader

Use this skill before a costly or hard-to-undo choice (architecture, data model, naming, vendor, product direction) — or afterwards when you want to record what was decided and check later whether it worked.

> Pollard is read-only and advisory: it never approves merges, lifts holds, or replaces a required project review.

## 1. Look Back First (2–3 minutes)

Skip this step only when recording an already made decision, adoption, or outcome.

- **Has this already been decided?** Search earlier decisions (decision logs, issue tracker, approvals, saved decision records, prior threads). If yes, cite the source and stop unless there is new evidence or the owner asks to reopen it.
- **Is the thing really used?** Before changing, extending, or testing an existing feature, check for real use (callers, logs, recent output). If you find none, say where you looked ("not found" is not "not used") and ask whether to keep it before spending more.
- State both answers in one or two lines before moving on.

## 2. Weigh Options, Then Get One Outside Reader

1. **Frame the choice simply:** State the options, key trade-offs, assumptions, what you did not check (`limits`), and what would prove the choice wrong (`falsifier`). Cite exact files/lines where facts come from the repo.
2. **Get one independent outside reader** from a different model family than the author (with **no unapproved paid API spend**):
   - When Claude did the work, prefer a Gemini reader reading the material fresh and not told to argue against it. For other authors, use any other model family. If Gemini is unavailable, use another family and say so; never use the author's own family. This is advice, not a replacement for a review that a project requires.
3. **Escalate only when needed (within budget):** If the outside reader uncovers a genuine contradiction or high-stakes deadlock, escalate within budget to `pollard:pollard-peer` (`/pollard:interpeer` or `/pollard:dialectic`). Multi-agent councils stay parked.

## 3. Recording a Decision & Outcome Checks (Optional)

**Read [references/cli-procedures.md](references/cli-procedures.md) before writing or updating any receipt.** Skip it unless you need to write a structured `pollard/0.2` decision receipt, update adoption/outcome state, or run weekly due checks (`scripts/pollard_record.py due`).

- Never hand-author raw `record.json` files — always use `scripts/pollard_record.py` and validate with `scripts/pollard_validate.py`.
- Keep `adoption` and `outcome` at `"UNKNOWN"` until verified receipts exist and observation windows close; set `--check-by YYYY-MM-DD` (`experiment.check_by`) when recording a decision so it shows up in weekly `due` checks.
