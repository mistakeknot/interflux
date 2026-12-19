# Agent Roster (Lazy Index)

Core technical review roster for flux-drive Step 1.2. **Lazy-load only the slices your invocation needs** — do NOT eagerly read full agent `.md` files or non-matching categories during triage.

For programmatic lazy lookups (header-only frontmatter reads), run:
`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/roster-loader.py" --mode <review|research> --input-type <code|diff|document>`

---

### Plugin Agents (interflux)

Auto-detect project documentation (`CLAUDE.md`/`AGENTS.md`); fall back to general best practices when absent. Dispatch natively via `subagent_type` — do NOT read these `.md` bodies into orchestrator context.

| Agent | subagent_type | Domain | Risk Addressed |
|---|---|---|---|
| fd-architecture | interflux:fd-architecture | Module boundaries, coupling, patterns, complexity | Structural decay |
| fd-safety | interflux:fd-safety | Threats, credentials, trust boundaries, deploy risk | Security and deployment harm |
| fd-correctness | interflux:fd-correctness | Data consistency, races, transactions, async bugs | Silent incorrectness |
| fd-quality | interflux:fd-quality | Naming, conventions, test approach, idioms | Maintainability erosion |
| fd-user-product | interflux:fd-user-product | User flows, UX friction, value prop, scope | Building the wrong thing |
| fd-performance | interflux:fd-performance | Bottlenecks, resource use, algorithmic complexity | Performance regressions |
| fd-game-design | interflux:fd-game-design | Balance, pacing, feedback loops, emergent play | Unfun or unbalanced play |

### On-Demand Roster Slices (Read Only When Triggered)

- **Document review (`.md`/`.txt`/inline `text` only — SKIP for code/diff):** read `references/roster-cognitive.md` (5 cognitive `fd-*` agents).
- **Research mode or Stage 1.5 escalation (SKIP during review triage):** read `references/roster-research.md` (5 research agents).
- **Cross-AI Oracle (SKIP unless `which oracle` AND `Xvfb :99` are available):** read `references/roster-cross-ai.md`.
- **Project Agents (`.claude/agents/fd-*.md`):** check `.claude/agents/.index.yaml` during triage; read an individual project agent's `.md` ONLY after it is selected (`subagent_type: general-purpose`, paste body as prompt). Skip if none exist (or bootstrap via Codex in `phases/launch-codex.md`).
- **Model routing:** resolved at launch time in `phases/launch.md` Step 2.0.5 (`routing_resolve_agents()`); frontmatter `model:` is the fallback.
