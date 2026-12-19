---
name: aleph-agent-arch
description: Agent-native architecture principles, checklist, and lazy reference router; supersedes agent-native-architecture.
---

# Aleph Agent Architecture (Compact)

5 principles: **Parity** (every UI action has an agent tool), **Granularity** (atomic primitives; prompt-defined outcomes), **Composability** (new features = new prompts), **Emergent Capability**, **Improvement Over Time** (`context.md` + prompt iteration).

Workflow: identify topic → read matching doc in `../agent-native-architecture/references/` (14 guides covering architecture, MCP tools, parity, workspaces, execution, prompts, testing, mobile, self-modification, refactoring) → verify against checklist (CRUD parity, primitive tools, shared workspace, explicit `complete_task`, prose-over-code litmus test).

Supersedes `agent-native-architecture`.
