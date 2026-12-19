# Pollard Wave 3a: Lazy-Loaded Zero-MCP Modules Contract

**Status:** Active compatibility phase (`interflux` host, planned final cutover to `pollard`)
**Registry:** `config/pollard-modules.json` (`schema_version: pollard-modules/0.1`)

## 1. Purpose

Wave 3a folds four lightweight, zero-MCP companion plugins into `mistakeknot/interflux` as lazy-loaded modules while keeping their standalone source repositories intact as compatibility shims during caller migration:

| Module | Source Repository | Pinned Source Commit | Surfaces Folded |
|---|---|---|---|
| `intercraft` | `mistakeknot/intercraft` | `6911438788e3b61a1819fd70777312a310f2cab4` | `skills/agent-native-architecture/`, `commands/agent-native-audit.md`, `agents/modules/agent-native-reviewer.md` |
| `intertrace` | `mistakeknot/intertrace` | `6094250c74f80499a4b1dec30564e63da6ed38ad` | `skills/intertrace/`, `agents/modules/fd-integration.md`, `lib/trace-{events,contracts,companion}.sh` |
| `intermonk` | `mistakeknot/intermonk` | `02f34d0d6eca86fccff1d4f1964ce2c689bb4729` | `skills/dialectic/` (incl. `SKILL-compact.md`, `.skill-compact-manifest.json`, `NOTICE.md` preserving Kyle Mathews' MIT attribution, 7 references) |
| `interpeer` | `mistakeknot/interpeer` | `a8b852a047cba0e394b24a1a40af93e430a8854f` (PR #1 hardened over `main` `fd902ef3`) | `skills/interpeer-engine/` (renamed from `skills/interpeer/` to avoid collision with `commands/interpeer.md`; incl. `SKILL-compact.md`, Oracle references/docs), `commands/interpeer.md` |

## 2. Lazy-Loading & Host Name-Resolution Invariants

1. **Zero session-start or triage bloat:** None of the four folded modules are loaded by `hooks/session-start.sh`, `skills/flux-engine/SKILL.md`, `skills/flux-engine/SKILL-compact.md`, or `skills/flux-engine/references/agent-roster.md`.
2. **Core flux-drive roster isolation & real host agent naming:** Folded specialist agent files live under `agents/modules/` (`agents/modules/agent-native-reviewer.md`, `agents/modules/fd-integration.md`) rather than `agents/review/`, so default flux-drive triage remains strictly the 12 core `fd-*` review agents + 5 research agents (`17` total). Because Claude Code registers plugin agents as `<plugin>:<frontmatter name>` (subdirectories are not part of the registered name), their canonical subagent types are `interflux:agent-native-reviewer` and `interflux:fd-integration` (planned: `pollard:agent-native-reviewer`, `pollard:fd-integration`).
3. **Zero skill-vs-command collision:** Claude Code registers skills by directory basename (`<plugin>:<skill-dir>`). Placing the interpeer engine at `skills/interpeer-engine/` (matching frontmatter `name: interpeer-engine`) ensures `interflux:interpeer-engine` resolves via the Skill tool without colliding with `/interflux:interpeer` (`commands/interpeer.md`).
4. **Zero new MCP servers or hooks:** All four modules are zero-MCP (`mcp_servers: []`). `intertrace`'s source `hooks/hooks.json` was empty (`{"hooks": {}}`), so `interflux`'s `hooks/hooks.json` is unchanged.
5. **Role policy coverage:** Both folded agents (`agent-native-reviewer`, `fd-integration`) remain governed by `config/flux-drive/agent-roles.yaml` (`reviewer` role, `sonnet` floor) and pass `scripts/verify_frontmatter.py --strict --root . --agent-dir agents`.

## 3. Compatibility Shims & Invocation Map

| Legacy Surface (Active Until Cutover) | Canonical Surface (`interflux`) | Planned Cutover Surface (`pollard`) |
|---|---|---|
| `/intercraft:agent-native-architecture` | `/interflux:agent-native-architecture` | `/pollard:agent-native-architecture` |
| `/intercraft:agent-native-audit` (`/agent-native-audit`) | `/interflux:agent-native-audit` (`/agent-native-audit`) | `/pollard:agent-native-audit` |
| `intercraft:agent-native-reviewer` *(note: historical `intercraft:review:agent-native-reviewer` did not resolve on Claude Code)* | `interflux:agent-native-reviewer` | `pollard:agent-native-reviewer` |
| `/intertrace:intertrace` (`/intertrace`) | `/interflux:intertrace` (`/intertrace`) | `/pollard:intertrace` |
| `intertrace:fd-integration` | `interflux:fd-integration` | `pollard:fd-integration` |
| `/intermonk:dialectic` (`dialectic`) | `/interflux:dialectic` (`dialectic`) | `/pollard:dialectic` |
| `/interpeer:interpeer` (`/interpeer`) | `/interflux:interpeer` (`/interpeer`) | `/pollard:interpeer` |
| `interpeer:interpeer` *(legacy `skills/interpeer` collided with `commands/interpeer.md`)* | `interflux:interpeer-engine` | `pollard:interpeer-engine` |

### Tracer Library Resolution (`intertrace`)

`skills/intertrace/SKILL.md` resolves `INTERTRACE_ROOT` with every `interflux` candidate checked before any legacy `intertrace` fallback:
1. `${CLAUDE_PLUGIN_ROOT}` (plain token so Claude Code substitutes the active plugin root; safely guarded when unset under `set -u`)
2. `$MONOREPO_ROOT/interverse/interflux`
3. `$HOME/.claude/plugins/cache/interagency-marketplace/interflux` (direct directory, then numeric release subdirectories via `find -H` sorted newest-first with `sort -Vr`, then non-numeric subdirectories such as `dev`)
4. `$MONOREPO_ROOT/interverse/intertrace` (legacy shim fallback)
5. `$HOME/.claude/plugins/cache/interagency-marketplace/intertrace` (direct, numeric releases newest-first, then other subdirectories)

A candidate is accepted only when all three libraries (`lib/trace-events.sh`, `lib/trace-contracts.sh`, `lib/trace-companion.sh`) exist as files.

### Cross-AI Dispatch Policy (`interpeer`)

`skills/interpeer-engine/` carries the policy-hardened workflow from `mistakeknot/interpeer#1` (`a8b852a0`, built on `fd902ef3` + `interpeer-mk-f313-8.patch`; vendored `references/oracle-docs/{browser-mode.md:79,upstream-readme.md:209}` have 2 trailing spaces trimmed for `git diff --check`, and `SKILL.md` error handling explicitly restricts API fallback to already-authorized paid API spend):
- Unenrolled validation dispatches resolve the canonical Clavain checkout via `~/.agents/skills/clavain` and run `scripts/dispatch.sh --role validation --producer-identity`.
- Enrolled reviews preserve enrollment binding through `scripts/task-delivery.py --db <authoritative-db> dispatch --enrollment-id <existing-id> --role validation -- <args>`.
- No stale `gpt-5.2` pins in plugin prose/references (outside vendored upstream `oracle-docs/`), no forbidden `gpt-6.2*` model selection or fallback, and no unapproved paid API spend.

## 4. Retirement Gate & Rollback

- **Retirement gate (Stage 4):** Standalone `mistakeknot/{intercraft,intertrace,intermonk,interpeer}` repositories and marketplace entries MUST remain active and unarchived until:
  1. All live Clavain and companion callers (including `skills/flux-engine`'s `/interpeer:interpeer` references and Clavain's `agent-native-reviewer` references) migrate to canonical paths, and
  2. `mk-f313.18` verification passes.
- **Rollback:** Because Wave 3a is additive in `interflux` and leaves all standalone repositories untouched, reverting the Wave 3a commit restores pre-fold `interflux` with zero caller disruption.

## 5. Verification

```bash
python3 scripts/verify_frontmatter.py --strict --root . --agent-dir agents
(cd tests && python3 -m pytest -q -ra -p no:cacheprovider test_pollard_wave3a_modules.py structural/test_skills.py structural/test_commands.py structural/test_agents.py structural/test_namespace.py structural/test_structure.py)
bats tests/test_intertrace_libs.bats
```
