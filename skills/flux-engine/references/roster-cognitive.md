# Cognitive Agents Roster (Lazy Slice — Document Review Only)

Read this file **only** for `.md`/`.txt` document inputs and inline `text` inputs (PRD, brainstorm, plan, strategy, vision, roadmap, options analysis). **NEVER** load or select these agents for code or diff reviews.

### Cognitive Agents (interflux — document review only)

Category: `cognitive` (distinct from `technical` in the triage table). When `interlens-mcp` tools are available, these agents enhance their review with dynamic lens search. Dispatch natively via `subagent_type` — do NOT read their `.md` bodies during triage.

| Agent | subagent_type | Domain | Risk Addressed |
|---|---|---|---|
| fd-systems | interflux:fd-systems | Feedback loops, emergence, systems dynamics, causal reasoning | Systemic blind spots |
| fd-decisions | interflux:fd-decisions | Decision traps, cognitive biases, uncertainty, strategic paradoxes | Flawed decisions |
| fd-people | interflux:fd-people | Trust dynamics, power structures, communication, team culture | Human-system failure |
| fd-resilience | interflux:fd-resilience | Antifragility, creative constraints, resource dynamics, innovation | Brittleness under stress |
| fd-perception | interflux:fd-perception | Mental models, information quality, temporal reasoning, sensemaking | Distorted sensemaking |
