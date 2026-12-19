---
name: aleph-research
description: Five-phase deep research (Orient, Search, Extract, Synthesize, Persist) via Pollard agents, Exa, and arXiv; supersedes deep-research.
---

# Aleph Research (Compact)

Depth modes: `quick` (1–2 queries, 5 URLs), `balanced` (default: 3–5 queries, 15 URLs), `deep` (5–10 queries, 30+ URLs + gap pass).

## 5 Phases

1. **Orient:** Decompose query via `interflux:research-planner`.
2. **Search:** Run `web_search_exa` (fallback `WebSearch`), arXiv (`export.arxiv.org/api/query`), `context7` for docs, and `interknow_qmd__search` for local memory.
3. **Extract:** Use `extract_content`/`extract_batch` (`INTERDEEP_ALLOW_MCP=1`, `mcp__plugin_interflux_interdeep__*`) or fallback fetch; filter via `interflux:source-evaluator` (`include_in_report: true`).
4. **Synthesize:** Close gaps in `deep` mode; compile via `interflux:report-compiler` (and `interflux:synthesize-research` for multi-agent passes).
5. **Persist:** Save to `research/YYYY-MM-DD-<slug>.md` with 6 sections (Executive Summary, Key Findings, Detailed Analysis, Recommendations, Sources, Methodology).

Supersedes `deep-research`.
