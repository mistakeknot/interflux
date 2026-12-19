# Pollard Wave 3b: `interdeep` + `intersynth` Consolidation Contract

**Status:** Active compatibility phase (`interflux` host, planned final cutover to `pollard`)
**Registry:** `config/pollard-modules.json` (`schema_version: pollard-modules/0.1`, `wave: wave-3a+3b`)

## 1. Purpose

Wave 3b completes the fold of Pollard's remaining 2 locked companion plugins (`mistakeknot/interdeep` and `mistakeknot/intersynth`) into `mistakeknot/interflux` on top of Wave 3a (`intercraft`, `intertrace`, `intermonk`, `interpeer`), while keeping standalone source repositories active as compatibility shims until Stage 4 cutover:

| Module | Source Repository | Pinned Source Commit | Surfaces Folded |
|---|---|---|---|
| `interdeep` | `mistakeknot/interdeep` | `c1242207ad1582814a67b41e5f8b73b5bb306322` | `skills/deep-research/`, `commands/research.md`, `agents/modules/{research-planner,source-evaluator,report-compiler}.md`, `mcp-servers/interdeep/` (`pyproject.toml` + `src/interdeep/**`), `scripts/launch-interdeep.sh` |
| `intersynth` | `mistakeknot/intersynth` | `37df318d27d1ecb7c91abc7db63b8f22586b453a` | `agents/modules/{synthesize-review,synthesize-research,synthesize-documents}.md`, `lib/lib-verdict.sh` |

## 2. Host Registration, Lazy Loading & `PROTECTED_UNCHANGED` Invariants

1. **Real Claude Code host agent naming:** All 6 folded agent definitions live under `agents/modules/` (`research-planner.md`, `source-evaluator.md`, `report-compiler.md`, `synthesize-review.md`, `synthesize-research.md`, `synthesize-documents.md`) so core flux-drive triage (`agents/review/` 12 + `agents/research/` 5 = 17) remains untouched and `scripts/roster-loader.py --verify-sync` passes unchanged. Because Claude Code registers agents as `<plugin>:<frontmatter name>` (without subdirectory segments), canonical subagent types are:
   - `interflux:research-planner`, `interflux:source-evaluator`, `interflux:report-compiler`
   - `interflux:synthesize-review`, `interflux:synthesize-research`, `interflux:synthesize-documents`
2. **Zero skill-vs-command collision:** `skills/deep-research/SKILL.md` matches directory basename `deep-research` (registering as `interflux:deep-research`) and does not collide with `commands/research.md` (`/interflux:research`).
3. **Strict role policy coverage:** All 6 folded agents are mapped in `config/flux-drive/agent-roles.yaml` (`research-support`, `synthesizer`, `plugin-reviewer`) and pass `python3 scripts/verify_frontmatter.py --strict --root . --agent-dir agents` with `0` drift (`27` agents scanned).
4. **Zero hook or `PROTECTED_UNCHANGED` mutations:** `hooks/hooks.json` (which is `PROTECTED_UNCHANGED`) and `hooks/session-start.sh` (which `mk-f313.4` optimizes) are NOT modified. `intersynth`'s legacy `hooks/session-start.sh` only nudged `interflux` via `interbase-stub.sh` and is redundant once folded into `interflux`.
5. **Zero session-start or triage bloat:** Neither `hooks/session-start.sh` nor `skills/flux-engine/{SKILL.md,SKILL-compact.md,references/agent-roster.md}` eagerly loads Wave 3b modules. Existing `skills/flux-engine/phases/synthesize.md` continues targeting `intersynth:synthesize-{review,research}` until Stage 4 so `tests/structural/test_synthesis_delegation.py` and active `intersynth` callers stay unbroken.

## 3. `intersynth` Caller-Owned Verdict Library Contract (`lib/lib-verdict.sh`)

