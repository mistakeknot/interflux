---
name: research
description: "Start a deep research session on a topic"
user_invocable: true
argument-hint: "[quick|balanced|deep] <research query>"
---

# /interflux:research

Start a deep research session. This command invokes the `interflux:deep-research` (`deep-research`) skill with optional depth control.

*(Compatibility shim: `/interdeep:research` remains valid while the standalone `interdeep` plugin is installed.)*

## Usage

```
/interflux:research <query>
/interflux:research quick <query>
/interflux:research balanced <query>
/interflux:research deep <query>
```

## Examples

```
/interflux:research what are the best practices for MCP server design in 2026
/interflux:research quick trafilatura vs readability comparison
/interflux:research deep autonomous agent architectures and their failure modes
/interflux:research balanced recent advances in retrieval-augmented generation
```

## Behavior

1. Parse the first argument as a depth mode if it matches `quick`, `balanced`, or `deep`. Otherwise treat the entire argument as the query and use `balanced` as default.
2. Invoke the `interflux:deep-research` skill (`skills/deep-research/`) with the parsed query and depth mode.
3. The skill handles the full research pipeline: orient, search, extract, synthesize, persist.
4. Returns a structured markdown report in the chat.

## Depth Modes

- **quick** — Fast answer. 1-2 sub-queries, 5 URL limit. Best for factual lookups.
- **balanced** — Standard research. 3-5 sub-queries, 15 URL limit. Good for most topics.
- **deep** — Thorough investigation. 5-10 sub-queries, 30+ URLs, thinking gap analysis. Use for complex or high-stakes topics.
