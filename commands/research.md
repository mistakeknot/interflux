---
name: research
description: "Start a deep research session on a topic"
user_invocable: true
argument-hint: "[quick|balanced|deep] <research query>"
---

# /pollard:research

Start a deep research session. This command invokes the `pollard:pollard-research` (`skills/pollard-research/SKILL.md`; longer guide at `skills/deep-research/GUIDE.md`) skill with optional depth control.

*(Compatibility shims: `pollard:deep-research` forwards here, and `/interdeep:research` remains valid while the standalone `interdeep` plugin is installed.)*

## Usage

```
/pollard:research <query>
/pollard:research quick <query>
/pollard:research balanced <query>
/pollard:research deep <query>
```

## Examples

```
/pollard:research what are the best practices for MCP server design in 2026
/pollard:research quick trafilatura vs readability comparison
/pollard:research deep autonomous agent architectures and their failure modes
/pollard:research balanced recent advances in retrieval-augmented generation
```

## Behavior

1. Parse the first argument as a depth mode if it matches `quick`, `balanced`, or `deep`. Otherwise treat the entire argument as the query and use `balanced` as default.
2. Invoke the `pollard:pollard-research` skill (`skills/pollard-research/SKILL.md`, with longer guide at `skills/deep-research/GUIDE.md`) with the parsed query and depth mode.
3. The skill handles the full research pipeline: orient, search, extract, synthesize, persist.
4. Returns a structured markdown report in the chat.

## Depth Modes

- **quick** — Fast answer. 1-2 sub-queries, 5 URL limit. Best for factual lookups.
- **balanced** — Standard research. 3-5 sub-queries, 15 URL limit. Good for most topics.
- **deep** — Thorough investigation. 5-10 sub-queries, 30+ URLs, thinking gap analysis. Use for complex or high-stakes topics.