`lib/lib-verdict.sh` (`0644`, sourced Bash library) preserves the caller-owned `VERDICT_DIR/${agent}.json` contract (`VERDICT_DIR="${CLAVAIN_VERDICT_DIR:-${VERDICT_DIR:-.clavain/verdicts}}"`, honoring a pre-set `VERDICT_DIR` when `CLAVAIN_VERDICT_DIR` is unset, while remaining backward-compatible with `CLAVAIN_VERDICT_DIR`) and all 9 public functions:

- `verdict_init` — creates `$VERDICT_DIR` and appends `.clavain/verdicts/` to `.gitignore` if present and missing.
- `verdict_write <agent> <type> <status> <model> <summary> [detail-path] [files-changed] [findings-count] [tokens-spent]` — atomic write (`mktemp` + umask-respecting `chmod` + `mv`) of `{type, status, model, tokens_spent, files_changed, findings_count, summary, detail_path, timestamp}` rejecting empty names, leading dots, `/`, and control characters.
- `verdict_read <agent>` — validates `<agent>` and prints `STATUS\tMODEL\tSUMMARY` (exits 1 if invalid or missing).
- `verdict_parse_all` — prints `STATUS\tAGENT\tSUMMARY` across all verdict JSONs (always exits 0, fixing the upstream `set -e` exit-1 hazard when files exist).
- `verdict_count_by_status` — prints `"N CLEAN, M NEEDS_ATTENTION"` or `"0 verdicts"`.
- `verdict_get_attention` — prints `AGENT\tFINDINGS_COUNT\tDETAIL_PATH` for `NEEDS_ATTENTION` / `FAILED`.
- `verdict_clean` — deletes `*.json` and `.*.json.tmp*` inside `$VERDICT_DIR`.
- `verdict_total_tokens` — sums numeric `tokens_spent` across verdict files.
- `verdict_auto_create_beads [verdicts_dir]` — strictly opt-in (`INTERSYNTH_AUTO_BEAD=true`), session-deduplicated bead creation.

### `VERDICT_LIB` Auto-Resolution Order

When callers pass `VERDICT_LIB=auto` (or an empty/missing path), `agents/modules/synthesize-research.md` and `agents/modules/synthesize-review.md` resolve `lib-verdict.sh` checking canonical `interflux` locations before standalone `intersynth`:
1. Explicit existing file path in `VERDICT_LIB` (caller override always wins)
2. `${CLAUDE_PLUGIN_ROOT}/lib/lib-verdict.sh` (canonical `interflux` path; plain token substituted by host, guarded when unset under `set -u`)
3. `${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh` (standalone `intersynth` shim path)
4. `$MONOREPO_ROOT/interverse/interflux/lib/lib-verdict.sh`
5. `$HOME/.claude/plugins/cache/interagency-marketplace/interflux` (`lib/lib-verdict.sh`: direct, numeric releases newest-first via `find -H` + `sort -Vr`, then non-numeric entries like `dev`)
6. `$MONOREPO_ROOT/interverse/intersynth/hooks/lib-verdict.sh` (legacy shim fallback)
7. `$HOME/.claude/plugins/cache/interagency-marketplace/intersynth` (`hooks/lib-verdict.sh`: direct, numeric releases newest-first, then other entries)

If no candidate exists, verdict writing is skipped cleanly per the Synthesis Delegation contract.

## 4. `interdeep` MCP Packaging, Opt-In Gate & Tool Budget

`mcp-servers/interdeep/` folds `pyproject.toml` and `src/interdeep/**` verbatim (with resilient `certifi` import guard and folded `.claude-plugin/plugin.json` / `pyproject.toml` version lookup in `server.py`), exposing 4 stateless tools:
- `extract_content`
- `extract_batch`
- `compile_report`
- `research_status`

### Opt-In Launcher Policy (`scripts/launch-interdeep.sh`, `0755`)

