# Pollard Review — Agent-Native Mode (Agent-Native Design Guide)

Design and audit systems where agents are first-class citizens achieving outcomes in a loop over atomic primitives and a shared workspace rather than hardcoded workflows. For the full long-form guide, see [agent-native-architecture/GUIDE.md](../../agent-native-architecture/GUIDE.md).

## Five Core Principles

1. **Parity:** Whatever a user can do through the UI, an agent can accomplish through tools.
2. **Granularity:** Tools are atomic primitives (`read`, `write`, `list`, `complete_task`); features are outcomes specified in prompts.
3. **Composability:** New capabilities arrive by writing prompts, not refactoring application code.
4. **Emergent Capability:** Agents handle open-ended domain requests you did not explicitly wire up.
5. **Improvement Over Time:** Accumulated context (`context.md`) and prompt refinement improve performance without code deploys.

## Workflow & Lazy Topic Router

Identify the user's design question, load **only** the matching reference(s) below, apply to their system, and finish with the review checklist:

| Topic | Reference |
|---|---|
| Core loop & system layout | [architecture-patterns.md](../../agent-native-architecture/references/architecture-patterns.md) |
| Files as universal interface | [files-universal-interface.md](../../agent-native-architecture/references/files-universal-interface.md) |
| MCP tool design | [mcp-tool-design.md](../../agent-native-architecture/references/mcp-tool-design.md) |
| Primitives vs domain tools | [from-primitives-to-domain-tools.md](../../agent-native-architecture/references/from-primitives-to-domain-tools.md) |
| Execution & completion loops | [agent-execution-patterns.md](../../agent-native-architecture/references/agent-execution-patterns.md) |
| System prompt design | [system-prompt-design.md](../../agent-native-architecture/references/system-prompt-design.md) |
| Dynamic context injection | [dynamic-context-injection.md](../../agent-native-architecture/references/dynamic-context-injection.md) |
| Action parity discipline | [action-parity-discipline.md](../../agent-native-architecture/references/action-parity-discipline.md) |
| Shared user/agent workspaces | [shared-workspace-architecture.md](../../agent-native-architecture/references/shared-workspace-architecture.md) |
| Product & UX implications | [product-implications.md](../../agent-native-architecture/references/product-implications.md) |
| Testing agent-native apps | [agent-native-testing.md](../../agent-native-architecture/references/agent-native-testing.md) |
| Mobile patterns | [mobile-patterns.md](../../agent-native-architecture/references/mobile-patterns.md) |
| Self-modifying systems | [self-modification.md](../../agent-native-architecture/references/self-modification.md) |
| Refactoring to prompt-native | [refactoring-to-prompt-native.md](../../agent-native-architecture/references/refactoring-to-prompt-native.md) |

## Architecture Review Checklist

- [ ] Every UI action has an equivalent agent capability (full CRUD completeness per entity).
- [ ] Tools are atomic primitives, not bundled workflow macros; external APIs use dynamic capability discovery.
- [ ] Agent and user share the same workspace and accumulated `context.md`.
- [ ] Explicit `complete_task` termination signal (no heuristic stop guessing).
- [ ] **Anti-pattern litmus tests:** Changing behavior edits prose (not code); new features need a prompt alone; open-ended requests succeed.

## Legacy Compatibility

Supersedes `pollard:aleph-agent-arch`, `pollard:agent-native-architecture`, and standalone `intercraft:agent-native-architecture`. Longer guide: [agent-native-architecture/GUIDE.md](../../agent-native-architecture/GUIDE.md).
