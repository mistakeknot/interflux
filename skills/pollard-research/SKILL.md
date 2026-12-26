---
name: pollard-research
description: Multi-phase research from the web, academic papers, official docs, and repos (Orient, Search, Extract, Synthesize, Persist) using Pollard research agents, Exa, arXiv, and opt-in interdeep extraction.
---

# Pollard Research — Multi-Phase Deep Research

Decompose a complex question into routed sub-queries, gather and evaluate primary sources, synthesize evidence-backed findings, and persist a structured markdown report. For the longer reference guide, see [deep-research/GUIDE.md](../deep-research/GUIDE.md).

## Depth Modes

| Mode | Sub-queries | Sources / Query | Extract Limit | Gap Pass |
|---|---|---|---|---|
| `quick` | 1–2 | 1–2 | 5 URLs | skip |
| `balanced` (default) | 3–5 | 2–3 | 15 URLs | optional |
| `deep` | 5–10 | all available | 30+ URLs | required |

Default to `balanced` unless the user specifies a mode or `pollard:research-planner` recommends otherwise.

## Five-Phase Protocol

### Phase 1: Orient
1. Invoke **`pollard:research-planner`** to decompose the query into prioritized `sub_queries` with source routing (`query_type`, `sub_queries`, `depth_recommendation`, `rationale`).
2. Confirm depth mode and scope before running broad searches.

### Phase 2: Search
Dispatch each sub-query to the routed sources and collect candidate URLs and snippets:
- **Web:** Call `web_search_exa` (`exa` MCP server, `{"query": "<sub_query>", "numResults": 10}`), falling back to built-in `WebSearch` when `EXA_API_KEY` is unset.
- **Academic:** Search arXiv via `web_search_exa` (`site:arxiv.org <sub_query>`), `WebFetch` against `https://export.arxiv.org/api/query?search_query=all:<url_encoded_query>&max_results=10`, or built-in `WebSearch`.
- **Official docs:** Use `context7` when researching library/framework APIs.
- **Local knowledge:** Call `interknow_qmd__search` or `interknow_qmd__vector_search` when local project knowledge is relevant.

### Phase 3: Extract & Evaluate
1. When `INTERDEEP_ALLOW_MCP=1` is enabled (`mcp__plugin_pollard_interdeep__*`, or legacy `mcp__plugin_interdeep_interdeep__*`), call `extract_content` for single URLs (`timeout: 10`) or `extract_batch` for 5+ URLs (`max_concurrent: 5`). If extraction MCP is inactive, degrade gracefully to built-in fetch/snippets and document the limitation in **Methodology**.
2. Score every extracted source with **`pollard:source-evaluator`** for relevance and credibility; retain sources where `include_in_report` is true.

### Phase 4: Synthesize
1. In `deep` mode (or when contradictions appear), identify coverage blind spots and run one targeted gap-closing search pass before compiling.
2. Compile the structured report via **`pollard:report-compiler`** (or `compile_report` when `interdeep` MCP is active).
3. For multi-perspective research requiring synthesis across multiple agents, run **`pollard:synthesize-research`**.

### Phase 5: Persist
1. Always save the report to `research/YYYY-MM-DD-<slug>.md` (kebab-case slug ≤60 chars; append `-2`, `-3` on collision).
2. Present the report in chat alongside the saved file path. If `interdeep` MCP is active, check `research_status` to record extraction stats.

## Output Contract

Every saved report contains six sections:
1. **Executive Summary** (2–3 sentences)
2. **Key Findings** (grouped by theme with confidence levels)
3. **Detailed Analysis**
4. **Recommendations** (actionable next steps)
5. **Sources** (annotated bibliography)
6. **Methodology** (depth mode, sources queried, extraction coverage/limitations)

## Legacy Compatibility

Supersedes `pollard:aleph-research`, `pollard:deep-research`, and standalone `interdeep:deep-research`. Longer guide: [deep-research/GUIDE.md](../deep-research/GUIDE.md).
