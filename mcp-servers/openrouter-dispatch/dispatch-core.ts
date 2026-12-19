import { randomUUID } from "node:crypto";
import * as fs from "node:fs";
import { z } from "zod";

// ---------------------------------------------------------------------------
// Hard Invariant #1: Zero implicit paid spend & fail-closed authorization
//
// openrouter-dispatch MUST NEVER make an outbound HTTP request, launch a
// subprocess, touch persistent state, or incur spend unless ALL THREE hold:
//   1. OPENROUTER_ALLOW_PAID_DISPATCH === "1" (explicit paid opt-in)
//   2. OPENROUTER_SPEND_CEILING_USD is an explicit finite positive number (> 0)
//   3. OPENROUTER_API_KEY is an explicit, printable-ASCII, non-placeholder key
// No unbounded defaults, no .env / secrets-file fallback, no raw key reflection.
// ---------------------------------------------------------------------------

export const OPENROUTER_CHAT_COMPLETIONS_URL =
  "https://openrouter.ai/api/v1/chat/completions";

export const MIN_API_KEY_LENGTH = 16;

export type ApiKeyRejectionCode =
  | "missing"
  | "whitespace"
  | "non_ascii"
  | "unexpanded_template"
  | "placeholder"
  | "too_short";

export type ApiKeyValidationResult =
  | { ok: true; apiKey: string }
  | { ok: false; code: ApiKeyRejectionCode; reason: string };

export type PaidDispatchErrorKind =
  | "unauthorized_paid_dispatch_disabled"
  | "unauthorized_invalid_spend_ceiling"
  | "unauthorized_missing_api_key";

export type PaidDispatchRejectionCode =
  | "paid_dispatch_disabled"
  | "invalid_spend_ceiling"
  | ApiKeyRejectionCode;

export type PaidDispatchAuthResult =
  | { ok: true; apiKey: string; spendCeilingUsd: number }
  | {
      ok: false;
      error: PaidDispatchErrorKind;
      code: PaidDispatchRejectionCode;
      reason: string;
    };

const PLACEHOLDER_EXACT = new Set([
  "changeme",
  "placeholder",
  "replace",
  "replaceme",
  "yourapikey",
  "yourkey",
  "youropenrouterkey",
  "youropenrouterapikey",
  "apikey",
  "openrouterapikey",
  "openrouterkey",
  "insertkey",
  "insertkeyhere",
  "todo",
  "tbd",
  "none",
  "null",
  "nil",
  "undefined",
  "empty",
  "unset",
  "disabled",
  "off",
  "false",
  "true",
  "test",
  "testing",
  "dummy",
  "fake",
  "mock",
  "example",
  "sample",
  "redacted",
  "secret",
  "token",
  "key",
]);

const PLACEHOLDER_PREFIX_RE =
  /^(?:your|replace|change|insert|placeholder|dummy|fake|mock|example|sample|redacted|todo|tbd|unset|none|null|empty|disabled|test(?:ing)?)(?:[-_.]|$)/i;

const PLACEHOLDER_SUBSTRING_RE =
  /(?:placeholder|changeme|replace[-_]?me|your[-_]?api[-_]?key|your[-_]?openrouter[-_]?(?:api[-_]?)?key|insert[-_]?key|xxxx)/i;

const STRICT_PRINTABLE_ASCII_RE = /^[\x21-\x7e]+$/;
const WHITESPACE_OR_CONTROL_RE =
  /[\s\u00a0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u3000\ufeff\x00-\x1f\x7f]/;