- **Opt-in gate (`INTERDEEP_ALLOW_MCP=1`):** Claude Code spawns every server listed in `plugin.json` `mcpServers` at session start. Requiring `INTERDEEP_ALLOW_MCP=1` prevents ~650–800 tokens/session of unrequested tool-schema overhead on ordinary `/flux-drive` sessions AND avoids duplicate registration of all 4 tools (`mcp__plugin_interflux_interdeep__*` alongside standalone `mcp__plugin_interdeep_interdeep__*`) during the Stage 3 compatibility phase. When `INTERDEEP_ALLOW_MCP` is unset, Claude Code displays `interdeep` as a failed/disabled MCP entry (exit `78`) at session start — expected behavior identical to unconfigured `exa` / `openrouter-dispatch`, with zero impact on ordinary sessions.
- **Safe Python import path (`PYTHONSAFEPATH=1` + `-P` + absolute-only `PYTHONPATH`):** Sets `PYTHONSAFEPATH=1`, runs Python with `-P`, and filters inherited `PYTHONPATH` entries to absolute paths starting with `/` (stripping empty and relative segments such as `:/x`, `/x:`, and `.`) so Python never imports untrusted files (e.g., a project's `mcp.py`) from the user's current working directory when Claude Code launches the MCP server from a repository root.
- **Zero implicit installs or network calls:** Unlike upstream `interdeep/scripts/launch-mcp.sh` (which ran `uv sync` automatically), `scripts/launch-interdeep.sh` NEVER invokes `uv sync` or `pip install`. It checks `INTERDEEP_PYTHON`, `mcp-servers/interdeep/.venv/bin/python`, and `python3` strictly offline and exits `78` (`EX_CONFIG`) with manual provisioning instructions if `mcp` or `trafilatura` are absent.
- **Manifest hunk isolation:** Both `.claude-plugin/plugin.json` and `kimi.plugin.json` declare `"interdeep"` before `"exa"`, keeping the diff 100% disjoint from `openrouter-dispatch` (`mk-f313.4`).

## 5. Compatibility Shim & Invocation Map

| Legacy Surface (Active Until Stage 4) | Canonical Surface (`interflux`) | Planned Cutover Surface (`pollard`) |
|---|---|---|
| `/interdeep:research` | `/interflux:research` | `/pollard:research` |
| `/interdeep:deep-research` | `/interflux:deep-research` | `/pollard:deep-research` |
| `interdeep:research-planner` | `interflux:research-planner` | `pollard:research-planner` |
| `interdeep:source-evaluator` | `interflux:source-evaluator` | `pollard:source-evaluator` |
| `interdeep:report-compiler` | `interflux:report-compiler` | `pollard:report-compiler` |
| `mcp__plugin_interdeep_interdeep__*` (4 tools) | `mcp__plugin_interflux_interdeep__*` (`INTERDEEP_ALLOW_MCP=1`) | `mcp__plugin_pollard_interdeep__*` |
| `intersynth:synthesize-review` | `interflux:synthesize-review` | `pollard:synthesize-review` |
| `intersynth:synthesize-research` | `interflux:synthesize-research` | `pollard:synthesize-research` |
| `intersynth:synthesize-documents` | `interflux:synthesize-documents` | `pollard:synthesize-documents` |
| `intersynth/hooks/lib-verdict.sh` | `interflux/lib/lib-verdict.sh` | `pollard/lib/lib-verdict.sh` |

## 6. Stage 4 Retirement Gate & Rollback

- **Retirement gate:** Standalone `mistakeknot/interdeep` and `mistakeknot/intersynth` MUST remain active and unarchived until:
  1. All live callers (`skills/flux-engine/phases/synthesize.md`, `skills/flux-engine/SKILL*.md`, Clavain sprint/quality-gates verdict callers, and any `mcp__plugin_interdeep_interdeep__*` callers) migrate to canonical `interflux` / `pollard` paths and `test_synthesis_delegation.py` updates in lockstep;
  2. Two consecutive clean isolated CI runs pass at the same commit; and
  3. Independent `mk-f313.18` cross-lab review passes + explicit marketplace sign-off is granted.
- **Rollback:** Wave 3b is strictly additive in `interflux` and leaves standalone `interdeep` and `intersynth` untouched; reverting Wave 3b restores Wave 3a `interflux` with zero caller disruption.
