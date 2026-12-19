---
name: aleph-dialectic
description: Seven-phase Electric Monks dialectic — two committed subagents argue opposing positions at full conviction while the orchestrator performs determinate negation and Aufhebung synthesis; supersedes dialectic.
---

# Aleph Dialectic — Electric Monks Contradiction & Synthesis

Use when stress-testing a consequential idea, resolving genuine tension between two positions, or building a deeper mental model where neither side is obviously right. Do **not** use for purely empirical lookups or quick recommendations.

## Core Principles

- **Artificial belief (Rao):** Monks *believe* their assigned positions at full conviction — anti-hedging is functional, not stylistic. Treat monk essays as testimony, not verified evidence.
- **Determinate negation & Aufhebung (Hegel):** Synthesis cancels both positions as complete truths, preserves their genuine insights, and elevates to a higher concept — never a compromise, division of labor, or "it depends".
- **Boydian decomposition:** Shatter both positions into atomic claims and synthesize across domains using material outside the original framing.

*(Upstream attribution preserved in [NOTICE.md](../dialectic/NOTICE.md).)*

## Seven-Phase Protocol

Resolve an **absolute** output directory (`dialectics/<slug>/`, kebab-case ≤40 chars) before spawning any subagent.

1. **Phase 1 — Elenctic Interview & Grounding (Orchestrator + User):**
   - Explain the process; pick Mode A (stress-test one idea) or Mode B (two positions in tension).
   - Probe hidden assumptions, identify the user's belief burden ([belief-burdens.md](../dialectic/references/belief-burdens.md)), and adapt grounding to the domain ([domain-adaptation.md](../dialectic/references/domain-adaptation.md)).
   - Write `[OUTPUT_DIR]/context_briefing.md`. **User checkpoint:** confirm framing and missing evidence.
2. **Phase 2 — Draft Monk Prompts:**
   - Load [monk-prompt-template.md](../dialectic/references/monk-prompt-template.md) (7-section template: role, framing corrections, context briefing, research directives, argument structure, anti-hedging, length: 1500–2000w R1 / 1000–1500w recursive).
3. **Phase 3 — Spawn Electric Monks (Parallel):**
   - Launch two parallel background `general-purpose` agents writing `[OUTPUT_DIR]/monk_a_output.md` and `monk_b_output.md`.
   - Run a decorrelation check (distinct evidence, vocabularies, and assumptions). **User checkpoint:** verify fidelity before analysis.
4. **Phase 4 — Determinate Negation (Orchestrator ONLY — NEVER delegate):**
   - Write `[OUTPUT_DIR]/determinate_negation.md`: internal self-tensions (4.0), surface contradiction (4.1), shared assumptions (4.2), complementary determinate negations (4.3), the hidden unasked question (4.4), Boydian atomic decomposition (4.5), and sublation criteria (4.6).
5. **Phase 5 — Sublation / Aufhebung (Orchestrator ONLY — NEVER delegate):**
   - Write `[OUTPUT_DIR]/sublation.md`. Pass the abduction test (the synthesis makes the original contradiction predictable) and draft falsifiable validation predictions. **User checkpoint:** challenge any hand-waving.
6. **Phase 6 — Validation (Fresh Agents + Hostile Auditor):**
   - Load [validation-prompts.md](../dialectic/references/validation-prompts.md) and spawn fresh monk validators.
   - Load **[auditor-prompt.md](../dialectic/references/auditor-prompt.md)** (**REQUIRED**; Opus model; always Round 2+, optional Round 1). Give the hostile auditor **only** the monks' essays and synthesis — never Phase 4 analysis.
   - Interpret: both elevated = valid; one defeated = biased; both defeated = return to Phase 4. Present improvements one at a time.
7. **Phase 7 — Recursion:**
   - Default to at least one recursive round (Round 1 calibrates). Write 5–8 candidate directions clustered into 2–4 options in `[OUTPUT_DIR]/dialectic_queue.md`. Use fresh agents for recursion and stop on diminishing returns or user sign-off.

## Lazy References

- [belief-burdens.md](../dialectic/references/belief-burdens.md) · [domain-adaptation.md](../dialectic/references/domain-adaptation.md) · [monk-prompt-template.md](../dialectic/references/monk-prompt-template.md)
- [validation-prompts.md](../dialectic/references/validation-prompts.md) · [auditor-prompt.md](../dialectic/references/auditor-prompt.md) · [theory.md](../dialectic/references/theory.md) · [worked-examples.md](../dialectic/references/worked-examples.md)

## Legacy Compatibility

Supersedes `interflux:dialectic` and standalone `intermonk:dialectic`.