const STRICT_POSITIVE_NUMBER_RE =
  /^(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?$/;

function normalizeToken(value: string): string {
  return value.toLowerCase().replace(/[-_.]/g, "");
}

function hasLowEntropy(value: string): boolean {
  return new Set(value).size <= 2;
}

/** Validate explicit paid-dispatch opt-in: must be strictly "1". */
export function validatePaidDispatchOptIn(
  raw: string | undefined,
):
  | { ok: true }
  | {
      ok: false;
      error: "unauthorized_paid_dispatch_disabled";
      code: "paid_dispatch_disabled";
      reason: string;
    } {
  if (raw === "1") {
    return { ok: true };
  }
  return {
    ok: false,
    error: "unauthorized_paid_dispatch_disabled",
    code: "paid_dispatch_disabled",
    reason:
      "OPENROUTER_ALLOW_PAID_DISPATCH must be explicitly set to '1' to enable paid OpenRouter dispatch.",
  };
}

/** Validate explicit finite positive spend ceiling (> 0, no unbounded default). */
export function validateSpendCeiling(
  raw: string | undefined,
):
  | { ok: true; spendCeilingUsd: number }
  | {
      ok: false;
      error: "unauthorized_invalid_spend_ceiling";
      code: "invalid_spend_ceiling";
      reason: string;
    } {
  if (typeof raw !== "string" || !STRICT_POSITIVE_NUMBER_RE.test(raw)) {
    return {
      ok: false,
      error: "unauthorized_invalid_spend_ceiling",
      code: "invalid_spend_ceiling",
      reason:
        "OPENROUTER_SPEND_CEILING_USD must be explicitly set to a finite positive number (> 0).",
    };
  }
  const parsed = Number(raw);
  if (!Number.isFinite(parsed) || parsed <= 0) {
    return {
      ok: false,
      error: "unauthorized_invalid_spend_ceiling",
      code: "invalid_spend_ceiling",
      reason:
        "OPENROUTER_SPEND_CEILING_USD must be explicitly set to a finite positive number (> 0).",
    };
  }
  return { ok: true, spendCeilingUsd: parsed };
}

/** Validate an OpenRouter API key fail-closed.
 * Never includes the raw key value in returned error messages. */
export function validateApiKey(
  rawKey: string | undefined,
): ApiKeyValidationResult {
  if (typeof rawKey !== "string" || rawKey.length === 0) {
    return {
      ok: false,
      code: "missing",
      reason: "OPENROUTER_API_KEY is not set.",
    };
  }

  if (rawKey.trim().length === 0) {
    return {
      ok: false,
      code: "whitespace",
      reason: "OPENROUTER_API_KEY is empty or whitespace-only.",
    };
  }

  if (WHITESPACE_OR_CONTROL_RE.test(rawKey)) {
    return {
      ok: false,
      code: "whitespace",
      reason:
        "OPENROUTER_API_KEY must not contain whitespace or control characters.",
    };
  }

  if (!STRICT_PRINTABLE_ASCII_RE.test(rawKey)) {
    return {
      ok: false,
      code: "non_ascii",
      reason:
        "OPENROUTER_API_KEY must contain only printable ASCII characters.",
    };
  }

  if (
    rawKey.startsWith("$") ||
    rawKey.includes("${") ||
    rawKey.includes("{{") ||
    rawKey.includes("}}") ||
    /[<>]/.test(rawKey) ||
    /%[^%]+%/.test(rawKey)
  ) {
    return {
      ok: false,
      code: "unexpanded_template",
      reason:
        "OPENROUTER_API_KEY contains an unexpanded variable or template placeholder.",
    };
  }

  if (
    rawKey.includes("...") ||
    PLACEHOLDER_EXACT.has(normalizeToken(rawKey)) ||
    PLACEHOLDER_PREFIX_RE.test(rawKey) ||
    PLACEHOLDER_SUBSTRING_RE.test(rawKey)
  ) {
    return {
      ok: false,
      code: "placeholder",
      reason: "OPENROUTER_API_KEY appears to be a placeholder value.",
    };
  }

  if (/^sk-/i.test(rawKey)) {
    const body = rawKey.replace(/^sk-(?:or-(?:v\d+-)?)?/i, "");
    if (
      body.length < 12 ||
      PLACEHOLDER_EXACT.has(normalizeToken(body)) ||
      PLACEHOLDER_PREFIX_RE.test(body) ||
      PLACEHOLDER_SUBSTRING_RE.test(body) ||
      hasLowEntropy(body)
    ) {
      return {
        ok: false,
        code: "placeholder",
        reason: "OPENROUTER_API_KEY has a placeholder or invalid key body.",
      };
    }
  }

  if (rawKey.length < MIN_API_KEY_LENGTH) {
    return {
      ok: false,
      code: "too_short",
      reason: `OPENROUTER_API_KEY is shorter than ${MIN_API_KEY_LENGTH} characters.`,
    };
  }

  if (hasLowEntropy(rawKey)) {
    return {
      ok: false,
      code: "placeholder",
      reason: "OPENROUTER_API_KEY appears to be a repeated placeholder value.",
    };
  }

  return { ok: true, apiKey: rawKey };
}

/** Resolve an explicitly configured OPENROUTER_API_KEY from env only.
 * Never reads .env, secrets files, or default fallback keys. */
export function resolveAuthorizedApiKey(
  env: NodeJS.ProcessEnv = process.env,
): ApiKeyValidationResult {
  return validateApiKey(env.OPENROUTER_API_KEY);
}

/** Resolve full Hard Invariant #1 authorization from env only:
 *  1. OPENROUTER_ALLOW_PAID_DISPATCH === "1"
 *  2. OPENROUTER_SPEND_CEILING_USD finite positive number (> 0)
 *  3. OPENROUTER_API_KEY passes strict printable-ASCII non-placeholder checks. */
export function resolvePaidDispatchAuth(
  env: NodeJS.ProcessEnv = process.env,
): PaidDispatchAuthResult {
  const optIn = validatePaidDispatchOptIn(env.OPENROUTER_ALLOW_PAID_DISPATCH);
  if (!optIn.ok) {
    return optIn;
  }

  const ceiling = validateSpendCeiling(env.OPENROUTER_SPEND_CEILING_USD);
  if (!ceiling.ok) {
    return ceiling;
  }

  const key = validateApiKey(env.OPENROUTER_API_KEY);
  if (!key.ok) {
    return {
      ok: false,
      error: "unauthorized_missing_api_key",
      code: key.code,
      reason: key.reason,
    };
  }

  return {
    ok: true,
    apiKey: key.apiKey,
    spendCeilingUsd: ceiling.spendCeilingUsd,
  };
}

function escapeRegExpChar(ch: string): string {
  return ch.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function hexBytePattern(code: number): string {
  const hex = code.toString(16).padStart(2, "0");
  return [...hex]
    .map((c) => (/[a-f]/i.test(c) ? `[${c.toLowerCase()}${c.toUpperCase()}]` : c))
    .join("");
}

/** Build a linear-time regex matching `key` verbatim or with any character
 * single- or double-percent-encoded in uppercase, lowercase, or mixed hex. */
function buildPercentEncodedKeyRegex(key: string): RegExp {
  const parts: string[] = [];
  for (let i = 0; i < key.length; i++) {
    const ch = key[i];
    const code = key.charCodeAt(i);
    if (code <= 0x7f) {
      const hex = hexBytePattern(code);
      parts.push(`(?:${escapeRegExpChar(ch)}|%(?:25)?${hex})`);
    } else {
      const utf8Bytes = Buffer.from(ch, "utf8");
      const seq = [...utf8Bytes]
        .map((b) => `%(?:25)?${hexBytePattern(b)}`)
        .join("");
      parts.push(`(?:${escapeRegExpChar(ch)}|${seq})`);
    }
  }
  return new RegExp(parts.join(""), "g");
}

const UNICODE_WHITESPACE_RE = /\s/;

function isWhitespaceChar(ch: string): boolean {
  const code = ch.charCodeAt(0);
  if (code <= 0x20) {
    return (
      code === 0x20 ||
      code === 0x09 ||
      code === 0x0a ||
      code === 0x0d ||
      code === 0x0b ||
      code === 0x0c
    );
  }
  return code >= 0x80 && UNICODE_WHITESPACE_RE.test(ch);
}

function isBearerDelimiter(ch: string): boolean {
  return (
    ch === '"' ||
    ch === "'" ||
    ch === "," ||
    ch === ";" ||
    ch === "}" ||
    ch === ")" ||
    ch === "<" ||
    ch === ">" ||
    ch === "`" ||
    isWhitespaceChar(ch)
  );
}

/** Match a single case-insensitive percent-encoded whitespace sequence at
 * `pos`: %20 (space), %09 (tab), %0a (LF), %0b (VT), %0c (FF), %0d (CR), or
 * %c2%a0 (UTF-8 NBSP). Returns chars consumed (3 or 6) or 0. */
function matchPercentEncodedWhitespace(text: string, pos: number): number {
  if (text[pos] !== "%" || pos + 2 >= text.length) return 0;
  const h1 = text[pos + 1];
  const h2 = text[pos + 2];
  if (
    (h1 === "2" && h2 === "0") ||
    (h1 === "0" &&
      (h2 === "9" ||
        h2 === "a" ||
        h2 === "A" ||
        h2 === "b" ||
        h2 === "B" ||
        h2 === "c" ||
        h2 === "C" ||
        h2 === "d" ||
        h2 === "D"))
  ) {
    return 3;
  }
  if (
    pos + 5 < text.length &&
    (h1 === "c" || h1 === "C") &&
    h2 === "2" &&
    text[pos + 3] === "%" &&
    (text[pos + 4] === "a" || text[pos + 4] === "A") &&
    text[pos + 5] === "0"
  ) {
    return 6;
  }
  return 0;
}

/** Linear-time, zero-backtracking Bearer token redactor.
 * Matches word-bounded `Bearer` (case-insensitive) followed by one or more
 * Unicode whitespace chars (`/\s/`, covering space, tab, CR, LF, NBSP, etc.)
 * or case-insensitive percent-encoded whitespace sequences (`%20`, `%09`,
 * `%0a`, `%0d`, `%c2%a0`) and a non-empty token. Runs in strictly O(N) time
 * with zero nested quantifiers. */
function redactBearerTokens(text: string): string {
  const bearerRe = /\bBearer/gi;
  let out = "";
  let cursor = 0;
  let match: RegExpExecArray | null;

  while ((match = bearerRe.exec(text)) !== null) {
    const start = match.index;
    let pos = start + match[0].length;

    let sawSep = false;
    while (pos < text.length) {
      const ch = text[pos];
      if (isWhitespaceChar(ch)) {
        sawSep = true;
        pos += 1;
        continue;
      }
      const pctLen = matchPercentEncodedWhitespace(text, pos);
      if (pctLen > 0) {
        sawSep = true;
        pos += pctLen;
        continue;
      }
      break;
    }

    if (!sawSep || pos >= text.length) {
      bearerRe.lastIndex = pos;
      continue;
    }

    const tokenStart = pos;
    while (pos < text.length) {
      const ch = text[pos];
      if (isBearerDelimiter(ch)) break;
      if (matchPercentEncodedWhitespace(text, pos) > 0) break;
      pos += 1;
    }

    if (pos === tokenStart) {
      bearerRe.lastIndex = pos;
      continue;
    }

    // If `Bearer` is followed by another `Bearer` keyword (e.g.
    // `Bearer\nBearer synthetic_value`), advance to the second `Bearer` so the
    // actual credential is redacted rather than left exposed.
    if (
      pos - tokenStart === 6 &&
      text.slice(tokenStart, pos).toLowerCase() === "bearer"
    ) {
      bearerRe.lastIndex = tokenStart;
      continue;
    }

    out += text.slice(cursor, start) + "Bearer [REDACTED]";
    cursor = pos;
    bearerRe.lastIndex = pos;
  }

  return cursor === 0 ? text : out + text.slice(cursor);
}

/** Redact any reflected active API key (raw or case-insensitive percent-encoded),
 * Bearer tokens, or sk-or-* tokens from upstream HTTP error bodies and
 * exception messages before returning output. Strictly O(N) with zero nested
 * quantifiers. */
export function redactSecrets(text: string, activeApiKey?: string): string {
  let out = text;
  if (activeApiKey && activeApiKey.length > 0) {
    out = out.split(activeApiKey).join("[REDACTED]");
    out = out.replace(buildPercentEncodedKeyRegex(activeApiKey), "[REDACTED]");
    const encoded = encodeURIComponent(activeApiKey);
    if (encoded !== activeApiKey) {
      out = out.split(encoded).join("[REDACTED]");
      out = out.split(encoded.toLowerCase()).join("[REDACTED]");
    }
  }
  out = redactBearerTokens(out);
  out = out.replace(/sk-or-[A-Za-z0-9._-]{4,}/gi, "[REDACTED]");
  return out;
}

// ---------------------------------------------------------------------------
// Configuration parsing
//
// Everything here is pure / dependency-free so it can be unit-tested without
// starting the MCP server (which exits 78 unless authorized).
// ---------------------------------------------------------------------------

/** Default model allowlist — common, reasonably-priced OpenRouter models.
 * Overridable via OPENROUTER_MODEL_ALLOWLIST (comma-separated). This bounds an
 * injection-steered agent from dispatching an arbitrarily expensive model. */
export const DEFAULT_MODEL_ALLOWLIST = [
  "deepseek/deepseek-chat",
  "deepseek/deepseek-r1",
  "openai/gpt-4o-mini",
  "openai/gpt-4o",
  "anthropic/claude-3.5-haiku",
  "anthropic/claude-3.5-sonnet",
  "google/gemini-2.0-flash-001",
  "google/gemini-flash-1.5",
  "meta-llama/llama-3.3-70b-instruct",
  "qwen/qwen-2.5-72b-instruct",
] as const;

/** Length caps for free-text fields. A huge prompt is both a cost vector
 * (tokens billed scale with input length) and an injection surface. */
export const DEFAULT_PROMPT_MAX_CHARS = 200_000;
export const DEFAULT_SYSTEM_PROMPT_MAX_CHARS = 50_000;

/** Upper bound for max_tokens on the response, independent of cost reservation. */
export const DEFAULT_MAX_TOKENS_CEILING = 32_000;

/** Conservative per-call cost estimate (USD) reserved at admission and used as
 * the fallback debit when OpenRouter omits usage.total_cost. Overridable via
 * OPENROUTER_ESTIMATED_CALL_COST_USD. The default is deliberately generous so
 * concurrent admission cannot collectively overshoot the ceiling, and so an
 * un-priced response never drifts the ledger downward to zero. */
export const DEFAULT_ESTIMATED_CALL_COST_USD = 0.5;

/** Advisory TTL metadata (ms) stamped on persisted spend reservations.
 * NOTE (IF-R4-1): Reservations are NEVER pruned on wall-clock expiry while
 * their owner PID is alive (or returns EPERM/EACCES); pruning occurs ONLY when
 * `process.kill(pid, 0)` definitively throws `ESRCH`. */
export const DEFAULT_RESERVATION_TTL_MS = 5 * 60 * 1000;

export type DispatchConfig = {
  modelAllowlist: readonly string[];
  promptMaxChars: number;
  systemPromptMaxChars: number;
  maxTokensCeiling: number;
  estimatedCallCostUsd: number;
  reservationTtlMs?: number;
};

function parsePositiveFloat(
  value: string | undefined,
  fallback: number,
): number {
  if (value === undefined) return fallback;
  const n = Number.parseFloat(value);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

function parsePositiveInt(value: string | undefined, fallback: number): number {
  if (value === undefined) return fallback;
  const n = Number.parseInt(value, 10);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

/** Build the dispatch config from process.env (or a provided env map for tests). */
export function loadDispatchConfig(
  env: NodeJS.ProcessEnv = process.env,
): DispatchConfig {
  const rawList = env.OPENROUTER_MODEL_ALLOWLIST;
  const modelAllowlist = rawList
    ? rawList
        .split(",")
        .map((s) => s.trim())
        .filter((s) => s.length > 0)
    : [...DEFAULT_MODEL_ALLOWLIST];

  return {
    modelAllowlist:
      modelAllowlist.length > 0 ? modelAllowlist : [...DEFAULT_MODEL_ALLOWLIST],
    promptMaxChars: parsePositiveInt(
      env.OPENROUTER_PROMPT_MAX_CHARS,
      DEFAULT_PROMPT_MAX_CHARS,
    ),
    systemPromptMaxChars: parsePositiveInt(
      env.OPENROUTER_SYSTEM_PROMPT_MAX_CHARS,
      DEFAULT_SYSTEM_PROMPT_MAX_CHARS,
    ),
    maxTokensCeiling: parsePositiveInt(
      env.OPENROUTER_MAX_TOKENS_CEILING,
      DEFAULT_MAX_TOKENS_CEILING,
    ),
    estimatedCallCostUsd: parsePositiveFloat(
      env.OPENROUTER_ESTIMATED_CALL_COST_USD,
      DEFAULT_ESTIMATED_CALL_COST_USD,
    ),
    reservationTtlMs: parsePositiveInt(
      env.OPENROUTER_RESERVATION_TTL_MS,
      DEFAULT_RESERVATION_TTL_MS,
    ),
  };
}

// ---------------------------------------------------------------------------
// Input schema
// ---------------------------------------------------------------------------

export type DispatchInput = {
  model_id: string;
  prompt: string;
  system_prompt?: string;
  max_tokens: number;
};

/** Build the zod raw-shape for the review_with_model tool, constrained by config.
 * model_id is restricted to the allowlist; prompt/system_prompt are length-capped;
 * max_tokens is bounded by the configured ceiling. */
export function buildInputSchema(config: DispatchConfig) {
  // z.enum requires a non-empty tuple of string literals. The allowlist is
  // validated non-empty by loadDispatchConfig.
  const allowed = config.modelAllowlist as readonly [string, ...string[]];

  return {
    model_id: z
      .enum(allowed)
      .describe(
        `OpenRouter model ID. Must be one of the allowlisted models: ${config.modelAllowlist.join(", ")}`,
      ),
    prompt: z
      .string()
      .min(1)
      .max(config.promptMaxChars)
      .describe(`The review prompt to send (max ${config.promptMaxChars} chars)`),
    system_prompt: z
      .string()
      .max(config.systemPromptMaxChars)
      .optional()
      .describe(
        `System prompt for the model (max ${config.systemPromptMaxChars} chars)`,
      ),
    max_tokens: z
      .number()
      .int()
      .positive()
      .max(config.maxTokensCeiling)
      .optional()
      .default(4096)
      .describe(`Max tokens in response (1..${config.maxTokensCeiling})`),
  };
}

// ---------------------------------------------------------------------------
// Spend ledger: cross-process reservation + strict validation + ESRCH pruning
// ---------------------------------------------------------------------------

export const STATE_SCHEMA_VERSION = 2;

export class StateCorruptPendingReservationsError extends Error {
  readonly error = "state_corrupt_pending_reservations" as const;

  constructor(message: string) {
    super(message);
    this.name = "StateCorruptPendingReservationsError";
  }
}

export type PendingReservation = {
  id: string;
  amount_usd: number;
  pid: number;
  created_at_ms: number;
  expires_at_ms?: number;
};

export type PendingReservationMap = Record<string, PendingReservation>;

export type PersistedState = {
  state_schema_version: typeof STATE_SCHEMA_VERSION;
  tokenBucket: number;
  lastRefill: number;
  cumulativeSpendUsd: number;
  pending_reservations: PendingReservationMap;
  updatedAt: string;
};

export type ParsedPersistedState = {
  state_schema_version: typeof STATE_SCHEMA_VERSION;
  tokenBucket?: number;
  lastRefill?: number;
  cumulativeSpendUsd: number;
  pending_reservations: PendingReservationMap;
};

export type ProcessAliveCheck = (pid: number) => boolean;

/** Verify whether a process ID is alive.
 * ONLY returns `false` when `process.kill(pid, 0)` definitively throws `ESRCH`
 * (process does not exist). If `kill(pid, 0)` succeeds OR throws `EPERM`,
 * `EACCES`, or any other error, returns `true` (fail closed — retain hold). */
export function isProcessAlive(pid: number): boolean {
  if (!Number.isSafeInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (err: unknown) {
    const code = (err as NodeJS.ErrnoException | undefined)?.code;
    return code !== "ESRCH";
  }
}

// ---------------------------------------------------------------------------
// POSIX-atomic cross-process lockfile protocol (IF-R5-1)
//
// Publishes complete JSON lock metadata ({ pid, nonce, created_at_ms }) via
// private temp file (mode 0600) + flush/close + atomic fs.linkSync(tmp, lock)
// so the lockfile NEVER appears empty or half-written. Reclaims a lockfile
// ONLY on positive proof of owner death (valid parsed { pid, nonce } AND
// process.kill(pid, 0) === ESRCH) serialized under an atomic `.reclaim` guard,
// NEVER on wall-clock mtime/TTL and NEVER when empty, unreadable, or invalid.
// Release unlinks ONLY when the on-disk lockfile matches our exact pid+nonce.
// ---------------------------------------------------------------------------

export type LockMetadata = {
  pid: number;
  nonce: string;
  created_at_ms: number;
};

export type LockInspection =
  | { status: "valid"; meta: LockMetadata }
  | { status: "missing" }
  | { status: "invalid" }
  | { status: "unreadable" };

export type AcquireFileLockOptions = {
  waitMs?: number;
  pollMs?: number;
  pid?: number;
  nowMs?: () => number;
  monotonicNowMs?: () => number;
  isProcessAlive?: ProcessAliveCheck;
  nonceFactory?: () => string;
};

const MAX_LOCKFILE_BYTES = 4096;

/** Strictly parse lockfile JSON metadata. Returns `null` on empty, truncated,
 * malformed, or wrong-typed input so unknown lockfiles always fail closed. */
export function parseLockMetadata(raw: string): LockMetadata | null {
  if (raw.length === 0) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!isPlainObject(parsed)) return null;
  const { pid, nonce, created_at_ms } = parsed;
  if (typeof pid !== "number" || !Number.isSafeInteger(pid) || pid <= 0) {
    return null;
  }
  if (
    typeof nonce !== "string" ||
    nonce.trim().length === 0 ||
    nonce !== nonce.trim()
  ) {
    return null;
  }
  if (
    typeof created_at_ms !== "number" ||
    !Number.isFinite(created_at_ms) ||
    created_at_ms <= 0
  ) {
    return null;
  }
  return { pid, nonce, created_at_ms };
}

/** Inspect an existing lockfile without following symlinks or blocking on
 * special files. Empty, unreadable, non-regular, or unparseable lockfiles are
 * never classified as reclaimable. */
export function readLockMetadata(lockPath: string): LockInspection {
  let st: fs.Stats;
  try {
    st = fs.lstatSync(lockPath);
  } catch (err: unknown) {
    const code = (err as NodeJS.ErrnoException | undefined)?.code;
    return code === "ENOENT" ? { status: "missing" } : { status: "unreadable" };
  }
  if (!st.isFile() || st.size === 0 || st.size > MAX_LOCKFILE_BYTES) {
    return { status: "invalid" };
  }
  let raw: string;
  try {
    raw = fs.readFileSync(lockPath, "utf8");
  } catch (err: unknown) {
    const code = (err as NodeJS.ErrnoException | undefined)?.code;
    return code === "ENOENT" ? { status: "missing" } : { status: "unreadable" };
  }
  const meta = parseLockMetadata(raw);
  return meta ? { status: "valid", meta } : { status: "invalid" };
}

function writeAllSync(fd: number, buf: Buffer): void {
  let offset = 0;
  while (offset < buf.length) {
    const written = fs.writeSync(fd, buf, offset, buf.length - offset);
    if (written <= 0) {
      throw new Error("Short write while creating atomic lockfile");
    }
    offset += written;
  }
}

function publishAtomicLockFile(
  targetPath: string,
  meta: LockMetadata,
): boolean {
  const tmpPath = `${targetPath}.tmp.${meta.pid}.${meta.nonce}`;
  const payload = Buffer.from(JSON.stringify(meta), "utf8");
  let fd: number | undefined;
  let tmpCreated = false;
  try {
    fd = fs.openSync(tmpPath, "wx", 0o600);
    tmpCreated = true;
    writeAllSync(fd, payload);
    try {
      fs.fsyncSync(fd);
    } catch (syncErr: unknown) {
      const syncCode = (syncErr as NodeJS.ErrnoException | undefined)?.code;
      if (
        syncCode !== "EINVAL" &&
        syncCode !== "ENOTSUP" &&
        syncCode !== "EROFS"
      ) {
        throw syncErr;
      }
    }
    fs.closeSync(fd);
    fd = undefined;

    try {
      fs.linkSync(tmpPath, targetPath);
      return true;
    } catch (linkErr: unknown) {
      const linkCode = (linkErr as NodeJS.ErrnoException | undefined)?.code;
      if (linkCode === "EEXIST") {
        return false;
      }
      throw linkErr;
    }
  } finally {
    if (fd !== undefined) {
      try {
        fs.closeSync(fd);
      } catch {
        // Ignore close error during cleanup.
      }
    }
    if (tmpCreated) {
      try {
        fs.unlinkSync(tmpPath);
      } catch {
        // Best-effort cleanup of our private temporary file.
      }
    }
  }
}

/** Release `lockPath` ONLY when its on-disk JSON metadata still matches our
 * exact `ownerPid` and `expectedNonce`. Never unlinks a foreign lockfile. */
export function releaseLockByNonce(
  lockPath: string,
  ownerPid: number,
  expectedNonce: string,
): boolean {
  const current = readLockMetadata(lockPath);
  if (
    current.status !== "valid" ||
    current.meta.pid !== ownerPid ||
    current.meta.nonce !== expectedNonce
  ) {
    return false;
  }
  try {
    fs.unlinkSync(lockPath);
    return true;
  } catch {
    return false;
  }
}

function tryReclaimDeadLock(
  lockPath: string,
  deadCandidate: LockMetadata,
  ctx: {
    ownerPid: number;
    getNowMs: () => number;
    checkAlive: ProcessAliveCheck;
    makeNonce: () => string;
  },
): boolean {
  const reclaimPath = `${lockPath}.reclaim`;
  const reclaimNonce = ctx.makeNonce();
  const reclaimMeta: LockMetadata = {
    pid: ctx.ownerPid,
    nonce: reclaimNonce,
    created_at_ms: ctx.getNowMs(),
  };

  if (!publishAtomicLockFile(reclaimPath, reclaimMeta)) {
    // Another process holds `<lockPath>.reclaim`. Recover only if that guard's
    // owner PID is provably dead (ESRCH), serialized via `<reclaimPath>.recover`
    // so a SIGKILLed reclaimer cannot wedge future lock acquisition.
    const existingGuard = readLockMetadata(reclaimPath);
    if (
      existingGuard.status === "valid" &&
      !ctx.checkAlive(existingGuard.meta.pid)
    ) {
      const recoverPath = `${reclaimPath}.recover`;
      const recoverNonce = ctx.makeNonce();
      const recoverMeta: LockMetadata = {
        pid: ctx.ownerPid,
        nonce: recoverNonce,
        created_at_ms: ctx.getNowMs(),
      };
      if (publishAtomicLockFile(recoverPath, recoverMeta)) {
        try {
          const currentGuard = readLockMetadata(reclaimPath);
          if (
            currentGuard.status === "valid" &&
            currentGuard.meta.pid === existingGuard.meta.pid &&
            currentGuard.meta.nonce === existingGuard.meta.nonce &&
            !ctx.checkAlive(currentGuard.meta.pid)
          ) {
            try {
              fs.unlinkSync(reclaimPath);
            } catch (err: unknown) {
              if ((err as NodeJS.ErrnoException)?.code !== "ENOENT") {
                throw err;
              }
            }
          }
        } finally {
          releaseLockByNonce(recoverPath, ctx.ownerPid, recoverNonce);
        }
      }
    }
    return false;
  }

  try {
    // Re-read lockPath while exclusively holding `<lockPath>.reclaim` and
    // require BOTH matching dead PID (ESRCH) AND matching nonce before unlink.
    const current = readLockMetadata(lockPath);
    if (
      current.status === "valid" &&
      current.meta.pid === deadCandidate.pid &&
      current.meta.nonce === deadCandidate.nonce &&
      !ctx.checkAlive(current.meta.pid)
    ) {
      try {
        fs.unlinkSync(lockPath);
        return true;
      } catch (err: unknown) {
        if ((err as NodeJS.ErrnoException)?.code === "ENOENT") {
          return false;
        }
        throw err;
      }
    }
    return false;
  } finally {
    releaseLockByNonce(reclaimPath, ctx.ownerPid, reclaimNonce);
  }
}

/** Acquire a cross-process POSIX-atomic lockfile at `lockPath`.
 * Returns an idempotent async release function that unlinks `lockPath` ONLY
 * when its on-disk nonce still matches this acquisition's nonce. */
export async function acquireFileLock(
  lockPath: string,
  options: AcquireFileLockOptions = {},
): Promise<() => Promise<void>> {
  const waitMs =
    options.waitMs !== undefined &&
    Number.isFinite(options.waitMs) &&
    options.waitMs >= 0
      ? options.waitMs
      : 30_000;
  const pollMs =
    options.pollMs !== undefined &&
    Number.isFinite(options.pollMs) &&
    options.pollMs > 0
      ? options.pollMs
      : 25;
  const ownerPid = options.pid ?? process.pid;
  const getNowMs = options.nowMs ?? (() => Date.now());
  const getMonotonicNowMs =
    options.monotonicNowMs ?? (() => performance.now());
  const checkAlive = options.isProcessAlive ?? isProcessAlive;
  const makeNonce = options.nonceFactory ?? (() => randomUUID());

  const deadline = getMonotonicNowMs() + waitMs;
  while (true) {
    const nonce = makeNonce();
    const meta: LockMetadata = {
      pid: ownerPid,
      nonce,
      created_at_ms: getNowMs(),
    };
    if (publishAtomicLockFile(lockPath, meta)) {
      let released = false;
      return async () => {
        if (released) return;
        released = true;
        releaseLockByNonce(lockPath, ownerPid, nonce);
      };
    }

    const inspected = readLockMetadata(lockPath);
    if (inspected.status === "missing") {
      if (getMonotonicNowMs() < deadline) {
        continue;
      }
    } else if (
      inspected.status === "valid" &&
      !checkAlive(inspected.meta.pid)
    ) {
      const reclaimed = tryReclaimDeadLock(lockPath, inspected.meta, {
        ownerPid,
        getNowMs,
        checkAlive,
        makeNonce,
      });
      if (reclaimed && getMonotonicNowMs() < deadline) {
        continue;
      }
    }
    // Empty, unreadable, unparseable, live-PID, or EPERM/EACCES lockfiles are
    // NEVER reclaimed; fail closed and wait until timeout.

    const remaining = deadline - getMonotonicNowMs();
    if (remaining <= 0) {
      throw new Error(`openrouter-state: lock wait exceeded ${waitMs}ms`);
    }
    await new Promise((r) =>
      setTimeout(r, Math.min(pollMs, Math.max(1, Math.ceil(remaining)))),
    );
  }
}

export type Ledger = {
  committedSpendUsd: number;
  reservedSpendUsd: number;
  pendingReservations: PendingReservationMap;
};

export function newLedger(): Ledger {
  return {
    committedSpendUsd: 0,
    reservedSpendUsd: 0,
    pendingReservations: {},
  };
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    return false;
  }
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

const FORBIDDEN_MAP_KEYS = new Set(["__proto__", "constructor", "prototype"]);

export type PendingReservationsValidationResult =
  | { ok: true; reservations: PendingReservationMap }
  | { ok: false; reason: string };

/** Strictly validate a persisted `pending_reservations` map loaded from the
 * shared state file. Fails closed on missing/non-plain-object maps or ANY
 * malformed entry — NEVER silently discards entries or defaults to `{}`. */
export function validatePendingReservations(
  raw: unknown,
): PendingReservationsValidationResult {
  if (!isPlainObject(raw)) {
    return {
      ok: false,
      reason:
        "Persisted state pending_reservations must be a plain JSON object.",
    };
  }

  const validated: PendingReservationMap = {};
  for (const [key, value] of Object.entries(raw)) {
    if (
      typeof key !== "string" ||
      key.trim().length === 0 ||
      key !== key.trim() ||
      FORBIDDEN_MAP_KEYS.has(key)
    ) {
      return {
        ok: false,
        reason: "Invalid reservation key in pending_reservations.",
      };
    }
    if (!isPlainObject(value)) {
      return {
        ok: false,
        reason: `Reservation entry '${key}' must be a plain JSON object.`,
      };
    }
    const { id, amount_usd, pid, created_at_ms, expires_at_ms } = value;
    if (typeof id !== "string" || id.length === 0 || id !== key) {
      return {
        ok: false,
        reason: `Reservation entry '${key}' has missing or mismatched id.`,
      };
    }
    if (
      typeof amount_usd !== "number" ||
      !Number.isFinite(amount_usd) ||
      amount_usd <= 0
    ) {
      return {
        ok: false,
        reason: `Reservation entry '${key}' has invalid amount_usd.`,
      };
    }
    if (typeof pid !== "number" || !Number.isSafeInteger(pid) || pid <= 0) {
      return {
        ok: false,
        reason: `Reservation entry '${key}' has invalid pid.`,
      };
    }
    if (
      typeof created_at_ms !== "number" ||
      !Number.isFinite(created_at_ms) ||
      created_at_ms <= 0
    ) {
      return {
        ok: false,
        reason: `Reservation entry '${key}' has invalid created_at_ms.`,
      };
    }
    const hasExpiresAt = Object.prototype.hasOwnProperty.call(
      value,
      "expires_at_ms",
    );
    if (hasExpiresAt) {
      if (
        typeof expires_at_ms !== "number" ||
        !Number.isFinite(expires_at_ms) ||
        expires_at_ms <= 0
      ) {
        return {
          ok: false,
          reason: `Reservation entry '${key}' has invalid expires_at_ms.`,
        };
      }
    }

    const cleanEntry: PendingReservation = {
      id,
      amount_usd,
      pid,
      created_at_ms,
    };
    if (hasExpiresAt && typeof expires_at_ms === "number") {
      cleanEntry.expires_at_ms = expires_at_ms;
    }
    validated[key] = cleanEntry;
  }

  return { ok: true, reservations: validated };
}

/** Strictly parse and validate an existing persisted state JSON string.
 * Throws `StateCorruptPendingReservationsError` (fail closed) on invalid JSON,
 * non-object root, unsupported `state_schema_version`, invalid
 * `cumulativeSpendUsd`, or missing/non-object/malformed `pending_reservations`. */
export function parsePersistedState(rawText: string): ParsedPersistedState {
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawText);
  } catch {
    throw new StateCorruptPendingReservationsError(
      "Persisted state file is not valid JSON; failing closed without overwriting damaged state.",
    );
  }
  if (!isPlainObject(parsed)) {
    throw new StateCorruptPendingReservationsError(
      "Persisted state root must be a plain JSON object; failing closed without overwriting damaged state.",
    );
  }

  if (Object.prototype.hasOwnProperty.call(parsed, "state_schema_version")) {
    if (parsed.state_schema_version !== STATE_SCHEMA_VERSION) {
      throw new StateCorruptPendingReservationsError(
        `Unsupported state_schema_version (expected ${STATE_SCHEMA_VERSION}); failing closed without overwriting damaged state.`,
      );
    }
  }

  if (
    typeof parsed.cumulativeSpendUsd !== "number" ||
    !Number.isFinite(parsed.cumulativeSpendUsd) ||
    parsed.cumulativeSpendUsd < 0
  ) {
    throw new StateCorruptPendingReservationsError(
      "Persisted state cumulativeSpendUsd is missing or invalid; failing closed without overwriting damaged state.",
    );
  }

  if (!Object.prototype.hasOwnProperty.call(parsed, "pending_reservations")) {
    throw new StateCorruptPendingReservationsError(
      "Persisted state is missing required pending_reservations map; failing closed without overwriting damaged state.",
    );
  }

  const validatedReservations = validatePendingReservations(
    parsed.pending_reservations,
  );
  if (!validatedReservations.ok) {
    throw new StateCorruptPendingReservationsError(
      `${validatedReservations.reason} Failing closed without overwriting damaged state.`,
    );
  }

  const out: ParsedPersistedState = {
    state_schema_version: STATE_SCHEMA_VERSION,
    cumulativeSpendUsd: parsed.cumulativeSpendUsd,
    pending_reservations: validatedReservations.reservations,
  };

  if (
    typeof parsed.tokenBucket === "number" &&
    Number.isFinite(parsed.tokenBucket) &&
    parsed.tokenBucket >= 0
  ) {
    out.tokenBucket = parsed.tokenBucket;
  }
  if (
    typeof parsed.lastRefill === "number" &&
    Number.isFinite(parsed.lastRefill) &&
    parsed.lastRefill > 0
  ) {
    out.lastRefill = parsed.lastRefill;
  }

  return out;
}

/** Sum active pending reservations in USD, optionally excluding one ID. */
export function sumPendingReservations(
  pending: PendingReservationMap | undefined,
  excludeId?: string,
): number {
  if (!pending) return 0;
  let total = 0;
  for (const [id, entry] of Object.entries(pending)) {
    if (excludeId !== undefined && id === excludeId) continue;
    if (
      entry &&
      typeof entry.amount_usd === "number" &&
      Number.isFinite(entry.amount_usd) &&
      entry.amount_usd > 0
    ) {
      total += entry.amount_usd;
    }
  }
  return total;
}

function syncReservedSpendUsd(ledger: Ledger): void {
  if (!ledger.pendingReservations) {
    ledger.pendingReservations = {};
  }
  ledger.reservedSpendUsd = sumPendingReservations(ledger.pendingReservations);
}

/** Strictly validate and replace the ledger's pending_reservations snapshot
 * loaded from the shared locked state file and sync `reservedSpendUsd`.
 * Throws `StateCorruptPendingReservationsError` on any missing/malformed map
 * or entry instead of silently discarding data. */
export function replacePendingReservations(
  ledger: Ledger,
  raw: unknown,
): void {
  const res = validatePendingReservations(raw);
  if (!res.ok) {
    throw new StateCorruptPendingReservationsError(res.reason);
  }
  ledger.pendingReservations = res.reservations;
  syncReservedSpendUsd(ledger);
}

/** Prune ONLY verifiably dead-PID (`isAlive(pid) === false`, i.e.,
 * `process.kill(pid, 0)` definitively threw `ESRCH`) reservations from
 * `ledger.pendingReservations`, returning pruned reservation IDs.
 *
 * NEVER prunes an active reservation on wall-clock TTL expiry while its owner
 * process is alive (or returns `EPERM`/`EACCES`), and NEVER silently discards
 * malformed entries (throws `StateCorruptPendingReservationsError`). */
export function prunePendingReservations(
  ledger: Ledger,
  _nowMs: number = Date.now(),
  isAlive: ProcessAliveCheck = isProcessAlive,
): string[] {
  const res = validatePendingReservations(ledger.pendingReservations);
  if (!res.ok) {
    throw new StateCorruptPendingReservationsError(res.reason);
  }
  ledger.pendingReservations = res.reservations;

  const pruned: string[] = [];
  for (const [id, entry] of Object.entries(ledger.pendingReservations)) {
    if (!isAlive(entry.pid)) {
      delete ledger.pendingReservations[id];
      pruned.push(id);
    }
  }
  syncReservedSpendUsd(ledger);
  return pruned;
}

/** Total spend visible to the ceiling: committed plus active reservations. */
export function totalExposureUsd(ledger: Ledger): number {
  const reserved = ledger.pendingReservations
    ? sumPendingReservations(ledger.pendingReservations)
    : ledger.reservedSpendUsd;
  return ledger.committedSpendUsd + reserved;
}

/** Merge a freshly-loaded persisted committed value into the in-memory ledger
 * monotonically: never decrease committedSpendUsd. */
export function mergeCommittedMonotonic(
  ledger: Ledger,
  persistedCommitted: number,
): void {
  if (
    Number.isFinite(persistedCommitted) &&
    persistedCommitted > ledger.committedSpendUsd
  ) {
    ledger.committedSpendUsd = persistedCommitted;
  }
}

export type AdmitOptions = {
  reservationId?: string;
  pid?: number;
  nowMs?: number;
  ttlMs?: number;
  isProcessAlive?: ProcessAliveCheck;
};

export type AdmitResult =
  | { ok: true; reservationId: string }
  | { ok: false; kind: "spend" };

/** Attempt to admit a call against a mandatory finite positive spend ceiling
 * and, on success, record a persisted reservation entry in the same step.
 * Prunes expired and verifiably dead-PID reservations before checking budget.
 * MUST be called inside the state lock.
 *
 * Non-finite or non-positive ceilings ALWAYS fail closed (no unbounded spend). */
export function admitAndReserve(
  ledger: Ledger,
  spendCeiling: number,
  estimate: number,
  options: AdmitOptions = {},
): AdmitResult {
  const nowMs = options.nowMs ?? Date.now();
  const isAlive = options.isProcessAlive ?? isProcessAlive;
  prunePendingReservations(ledger, nowMs, isAlive);

  if (
    !Number.isFinite(spendCeiling) ||
    spendCeiling <= 0 ||
    !Number.isFinite(estimate) ||
    estimate <= 0
  ) {
    return { ok: false, kind: "spend" };
  }
  const currentExposure = totalExposureUsd(ledger);
  const projectedExposure = currentExposure + estimate;
  if (
    !Number.isFinite(projectedExposure) ||
    currentExposure >= spendCeiling ||
    projectedExposure > spendCeiling
  ) {
    return { ok: false, kind: "spend" };
  }
  const pid = options.pid ?? process.pid;
  const ttlMs =
    options.ttlMs !== undefined &&
    Number.isFinite(options.ttlMs) &&
    options.ttlMs > 0
      ? options.ttlMs
      : DEFAULT_RESERVATION_TTL_MS;
  const reservationId =
    options.reservationId ?? `${pid}-${nowMs}-${randomUUID()}`;
  ledger.pendingReservations[reservationId] = {
    id: reservationId,
    amount_usd: estimate,
    pid,
    created_at_ms: nowMs,
    expires_at_ms: nowMs + ttlMs,
  };
  syncReservedSpendUsd(ledger);
  return { ok: true, reservationId };
}

/** Release a previously-held reservation (by exact reservationId when given)
 * and debit the actual cost. MUST be called inside the state lock, with the
 * SAME estimate passed to admitAndReserve. `actualCost === undefined` means
 * OpenRouter omitted the cost: debit the (conservative) estimate instead of zero. */
export function reconcile(
  ledger: Ledger,
  estimate: number,
  actualCost: number | undefined,
  ceilingEnabled = true,
  reservationId?: string,
): void {
  if (ceilingEnabled) {
    if (!ledger.pendingReservations) {
      ledger.pendingReservations = {};
    }
    if (reservationId !== undefined) {
      delete ledger.pendingReservations[reservationId];
    } else {
      const keys = Object.keys(ledger.pendingReservations);
      const matchKey =
        keys.find((k) => ledger.pendingReservations[k]?.amount_usd === estimate) ??
        keys[0];
      if (matchKey !== undefined) {
        delete ledger.pendingReservations[matchKey];
      }
    }
    syncReservedSpendUsd(ledger);
  }
  const debit =
    typeof actualCost === "number" &&
    Number.isFinite(actualCost) &&
    actualCost >= 0
      ? actualCost
      : estimate;
  ledger.committedSpendUsd += debit;
}

// ---------------------------------------------------------------------------
// Guarded OpenRouter review dispatch (testable without real network I/O)
// ---------------------------------------------------------------------------

export type ToolResponse = {
  content: Array<{ type: "text"; text: string }>;
  isError?: boolean;
};

export type StateLockMode = "default" | "reconcile";

export type ExecuteOpenRouterReviewParams = {
  env?: NodeJS.ProcessEnv;
  getEnv?: () => NodeJS.ProcessEnv;
  config: DispatchConfig;
  input: DispatchInput;
  ledger: Ledger;
  spendCeiling?: number;
  ceilingEnabled?: boolean;
  rateLimit: number;
  withStateLock: <T>(
    fn: () => Promise<T> | T,
    options?: { mode?: StateLockMode },
  ) => Promise<T>;
  tryAcquireRateToken: () => boolean;
  fetchImpl?: typeof fetch;
  nowMs?: () => number;
  pid?: number;
  isProcessAlive?: ProcessAliveCheck;
};

function stateCorruptErrorResponse(
  err: StateCorruptPendingReservationsError,
): ToolResponse {
  return {
    content: [
      {
        type: "text" as const,
        text: JSON.stringify({
          error: err.error,
          message: err.message,
        }),
      },
    ],
    isError: true,
  };
}

function authErrorResponse(auth: {
  error: PaidDispatchErrorKind;
  code: PaidDispatchRejectionCode;
  reason: string;
}): ToolResponse {
  return {
    content: [
      {
        type: "text" as const,
        text: JSON.stringify({
          error: auth.error,
          code: auth.code,
          message: auth.reason,
        }),
      },
    ],
    isError: true,
  };
}

/** Execute a single review_with_model dispatch with fail-closed Hard Invariant #1
 * authorization:
 *  - Pre-lock check (0 lock touches, 0 fetch calls, 0 spend on rejection)
 *  - Live re-validation AFTER lock acquisition via `getEnv` / `env`
 *  - Live preflight re-validation immediately before `fetchImpl`
 *  - Secret redaction on all upstream HTTP errors and thrown request errors */
export async function executeOpenRouterReview(
  params: ExecuteOpenRouterReviewParams,
): Promise<ToolResponse> {
  const {
    env,
    getEnv,
    config,
    input,
    ledger,
    spendCeiling,
    ceilingEnabled,
    rateLimit,
    withStateLock,
    tryAcquireRateToken,
    fetchImpl = fetch,
    nowMs,
    pid,
    isProcessAlive: isAliveCheck,
  } = params;

  const readLiveEnv = (): NodeJS.ProcessEnv =>
    getEnv ? getEnv() : (env ?? process.env);
  const getNowMs = nowMs ?? (() => Date.now());
  const ownerPid = pid ?? process.pid;
  const checkAlive = isAliveCheck ?? isProcessAlive;
  const ttlMs = config.reservationTtlMs ?? DEFAULT_RESERVATION_TTL_MS;

  // 1. Pre-lock fail-closed check (zero lock/state touches, zero HTTP calls).
  const initialAuth = resolvePaidDispatchAuth(readLiveEnv());
  if (!initialAuth.ok) {
    return authErrorResponse(initialAuth);
  }
  if (
    ceilingEnabled === false ||
    (spendCeiling !== undefined &&
      (!Number.isFinite(spendCeiling) || spendCeiling <= 0))
  ) {
    return authErrorResponse({
      error: "unauthorized_invalid_spend_ceiling",
      code: "invalid_spend_ceiling",
      reason:
        "OPENROUTER_SPEND_CEILING_USD must be explicitly set to a finite positive number (> 0).",
    });
  }

  const { model_id, prompt, system_prompt, max_tokens } = input;

  // 2. Admission, live env re-validation, dead-PID reservation pruning, rate
  // token, AND persisted cross-process cost reservation all happen inside ONE
  // state lock. Re-validating live env after lock acquisition ensures
  // revocation during lock wait fails closed with 0 fetch calls and 0 spend.
  // Any corrupt/missing pending_reservations fails closed with 0 fetch calls
  // without overwriting the damaged state file.
  const estimate = config.estimatedCallCostUsd;
  let acquired:
    | { ok: false; kind: "auth"; auth: Extract<PaidDispatchAuthResult, { ok: false }> }
    | {
        ok: false;
        kind: "spend";
        effectiveCeiling: number;
        committed: number;
        reserved: number;
        projected: number;
      }
    | { ok: false; kind: "rate" }
    | { ok: true; effectiveCeiling: number; reservationId: string };
  try {
    acquired = await withStateLock(() => {
      const lockAuth = resolvePaidDispatchAuth(readLiveEnv());
      if (!lockAuth.ok) {
        return { ok: false as const, kind: "auth" as const, auth: lockAuth };
      }
      const effectiveCeiling =
        spendCeiling !== undefined
          ? Math.min(lockAuth.spendCeilingUsd, spendCeiling)
          : lockAuth.spendCeilingUsd;
      const admit = admitAndReserve(ledger, effectiveCeiling, estimate, {
        pid: ownerPid,
        nowMs: getNowMs(),
        ttlMs,
        isProcessAlive: checkAlive,
      });
      if (!admit.ok) {
        return {
          ok: false as const,
          kind: "spend" as const,
          effectiveCeiling,
          committed: ledger.committedSpendUsd,
          reserved: ledger.reservedSpendUsd,
          projected: totalExposureUsd(ledger) + estimate,
        };
      }
      if (!tryAcquireRateToken()) {
        reconcile(ledger, estimate, 0, true, admit.reservationId);
        return { ok: false as const, kind: "rate" as const };
      }
      return {
        ok: true as const,
        effectiveCeiling,
        reservationId: admit.reservationId,
      };
    });
  } catch (err: unknown) {
    if (err instanceof StateCorruptPendingReservationsError) {
      return stateCorruptErrorResponse(err);
    }
    throw err;
  }

  if (!acquired.ok && acquired.kind === "auth") {
    return authErrorResponse(acquired.auth);
  }

  if (!acquired.ok && acquired.kind === "rate") {
    return {
      content: [
        {
          type: "text" as const,
          text: JSON.stringify({
            error: "rate_limited",
            message: `Rate limit exceeded (${rateLimit}/min). Try again shortly.`,
          }),
        },
      ],
      isError: true,
    };
  }

  if (!acquired.ok && acquired.kind === "spend") {
    return {
      content: [
        {
          type: "text" as const,
          text: JSON.stringify({
            error: "spend_ceiling_exceeded",
            message: `Projected spend $${acquired.projected.toFixed(4)} (committed $${acquired.committed.toFixed(4)}, reserved $${acquired.reserved.toFixed(4)}, estimate $${estimate.toFixed(4)}) exceeds ceiling $${acquired.effectiveCeiling}`,
          }),
        },
      ],
      isError: true,
    };
  }

  // From here the persisted reservation is held; it MUST be removed and
  // reconciled atomically under withStateLock on every exit path below so no
  // leaked reservation survives normal exit, abort, or preflight rejection.
  const reservationId = acquired.reservationId;
  let reservationReconciled = false;
  let actualCost: number | undefined = 0;
  let activeApiKey: string | undefined;
  try {
    // 3. Final live re-validation under the shared state lock immediately
    // before outbound HTTP dispatch: prunes expired/dead reservations, re-checks
    // credentials and live effective ceiling against
    // (committedSpend + sum(otherActiveReservations) + thisReservation), and
    // atomically removes this reservation on any rejection.
    const preflight = await withStateLock(() => {
      prunePendingReservations(ledger, getNowMs(), checkAlive);
      const preflightAuth = resolvePaidDispatchAuth(readLiveEnv());
      if (!preflightAuth.ok) {
        reconcile(ledger, estimate, 0, true, reservationId);
        reservationReconciled = true;
        return {
          ok: false as const,
          kind: "auth" as const,
          auth: preflightAuth,
        };
      }
      const preflightEffectiveCeiling =
        spendCeiling !== undefined
          ? Math.min(preflightAuth.spendCeilingUsd, spendCeiling)
          : preflightAuth.spendCeilingUsd;
      const ownReservation = ledger.pendingReservations[reservationId];
      const otherReservedUsd = sumPendingReservations(
        ledger.pendingReservations,
        reservationId,
      );
      const thisReservationUsd = ownReservation
        ? ownReservation.amount_usd
        : estimate;
      const preflightExposure =
        ledger.committedSpendUsd + otherReservedUsd + thisReservationUsd;
      if (
        !ownReservation ||
        !Number.isFinite(preflightEffectiveCeiling) ||
        preflightEffectiveCeiling <= 0 ||
        !Number.isFinite(preflightExposure) ||
        preflightExposure > preflightEffectiveCeiling ||
        ledger.committedSpendUsd + estimate > preflightEffectiveCeiling
      ) {
        reconcile(ledger, estimate, 0, true, reservationId);
        reservationReconciled = true;
        return {
          ok: false as const,
          kind: "spend" as const,
          preflightExposure,
          preflightEffectiveCeiling,
        };
      }
      return { ok: true as const, apiKey: preflightAuth.apiKey };
    });

    if (!preflight.ok && preflight.kind === "auth") {
      actualCost = 0;
      return authErrorResponse(preflight.auth);
    }

    if (!preflight.ok && preflight.kind === "spend") {
      actualCost = 0;
      return {
        content: [
          {
            type: "text" as const,
            text: JSON.stringify({
              error: "spend_ceiling_exceeded",
              message: `Projected spend $${preflight.preflightExposure.toFixed(4)} exceeds live ceiling $${preflight.preflightEffectiveCeiling}`,
            }),
          },
        ],
        isError: true,
      };
    }

    activeApiKey = preflight.apiKey;
    // Once outbound HTTP dispatch begins, an unknown outcome (non-2xx, missing
    // total_cost, or thrown network error) debits the conservative estimate.
    actualCost = undefined;

    const startMs = Date.now();
    const messages: Array<{ role: string; content: string }> = [];
    if (system_prompt)
      messages.push({ role: "system", content: system_prompt });
    messages.push({ role: "user", content: prompt });

    const resp = await fetchImpl(OPENROUTER_CHAT_COMPLETIONS_URL, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${activeApiKey}`,
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/sylveste-ai/sylveste",
        "X-Title": "FluxBench Qualification",
      },
      body: JSON.stringify({ model: model_id, messages, max_tokens }),
    });

    const latencyMs = Date.now() - startMs;

    if (!resp.ok) {
      // The request reached OpenRouter and may have been (partially) billed;
      // leave actualCost undefined so reconcile debits the conservative
      // estimate rather than zero. Redact active API key and auth tokens
      // BEFORE truncating so no secret prefix can leak at the slice boundary.
      const body = await resp.text();
      const safeMessage = redactSecrets(body, activeApiKey).slice(0, 500);
      return {
        content: [
          {
            type: "text" as const,
            text: JSON.stringify({
              error: `openrouter_${resp.status}`,
              message: safeMessage,
              latency_ms: latencyMs,
            }),
          },
        ],
        isError: true,
      };
    }

    const data = (await resp.json()) as {
      choices: Array<{ message: { content: string } }>;
      usage?: {
        prompt_tokens: number;
        completion_tokens: number;
        total_cost?: number;
      };
      model: string;
    };

    const tokensUsed =
      (data.usage?.prompt_tokens ?? 0) + (data.usage?.completion_tokens ?? 0);
    const rawCost = data.usage?.total_cost;
    if (
      typeof rawCost === "number" &&
      Number.isFinite(rawCost) &&
      rawCost >= 0
    ) {
      actualCost = rawCost;
    }

    return {
      content: [
        {
          type: "text" as const,
          text: JSON.stringify({
            content: data.choices[0]?.message?.content ?? "",
            model: data.model,
            tokens_used: tokensUsed,
            latency_ms: latencyMs,
          }),
        },
      ],
    };
  } catch (err: unknown) {
    if (err instanceof StateCorruptPendingReservationsError) {
      return stateCorruptErrorResponse(err);
    }
    const rawMsg = err instanceof Error ? err.message : String(err);
    const safeMsg = redactSecrets(rawMsg, activeApiKey).slice(0, 500);
    return {
      content: [
        {
          type: "text" as const,
          text: JSON.stringify({
            error: "openrouter_request_failed",
            message: safeMsg,
          }),
        },
      ],
      isError: true,
    };
  } finally {
    // Always remove this exact reservation ID and debit the actual (or
    // conservative) cost inside the shared state lock, regardless of how the
    // call exited, unless preflight already released it atomically.
    if (!reservationReconciled) {
      await withStateLock(
        () => {
          reconcile(ledger, estimate, actualCost, true, reservationId);
          reservationReconciled = true;
        },
        { mode: "reconcile" },
      );
    }
  }
}
