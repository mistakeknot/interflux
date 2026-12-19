#!/usr/bin/env bash
# Launcher for openrouter-dispatch MCP server.
# Hard Invariant #1: fail closed (exit 78 / EX_CONFIG) with ZERO subprocess or
# network dispatch unless:
#   1. OPENROUTER_ALLOW_PAID_DISPATCH is explicitly set to "1"
#   2. OPENROUTER_SPEND_CEILING_USD is explicitly set to a finite positive number (> 0)
#   3. OPENROUTER_API_KEY is an explicit, printable-ASCII, non-placeholder key
# Never reads .env or fallback secret files, and never echoes the key value.
set -euo pipefail

_fail_config() {
    echo "openrouter-dispatch MCP disabled: $1" >&2
    echo "Set OPENROUTER_ALLOW_PAID_DISPATCH=1, a finite positive OPENROUTER_SPEND_CEILING_USD, and an explicit valid OPENROUTER_API_KEY to enable cross-model review dispatch." >&2
    exit 78
}

_is_placeholder_word() {
    local norm="${1,,}"
    norm="${norm//[-_.]/}"
    case "$norm" in
        changeme|placeholder|replace|replaceme|yourapikey|yourkey|\
        youropenrouterkey|youropenrouterapikey|apikey|openrouterapikey|\
        openrouterkey|insertkey|insertkeyhere|todo|tbd|none|null|nil|\
        undefined|empty|unset|disabled|off|false|true|test|testing|\
        dummy|fake|mock|example|sample|redacted|secret|token|key)
            return 0
            ;;
    esac
    return 1
}

