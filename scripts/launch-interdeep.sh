#!/usr/bin/env bash
# Launcher for the folded interdeep MCP server (mcp-servers/interdeep/).
#
# Opt-in + offline-safe by design:
#   1. Requires INTERDEEP_ALLOW_MCP=1 (treats unset, empty, or literal
#      unexpanded '${INTERDEEP_ALLOW_MCP}' as disabled) so ordinary /flux-drive
#      sessions pay zero MCP startup / tool-budget overhead and avoid duplicate
#      tool registration while standalone interdeep stays active as compat shim.
#   2. Never runs `uv sync`, `pip install`, or any implicit network download.
#      Requires a pre-provisioned Python environment with `mcp` and `trafilatura`.
#   3. Exits 78 (EX_CONFIG) cleanly when disabled or missing optional deps.
#   4. Sets PYTHONSAFEPATH=1 and passes -P so Python never imports untrusted
#      modules (e.g., mcp.py) from the user's current working directory.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_DIR="${SCRIPT_DIR}/../mcp-servers/interdeep"

_fail_config() {
    echo "interdeep MCP server disabled: $1" >&2
    exit 78
}

_allow="${INTERDEEP_ALLOW_MCP:-}"
if [[ -z "$_allow" || "$_allow" == '${INTERDEEP_ALLOW_MCP}' || "$_allow" != "1" ]]; then
    _fail_config "opt-in required — set INTERDEEP_ALLOW_MCP=1 to enable interflux:interdeep MCP tools (extract_content, extract_batch, compile_report, research_status)."
fi

if [[ ! -d "${SERVER_DIR}/src/interdeep" ]]; then
    _fail_config "package directory missing at ${SERVER_DIR}/src/interdeep."
fi

# Playwright browsers live inside the venv's package dir when installed
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-0}"

# Prefer system CA bundle when present — certifi's Mozilla-only bundle can miss
# some intermediate CAs (e.g., SSL.com Transit CAs used by Cloudflare chains).
if [[ -f /etc/ssl/certs/ca-certificates.crt ]]; then
    export SSL_CERT_FILE="${SSL_CERT_FILE:-/etc/ssl/certs/ca-certificates.crt}"
    export REQUESTS_CA_BUNDLE="${REQUESTS_CA_BUNDLE:-/etc/ssl/certs/ca-certificates.crt}"
fi

# Block CWD sys.path injection (Claude Code spawns MCP servers with cwd=project root).
# Strip empty or relative inherited PYTHONPATH entries so neither '', '.', nor ':/x' re-adds cwd.
export PYTHONSAFEPATH=1
_clean_pythonpath="${SERVER_DIR}/src"
if [[ -n "${PYTHONPATH:-}" ]]; then
    IFS=':' read -r -d '' -a _pp_entries < <(printf '%s\0' "${PYTHONPATH}")
    for _pp_entry in "${_pp_entries[@]}"; do
        if [[ "$_pp_entry" == /* ]]; then
            _clean_pythonpath="${_clean_pythonpath}:${_pp_entry}"
        fi
    done
fi
export PYTHONPATH="${_clean_pythonpath}"

_can_import_deps() {
    local py="$1"
    "$py" -P -c "import mcp, trafilatura, interdeep.server" 2>/dev/null
}

# Candidate Python interpreters in strict offline order (never auto-install):
#   1. Explicit INTERDEEP_PYTHON override
#   2. Pre-provisioned local venv at mcp-servers/interdeep/.venv/bin/python
#   3. Active python3 on PATH (only if mcp + trafilatura already installed)
_py=""
if [[ -n "${INTERDEEP_PYTHON:-}" ]]; then
    if [[ ! -x "${INTERDEEP_PYTHON}" ]]; then
        _fail_config "INTERDEEP_PYTHON is not executable: ${INTERDEEP_PYTHON}"
    fi
    if ! _can_import_deps "${INTERDEEP_PYTHON}"; then
        _fail_config "INTERDEEP_PYTHON cannot import required packages (mcp, trafilatura). Provision manually: cd \"${SERVER_DIR}\" && uv sync"
    fi
    _py="${INTERDEEP_PYTHON}"
elif [[ -x "${SERVER_DIR}/.venv/bin/python" ]] && _can_import_deps "${SERVER_DIR}/.venv/bin/python"; then
    _py="${SERVER_DIR}/.venv/bin/python"
elif command -v python3 &>/dev/null && _can_import_deps "python3"; then
    _py="python3"
fi

if [[ -z "$_py" ]]; then
    _fail_config "optional Python dependencies (mcp, trafilatura) are not installed. This launcher never auto-installs packages; provision manually when authorized: cd \"${SERVER_DIR}\" && uv sync"
fi

exec "$_py" -P -m interdeep.server "$@"