_has_low_entropy() {
    local s="$1" i ch c1="" c2=""
    for ((i = 0; i < ${#s}; i++)); do
        ch="${s:i:1}"
        if [[ -z "$c1" || "$ch" == "$c1" ]]; then
            c1="$ch"
        elif [[ -z "$c2" || "$ch" == "$c2" ]]; then
            c2="$ch"
        else
            return 1
        fi
    done
    return 0
}

_validate_paid_dispatch_opt_in() {
    local LC_ALL=C
    if [[ "${OPENROUTER_ALLOW_PAID_DISPATCH:-}" != "1" ]]; then
        _fail_config "OPENROUTER_ALLOW_PAID_DISPATCH must be explicitly set to 1."
    fi
}

_validate_spend_ceiling() {
    local LC_ALL=C
    local raw="${OPENROUTER_SPEND_CEILING_USD:-}"

    if [[ -z "$raw" ]]; then
        _fail_config "OPENROUTER_SPEND_CEILING_USD must be explicitly set to a finite positive number (> 0)."
    fi

    # Strict unsigned decimal/scientific number with no surrounding whitespace or trailing junk.
    if [[ ! "$raw" =~ ^([0-9]+(\.[0-9]+)?|\.[0-9]+)([eE][+-]?[0-9]+)?$ ]]; then
        _fail_config "OPENROUTER_SPEND_CEILING_USD must be a finite positive number (> 0)."
    fi

    local mant="$raw" exp_str=""
    if [[ "$raw" == *[eE]* ]]; then
        mant="${raw%%[eE]*}"
        exp_str="${raw#*[eE]}"
    fi

    local int_part="$mant" frac_part=""
    if [[ "$mant" == *.* ]]; then
        int_part="${mant%%.*}"
        frac_part="${mant#*.}"
    fi

    int_part="${int_part#"${int_part%%[!0]*}"}"
    local mant_ord=0 sig_digits=""
    if [[ -n "$int_part" ]]; then
        mant_ord=$(( ${#int_part} - 1 ))
        sig_digits="${int_part}${frac_part}"
    else
        local frac_nz="${frac_part#"${frac_part%%[!0]*}"}"
        if [[ -z "$frac_nz" ]]; then
            _fail_config "OPENROUTER_SPEND_CEILING_USD must be a finite positive number (> 0)."
        fi
        local leading_zeros=$(( ${#frac_part} - ${#frac_nz} ))
        mant_ord=$(( -(leading_zeros + 1) ))
        sig_digits="$frac_nz"
    fi

    local exp_val=0
    if [[ -n "$exp_str" ]]; then
        local exp_sign=1
        if [[ "$exp_str" == -* ]]; then
            exp_sign=-1
            exp_str="${exp_str#-}"
        elif [[ "$exp_str" == +* ]]; then
            exp_str="${exp_str#+}"
        fi
        exp_str="${exp_str#"${exp_str%%[!0]*}"}"
        if [[ -z "$exp_str" ]]; then
            exp_val=0
        elif (( ${#exp_str} > 4 )); then
            exp_val=$(( exp_sign * 9999 ))
        else
            exp_val=$(( exp_sign * 10#$exp_str ))
        fi
    fi

    local total_ord=$(( mant_ord + exp_val ))
    if (( total_ord < -323 )); then
        _fail_config "OPENROUTER_SPEND_CEILING_USD underflows to zero; must be a finite positive number (> 0)."
    fi
    if (( total_ord > 308 )); then
        _fail_config "OPENROUTER_SPEND_CEILING_USD overflows finite numeric bounds."
    fi
    if (( total_ord == 308 )); then
        local padded="${sig_digits}00000000000000000"
        padded="${padded:0:17}"
        if [[ "$padded" > "17976931348623157" ]]; then
            _fail_config "OPENROUTER_SPEND_CEILING_USD overflows finite numeric bounds."
        fi
    fi
}

_validate_openrouter_api_key() {
    local LC_ALL=C
    local key="${OPENROUTER_API_KEY:-}"

    # 1. Missing or empty
    if [[ -z "$key" ]]; then
        _fail_config "OPENROUTER_API_KEY is not set."
    fi

    # 2. Strict printable ASCII only (^[\x21-\x7e]+$): rejects all ASCII/Unicode
    # whitespace (including NBSP \u00a0), control chars, and non-ASCII bytes.
    if [[ ! "$key" =~ ^[!-~]+$ ]]; then
        _fail_config "OPENROUTER_API_KEY must contain only printable ASCII characters (no whitespace, control, or non-ASCII characters)."
    fi

    # 3. Unexpanded env/template placeholders (Claude Code '${...}', shell '$...',
    # mustache '{{...}}', Windows '%...%', and angle-bracket '<...>' anywhere)
    if [[ "$key" == '$'* || "$key" == *'${'* || "$key" == *'{{'* || "$key" == *'}}'* \
       || "$key" == *'<'* || "$key" == *'>'* || "$key" == *'%'?*'%'* ]]; then
        _fail_config "OPENROUTER_API_KEY contains an unexpanded variable or template placeholder."
    fi

    # 4. Placeholder literals, ellipses, or placeholder prefixes/substrings
    local lower="${key,,}"
    if [[ "$key" == *"..."* ]] || _is_placeholder_word "$key"; then
        _fail_config "OPENROUTER_API_KEY appears to be a placeholder value."
    fi
    if [[ "$lower" =~ ^(your|replace|change|insert|placeholder|dummy|fake|mock|example|sample|redacted|todo|tbd|unset|none|null|empty|disabled|test(ing)?)([-_.]|$) ]]; then
        _fail_config "OPENROUTER_API_KEY appears to be a placeholder value."
    fi
    if [[ "$lower" =~ (placeholder|changeme|replace[-_]?me|your[-_]?api[-_]?key|your[-_]?openrouter[-_]?(api[-_]?)?key|insert[-_]?key|xxxx) ]]; then
        _fail_config "OPENROUTER_API_KEY appears to be a placeholder value."
    fi

    # 5. sk-* prefixed keys must have a realistic, non-placeholder body (>= 12 chars)
    if [[ "$lower" == sk-* ]]; then
        local body="$key"
        if [[ "$lower" =~ ^sk-or-v[0-9]+- ]]; then
            body="${key#*-*-*-}"
        elif [[ "$lower" == sk-or-* ]]; then
            body="${key#*-*-}"
        else
            body="${key#*-}"
        fi
        local body_lower="${body,,}"
        if (( ${#body} < 12 )) || _is_placeholder_word "$body" || \
           [[ "$body_lower" =~ ^(your|replace|change|insert|placeholder|dummy|fake|mock|example|sample|redacted|todo|tbd|unset|none|null|empty|disabled|test(ing)?)([-_.]|$) ]] || \
           [[ "$body_lower" =~ (placeholder|changeme|replace[-_]?me|your[-_]?api[-_]?key|insert[-_]?key|xxxx) ]] || \
           _has_low_entropy "$body"; then
            _fail_config "OPENROUTER_API_KEY has a placeholder or invalid key body."
        fi
    fi

    # 6. Minimum realistic length + non-trivial entropy
    if (( ${#key} < 16 )); then
        _fail_config "OPENROUTER_API_KEY is shorter than 16 characters."
    fi
    if _has_low_entropy "$key"; then
        _fail_config "OPENROUTER_API_KEY appears to be a repeated placeholder value."
    fi
}

# Enforce ALL Hard Invariant #1 guards BEFORE any subprocess (node, npm ci, npm run build).
_validate_paid_dispatch_opt_in
_validate_spend_ceiling
_validate_openrouter_api_key

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER_DIR="${SCRIPT_DIR}/../mcp-servers/openrouter-dispatch"

if ! command -v node &>/dev/null; then
    echo "Node.js not found — openrouter-dispatch MCP server disabled." >&2
    exit 78
fi

# Auto-build if dist/ missing (only reached when opt-in, ceiling, and key all pass)
if [[ ! -f "${SERVER_DIR}/dist/index.js" ]]; then
    echo "Building openrouter-dispatch MCP server..." >&2
    (cd "$SERVER_DIR" && npm ci && npm run build) >&2
fi

exec node "${SERVER_DIR}/dist/index.js" "$@"
