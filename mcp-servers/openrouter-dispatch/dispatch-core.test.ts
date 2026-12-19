import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import * as fs from "node:fs";
import * as http from "node:http";
import * as os from "node:os";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import {
  DEFAULT_ESTIMATED_CALL_COST_USD,
  DEFAULT_MAX_TOKENS_CEILING,
  DEFAULT_MODEL_ALLOWLIST,
  DEFAULT_PROMPT_MAX_CHARS,
  DEFAULT_RESERVATION_TTL_MS,
  DEFAULT_SYSTEM_PROMPT_MAX_CHARS,
  STATE_SCHEMA_VERSION,
  StateCorruptPendingReservationsError,
  acquireFileLock,
  admitAndReserve,
  buildInputSchema,
  executeOpenRouterReview,
  isProcessAlive,
  loadDispatchConfig,
  mergeCommittedMonotonic,
  newLedger,
  parseLockMetadata,
  parsePersistedState,
  prunePendingReservations,
  readLockMetadata,
  reconcile,
  redactSecrets,
  releaseLockByNonce,
  replacePendingReservations,
  resolveAuthorizedApiKey,
  resolvePaidDispatchAuth,
  sumPendingReservations,
  totalExposureUsd,
  validateApiKey,
  validatePaidDispatchOptIn,
  validatePendingReservations,
  validateSpendCeiling,
} from "./dispatch-core.js";
import { z } from "zod";

const SYNTHETIC_VALID_KEY = ["explicit", "openrouter", "key", "9182736455"].join("-");
const SYNTHETIC_SK_KEY = ["sk", "or", "v1", "9a8b7c6d5e4f3a2b1c0d9e8f"].join("-");

function authorizedEnv(
  overrides: Partial<NodeJS.ProcessEnv> = {},
): NodeJS.ProcessEnv {
  return {
    OPENROUTER_ALLOW_PAID_DISPATCH: "1",
    OPENROUTER_SPEND_CEILING_USD: "1",
    OPENROUTER_API_KEY: SYNTHETIC_VALID_KEY,
    ...overrides,
  };
}

// ---------------------------------------------------------------------------
// Config parsing
// ---------------------------------------------------------------------------

test("loadDispatchConfig: defaults when env empty", () => {
  const c = loadDispatchConfig({});
  assert.deepEqual([...c.modelAllowlist], [...DEFAULT_MODEL_ALLOWLIST]);
  assert.equal(c.promptMaxChars, DEFAULT_PROMPT_MAX_CHARS);
  assert.equal(c.systemPromptMaxChars, DEFAULT_SYSTEM_PROMPT_MAX_CHARS);
  assert.equal(c.maxTokensCeiling, DEFAULT_MAX_TOKENS_CEILING);
  assert.equal(c.estimatedCallCostUsd, DEFAULT_ESTIMATED_CALL_COST_USD);
});

test("loadDispatchConfig: allowlist override via env", () => {
  const c = loadDispatchConfig({
    OPENROUTER_MODEL_ALLOWLIST: " foo/bar , baz/qux ",
  });
  assert.deepEqual([...c.modelAllowlist], ["foo/bar", "baz/qux"]);
});

test("loadDispatchConfig: empty allowlist env falls back to defaults", () => {
  const c = loadDispatchConfig({ OPENROUTER_MODEL_ALLOWLIST: "  ,  " });
  assert.deepEqual([...c.modelAllowlist], [...DEFAULT_MODEL_ALLOWLIST]);
});

test("loadDispatchConfig: numeric overrides + bad values fall back", () => {
  const c = loadDispatchConfig({
    OPENROUTER_PROMPT_MAX_CHARS: "1000",
    OPENROUTER_SYSTEM_PROMPT_MAX_CHARS: "-5", // invalid -> fallback
    OPENROUTER_MAX_TOKENS_CEILING: "abc", // invalid -> fallback
    OPENROUTER_ESTIMATED_CALL_COST_USD: "0.25",
  });
  assert.equal(c.promptMaxChars, 1000);
  assert.equal(c.systemPromptMaxChars, DEFAULT_SYSTEM_PROMPT_MAX_CHARS);
  assert.equal(c.maxTokensCeiling, DEFAULT_MAX_TOKENS_CEILING);
  assert.equal(c.estimatedCallCostUsd, 0.25);
});

// ---------------------------------------------------------------------------
// Input schema: allowlist + length caps + max_tokens bound
// ---------------------------------------------------------------------------

test("schema: allowlist rejects unknown model_id", () => {
  const c = loadDispatchConfig({});
  const schema = z.object(buildInputSchema(c));
  const ok = schema.safeParse({
    model_id: "deepseek/deepseek-chat",
    prompt: "hi",
  });
  assert.equal(ok.success, true);

  const bad = schema.safeParse({
    model_id: "openai/o1-pro", // expensive, not in allowlist
    prompt: "hi",
  });
  assert.equal(bad.success, false);
});

test("schema: prompt length cap rejects oversized prompt", () => {
  const c = loadDispatchConfig({ OPENROUTER_PROMPT_MAX_CHARS: "10" });
  const schema = z.object(buildInputSchema(c));
  const bad = schema.safeParse({
    model_id: c.modelAllowlist[0],
    prompt: "x".repeat(11),
  });
  assert.equal(bad.success, false);

  const ok = schema.safeParse({
    model_id: c.modelAllowlist[0],
    prompt: "x".repeat(10),
  });
  assert.equal(ok.success, true);
});

test("schema: empty prompt rejected", () => {
  const c = loadDispatchConfig({});
  const schema = z.object(buildInputSchema(c));
  const bad = schema.safeParse({ model_id: c.modelAllowlist[0], prompt: "" });
  assert.equal(bad.success, false);
});

test("schema: system_prompt length cap rejects oversized", () => {
  const c = loadDispatchConfig({ OPENROUTER_SYSTEM_PROMPT_MAX_CHARS: "5" });
  const schema = z.object(buildInputSchema(c));
  const bad = schema.safeParse({
    model_id: c.modelAllowlist[0],
    prompt: "hi",
    system_prompt: "x".repeat(6),
  });
  assert.equal(bad.success, false);
});

test("schema: max_tokens bounded by ceiling", () => {
  const c = loadDispatchConfig({ OPENROUTER_MAX_TOKENS_CEILING: "5000" });
  const schema = z.object(buildInputSchema(c));

  const tooBig = schema.safeParse({
    model_id: c.modelAllowlist[0],
    prompt: "hi",
    max_tokens: 5001,
  });
  assert.equal(tooBig.success, false);

  const nonInt = schema.safeParse({
    model_id: c.modelAllowlist[0],
    prompt: "hi",
    max_tokens: 1.5,
  });
  assert.equal(nonInt.success, false);

  const negative = schema.safeParse({
    model_id: c.modelAllowlist[0],
    prompt: "hi",
    max_tokens: -1,
  });
  assert.equal(negative.success, false);
});

test("schema: max_tokens default applied when omitted", () => {
  const c = loadDispatchConfig({});
  const schema = z.object(buildInputSchema(c));
  const defaulted = schema.parse({ model_id: c.modelAllowlist[0], prompt: "hi" });
  assert.equal(defaulted.max_tokens, 4096);
  assert.ok(4096 <= c.maxTokensCeiling);
});

// ---------------------------------------------------------------------------
// Ledger: reservation prevents concurrent overshoot + fail-closed ceiling
// ---------------------------------------------------------------------------

test("reservation prevents concurrent overshoot of the ceiling", () => {
  const ledger = newLedger();
  const ceiling = 1.0;
  const estimate = 0.5;

  const admissions: boolean[] = [];
  for (let i = 0; i < 10; i++) {
    const r = admitAndReserve(ledger, ceiling, estimate);
    admissions.push(r.ok);
  }

  const admitted = admissions.filter(Boolean).length;
  assert.equal(admitted, 2, "only 2 concurrent calls admitted");
  assert.ok(totalExposureUsd(ledger) <= ceiling, "total exposure must never exceed ceiling");
  assert.deepEqual(admissions, [
    true,
    true,
    false,
    false,
    false,
    false,
    false,
    false,
    false,
    false,
  ]);
});

test("reservation released and actual debited on reconcile", () => {
  const ledger = newLedger();
  const ceiling = 1.0;
  const estimate = 0.5;

  const r = admitAndReserve(ledger, ceiling, estimate);
  assert.equal(r.ok, true);
  assert.equal(ledger.reservedSpendUsd, 0.5);
  assert.equal(ledger.committedSpendUsd, 0);

  reconcile(ledger, estimate, 0.1, true);
  assert.equal(ledger.reservedSpendUsd, 0);
  assert.equal(ledger.committedSpendUsd, 0.1);

  const r2 = admitAndReserve(ledger, ceiling, estimate);
  assert.equal(r2.ok, true);
  assert.equal(totalExposureUsd(ledger), 0.6);
});

test("non-positive or non-finite ceiling fails closed in admitAndReserve (no unbounded spend)", () => {
  for (const badCeiling of [0, -1, -0.01, Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY]) {
    const ledger = newLedger();
    const r = admitAndReserve(ledger, badCeiling, 0.5);
    assert.equal(r.ok, false, `ceiling ${badCeiling} must fail closed`);
    assert.equal(ledger.reservedSpendUsd, 0);
    assert.equal(ledger.committedSpendUsd, 0);
  }
});

// ---------------------------------------------------------------------------
// Conservative debit on missing total_cost
// ---------------------------------------------------------------------------

test("missing total_cost debits conservatively (estimate), never zero", () => {
  const ledger = newLedger();
  const estimate = 0.5;
  admitAndReserve(ledger, 1.0, estimate);

  reconcile(ledger, estimate, undefined, true);
  assert.equal(ledger.committedSpendUsd, estimate);
  assert.equal(ledger.reservedSpendUsd, 0);
});

test("NaN / negative total_cost treated as missing -> conservative debit", () => {
  const ledger = newLedger();
  const estimate = 0.5;

  admitAndReserve(ledger, 10, estimate);
  reconcile(ledger, estimate, Number.NaN, true);
  assert.equal(ledger.committedSpendUsd, estimate);

  admitAndReserve(ledger, 10, estimate);
  reconcile(ledger, estimate, -3, true);
  assert.equal(ledger.committedSpendUsd, estimate * 2);
});

test("zero actual cost is honored (not coerced to estimate)", () => {
  const ledger = newLedger();
  const estimate = 0.5;
  admitAndReserve(ledger, 1.0, estimate);
  reconcile(ledger, estimate, 0, true);
  assert.equal(ledger.committedSpendUsd, 0);
  assert.equal(ledger.reservedSpendUsd, 0);
});

// ---------------------------------------------------------------------------
// Ledger monotonicity
// ---------------------------------------------------------------------------

test("mergeCommittedMonotonic never decreases committed spend", () => {
  const ledger = newLedger();
  ledger.committedSpendUsd = 5;

  mergeCommittedMonotonic(ledger, 2);
  assert.equal(ledger.committedSpendUsd, 5);

  mergeCommittedMonotonic(ledger, 9);
  assert.equal(ledger.committedSpendUsd, 9);

  mergeCommittedMonotonic(ledger, Number.NaN);
  assert.equal(ledger.committedSpendUsd, 9);
});

test("monotonicity defends against a same-user reset-to-zero state file", () => {
  const ledger = newLedger();
  ledger.committedSpendUsd = 12.34;
  mergeCommittedMonotonic(ledger, 0);
  assert.equal(ledger.committedSpendUsd, 12.34);
});

// ---------------------------------------------------------------------------
// Hard Invariant #1 (P1-0 + IF-1): Strict opt-in, finite positive ceiling, API key
// ---------------------------------------------------------------------------

const INVALID_OPT_IN_CASES: Array<string | undefined> = [
  undefined,
  "",
  "0",
  "true",
  "yes",
  "on",
  " 1 ",
  "1 ",
  " 1",
  "1\n",
  "01",
  "2",
];

const INVALID_CEILING_CASES: Array<string | undefined> = [
  undefined,
  "",
  "   ",
  "0",
  "0.0",
  "-5",
  "-0.01",
  "+1",
  " 1 ",
  "1 ",
  "NaN",
  "Infinity",
  "-Infinity",
  "1e999",
  "1e309",
  "1e-999",
  "1abc",
  "$1.00",
  "abc",
  "null",
];

const INVALID_KEY_CASES: Array<{ label: string; value: string | undefined; code: string }> = [
  { label: "unset", value: undefined, code: "missing" },
  { label: "empty", value: "", code: "missing" },
  { label: "spaces-only", value: "     ", code: "whitespace" },
  { label: "tabs-newlines-only", value: "\t\r\n", code: "whitespace" },
  { label: "embedded-newline", value: "explicit-auth-token\ninjected", code: "whitespace" },
  { label: "leading-space", value: " explicit-auth-token-9182736455", code: "whitespace" },
  { label: "embedded-nbsp", value: "explicit-openrouter\u00a0key-9182736455", code: "whitespace" },
  { label: "embedded-zwsp", value: "explicit-openrouter\u200bkey-9182736455", code: "whitespace" },
  { label: "non-ascii-letter", value: "explicit-openrouter-k\u00e9y-9182736455", code: "non_ascii" },
  { label: "claude-plugin-braces-template", value: "${OPENROUTER_API_KEY}", code: "unexpanded_template" },
  { label: "dollar-var-template", value: "$OPENROUTER_API_KEY", code: "unexpanded_template" },
  { label: "mustache-template", value: "{{OPENROUTER_API_KEY}}", code: "unexpanded_template" },
  { label: "windows-percent-template", value: "%OPENROUTER_API_KEY%", code: "unexpanded_template" },
  { label: "prefixed-windows-percent-template", value: "sk-or-v1-%OPENROUTER_API_KEY%", code: "unexpanded_template" },
  { label: "angle-bracket-template", value: "<your-openrouter-key>", code: "unexpanded_template" },
  { label: "prefixed-angle-bracket-template", value: "sk-or-v1-<insert-api-key>", code: "unexpanded_template" },
  { label: "changeme", value: "changeme", code: "placeholder" },
  { label: "placeholder-word", value: "placeholder", code: "placeholder" },
  { label: "your-api-key-here", value: "your_openrouter_api_key_here", code: "placeholder" },
  { label: "none-literal", value: "none", code: "placeholder" },
  { label: "null-literal", value: "null", code: "placeholder" },
  { label: "undefined-literal", value: "undefined", code: "placeholder" },
  { label: "ellipsis-key", value: "sk-or-v1-...", code: "placeholder" },
  { label: "prefixed-placeholder", value: "sk-or-v1-placeholder-value", code: "placeholder" },
  { label: "prefixed-low-entropy", value: "sk-or-v1-" + "0".repeat(24), code: "placeholder" },
  { label: "prefixed-short-body", value: "sk-or-v1-abc123", code: "placeholder" },
  { label: "too-short", value: "abc123def456", code: "too_short" },
  { label: "repeated-char-low-entropy", value: "a".repeat(32), code: "placeholder" },
];

test("validatePaidDispatchOptIn requires strict '1'", () => {
  assert.equal(validatePaidDispatchOptIn("1").ok, true);
  for (const bad of INVALID_OPT_IN_CASES) {
    const res = validatePaidDispatchOptIn(bad);
    assert.equal(res.ok, false, `expected opt-in rejection for ${JSON.stringify(bad)}`);
    if (!res.ok) {
      assert.equal(res.error, "unauthorized_paid_dispatch_disabled");
      assert.equal(res.code, "paid_dispatch_disabled");
    }
  }
});

test("validateSpendCeiling requires explicit finite positive number (> 0)", () => {
  for (const good of ["1", "1.00", "0.5", ".25", "10", "1e-2", "2.5e1"]) {
    const res = validateSpendCeiling(good);
    assert.equal(res.ok, true, `expected valid ceiling for ${good}`);
    if (res.ok) assert.ok(Number.isFinite(res.spendCeilingUsd) && res.spendCeilingUsd > 0);
  }
  for (const bad of INVALID_CEILING_CASES) {
    const res = validateSpendCeiling(bad);
    assert.equal(res.ok, false, `expected ceiling rejection for ${JSON.stringify(bad)}`);
    if (!res.ok) {
      assert.equal(res.error, "unauthorized_invalid_spend_ceiling");
      assert.equal(res.code, "invalid_spend_ceiling");
    }
  }
});

test("validateApiKey rejects every missing, whitespace, non-ASCII, template, short, and placeholder key", () => {
  for (const tc of INVALID_KEY_CASES) {
    const res = validateApiKey(tc.value);
    assert.equal(res.ok, false, `expected rejection for ${tc.label}`);
    if (!res.ok) {
      assert.equal(res.code, tc.code, `wrong rejection code for ${tc.label}`);
      if (tc.value && tc.value.trim().length > 4 && tc.value !== "placeholder") {
        assert.ok(
          !res.reason.includes(tc.value),
          `error reason must not echo raw key for ${tc.label}`,
        );
      }
    }
  }
});

test("validateApiKey accepts explicit realistic keys", () => {
  const r1 = validateApiKey(SYNTHETIC_VALID_KEY);
  assert.equal(r1.ok, true);
  if (r1.ok) assert.equal(r1.apiKey, SYNTHETIC_VALID_KEY);

  const r2 = validateApiKey(SYNTHETIC_SK_KEY);
  assert.equal(r2.ok, true);
  if (r2.ok) assert.equal(r2.apiKey, SYNTHETIC_SK_KEY);
});

test("resolveAuthorizedApiKey reads only explicit env.OPENROUTER_API_KEY (no fallback)", () => {
  const res = resolveAuthorizedApiKey({
    OPENAI_API_KEY: ["explicit", "other", "provider", "91827364"].join("-"),
    EXA_API_KEY: ["explicit", "exa", "value", "9182736455"].join("-"),
  });
  assert.equal(res.ok, false);
  if (!res.ok) assert.equal(res.code, "missing");
});

test("P1-0: real-looking key alone WITHOUT OPENROUTER_ALLOW_PAID_DISPATCH=1 or finite positive ceiling is rejected with 0 fetch and 0 lock touches", async () => {
  const config = loadDispatchConfig({});
  let fetchCalls = 0;
  let lockCalls = 0;
  const spyFetch: typeof fetch = async () => {
    fetchCalls += 1;
    throw new Error("outbound fetch must NEVER be called without explicit paid opt-in and ceiling");
  };

  for (const badOptIn of INVALID_OPT_IN_CASES) {
    const ledger = newLedger();
    const env: NodeJS.ProcessEnv = {
      OPENROUTER_API_KEY: SYNTHETIC_SK_KEY,
      OPENROUTER_SPEND_CEILING_USD: "1.00",
    };
    if (badOptIn !== undefined) env.OPENROUTER_ALLOW_PAID_DISPATCH = badOptIn;

    const resp = await executeOpenRouterReview({
      env,
      config,
      input: { model_id: config.modelAllowlist[0], prompt: "Review", max_tokens: 128 },
      ledger,
      rateLimit: 20,
      withStateLock: async (fn) => {
        lockCalls += 1;
        return fn();
      },
      tryAcquireRateToken: () => true,
      fetchImpl: spyFetch,
    });
    assert.equal(resp.isError, true);
    const body = JSON.parse(resp.content[0].text);
    assert.equal(body.error, "unauthorized_paid_dispatch_disabled");
    assert.equal(ledger.committedSpendUsd, 0);
    assert.equal(ledger.reservedSpendUsd, 0);
  }

  for (const badCeiling of INVALID_CEILING_CASES) {
    const ledger = newLedger();
    const env: NodeJS.ProcessEnv = {
      OPENROUTER_ALLOW_PAID_DISPATCH: "1",
      OPENROUTER_API_KEY: SYNTHETIC_SK_KEY,
    };
    if (badCeiling !== undefined) env.OPENROUTER_SPEND_CEILING_USD = badCeiling;

    const resp = await executeOpenRouterReview({
      env,
      config,
      input: { model_id: config.modelAllowlist[0], prompt: "Review", max_tokens: 128 },
      ledger,
      rateLimit: 20,
      withStateLock: async (fn) => {
        lockCalls += 1;
        return fn();
      },
      tryAcquireRateToken: () => true,
      fetchImpl: spyFetch,
    });
    assert.equal(resp.isError, true);
    const body = JSON.parse(resp.content[0].text);
    assert.equal(body.error, "unauthorized_invalid_spend_ceiling");
    assert.equal(ledger.committedSpendUsd, 0);
    assert.equal(ledger.reservedSpendUsd, 0);
  }

  assert.equal(fetchCalls, 0);
  assert.equal(lockCalls, 0);
});

test("executeOpenRouterReview makes ZERO outbound fetch calls and incurs ZERO spend on every invalid key even when opt-in & ceiling are set", async () => {
  const config = loadDispatchConfig({});

  for (const tc of INVALID_KEY_CASES) {
    const ledger = newLedger();
    let fetchCalls = 0;
    let lockCalls = 0;
    const spyFetch: typeof fetch = async () => {
      fetchCalls += 1;
      throw new Error("outbound fetch must NEVER be called without an explicit valid key");
    };

    const env: NodeJS.ProcessEnv = {
      OPENROUTER_ALLOW_PAID_DISPATCH: "1",
      OPENROUTER_SPEND_CEILING_USD: "1",
    };
    if (tc.value !== undefined) env.OPENROUTER_API_KEY = tc.value;

    const resp = await executeOpenRouterReview({
      env,
      config,
      input: {
        model_id: config.modelAllowlist[0],
        prompt: "Review this patch",
        max_tokens: 256,
      },
      ledger,
      rateLimit: 20,
      withStateLock: async (fn) => {
        lockCalls += 1;
        return fn();
      },
      tryAcquireRateToken: () => true,
      fetchImpl: spyFetch,
    });

    assert.equal(fetchCalls, 0, `zero fetch calls required for ${tc.label}`);
    assert.equal(lockCalls, 0, `zero state-lock touches required for ${tc.label}`);
    assert.equal(ledger.committedSpendUsd, 0, `zero committed spend for ${tc.label}`);
    assert.equal(ledger.reservedSpendUsd, 0, `zero reserved spend for ${tc.label}`);
    assert.equal(resp.isError, true, `must return isError:true for ${tc.label}`);
    const body = JSON.parse(resp.content[0].text);
    assert.equal(body.error, "unauthorized_missing_api_key");
    assert.equal(body.code, tc.code);
  }
});

// ---------------------------------------------------------------------------
// IF-2: Live re-validation after lock acquisition and right before fetchImpl
// ---------------------------------------------------------------------------

test("IF-2: revoking key, opt-in, or spend ceiling during lock wait fails closed with 0 fetch calls and 0 spend", async () => {
  const config = loadDispatchConfig({});
  const cases: Array<{
    name: string;
    mutate: (e: NodeJS.ProcessEnv) => void;
    expectedError: string;
  }> = [
    {
      name: "remove-api-key-during-lock",
      mutate: (e) => {
        delete e.OPENROUTER_API_KEY;
      },
      expectedError: "unauthorized_missing_api_key",
    },
    {
      name: "disable-opt-in-during-lock",
      mutate: (e) => {
        e.OPENROUTER_ALLOW_PAID_DISPATCH = "0";
      },
      expectedError: "unauthorized_paid_dispatch_disabled",
    },
    {
      name: "zero-ceiling-during-lock",
      mutate: (e) => {
        e.OPENROUTER_SPEND_CEILING_USD = "0";
      },
      expectedError: "unauthorized_invalid_spend_ceiling",
    },
  ];

  for (const tc of cases) {
    const liveEnv = authorizedEnv();
    const ledger = newLedger();
    let fetchCalls = 0;
    let rateCalls = 0;

    const resp = await executeOpenRouterReview({
      getEnv: () => liveEnv,
      config,
      input: { model_id: config.modelAllowlist[0], prompt: "Review", max_tokens: 128 },
      ledger,
      rateLimit: 20,
      withStateLock: async (fn) => {
        // Simulate env revocation while waiting for the state lock.
        tc.mutate(liveEnv);
        return fn();
      },
      tryAcquireRateToken: () => {
        rateCalls += 1;
        return true;
      },
      fetchImpl: async () => {
        fetchCalls += 1;
        throw new Error("fetchImpl must not execute after live revocation");
      },
    });

    assert.equal(fetchCalls, 0, `${tc.name}: must make 0 fetch calls`);
    assert.equal(rateCalls, 0, `${tc.name}: must not consume rate token`);
    assert.equal(ledger.committedSpendUsd, 0, `${tc.name}: committed spend must remain 0`);
    assert.equal(ledger.reservedSpendUsd, 0, `${tc.name}: reserved spend must remain 0`);
    assert.equal(resp.isError, true);
    const body = JSON.parse(resp.content[0].text);
    assert.equal(body.error, tc.expectedError);
  }
});

test("IF-2: revoking auth after lock release right before fetchImpl reconciles reservation to $0 with 0 fetch calls", async () => {
  const config = loadDispatchConfig({});
  const liveEnv = authorizedEnv();
  const ledger = newLedger();
  let fetchCalls = 0;

  const resp = await executeOpenRouterReview({
    getEnv: () => liveEnv,
    config,
    input: { model_id: config.modelAllowlist[0], prompt: "Review", max_tokens: 128 },
    ledger,
    rateLimit: 20,
    withStateLock: async (fn) => fn(),
    tryAcquireRateToken: () => {
      // Revoke opt-in after lock admission succeeds, right before fetchImpl.
      delete liveEnv.OPENROUTER_ALLOW_PAID_DISPATCH;
      return true;
    },
    fetchImpl: async () => {
      fetchCalls += 1;
      throw new Error("fetchImpl must not execute after preflight revocation");
    },
  });

  assert.equal(fetchCalls, 0);
  assert.equal(resp.isError, true);
  const body = JSON.parse(resp.content[0].text);
  assert.equal(body.error, "unauthorized_paid_dispatch_disabled");
  assert.equal(ledger.reservedSpendUsd, 0, "reservation must be cleanly released");
  assert.equal(ledger.committedSpendUsd, 0, "no spend debited when fetch never ran");
});

// ---------------------------------------------------------------------------
// IF-3: Redact active apiKey, Bearer tokens, and sk-or-* in HTTP & request errors
// ---------------------------------------------------------------------------

test("IF-3: upstream HTTP error body reflecting apiKey / Bearer / sk-or-* is fully redacted before MCP output", async () => {
  const config = loadDispatchConfig({});
  const ledger = newLedger();
  const activeKey = SYNTHETIC_SK_KEY;
  const extraBearer = "tok-secret-bearer-99887766";
  const extraSk = ["sk", "or", "v1", "fedcba9876543210abcdef12"].join("-");

  const mockFetch: typeof fetch = async () =>
    new Response(
      JSON.stringify({
        error: `Rejected Authorization: Bearer ${activeKey}; alt Bearer ${extraBearer}; echoed key=${activeKey} and ${extraSk}`,
      }),
      { status: 401, headers: { "Content-Type": "application/json" } },
    );

  const resp = await executeOpenRouterReview({
    env: authorizedEnv({ OPENROUTER_API_KEY: activeKey }),
    config,
    input: { model_id: config.modelAllowlist[0], prompt: "Review", max_tokens: 128 },
    ledger,
    rateLimit: 20,
    withStateLock: async (fn) => fn(),
    tryAcquireRateToken: () => true,
    fetchImpl: mockFetch,
  });

  assert.equal(resp.isError, true);
  const text = resp.content[0].text;
  assert.ok(!text.includes(activeKey), "must not leak activeApiKey");
  assert.ok(!text.includes(extraBearer), "must not leak Bearer token");
  assert.ok(!text.includes(extraSk), "must not leak sk-or-* token");
  assert.ok(text.includes("[REDACTED]"));

  // Also test redaction across the 500-char slice boundary so prefix cannot leak.
  const paddedBody = "x".repeat(492) + activeKey;
  const redactedSlice = redactSecrets(paddedBody, activeKey).slice(0, 500);
  assert.ok(!redactedSlice.includes(activeKey.slice(0, 8)));
});

test("IF-3: thrown fetchImpl error reflecting apiKey / Bearer is redacted before MCP output", async () => {
  const config = loadDispatchConfig({});
  const ledger = newLedger();
  const activeKey = SYNTHETIC_VALID_KEY;

  const resp = await executeOpenRouterReview({
    env: authorizedEnv({ OPENROUTER_API_KEY: activeKey }),
    config,
    input: { model_id: config.modelAllowlist[0], prompt: "Review", max_tokens: 128 },
    ledger,
    rateLimit: 20,
    withStateLock: async (fn) => fn(),
    tryAcquireRateToken: () => true,
    fetchImpl: async () => {
      throw new Error(`Proxy rejected header Authorization: Bearer ${activeKey} (key ${activeKey})`);
    },
  });

  assert.equal(resp.isError, true);
  const text = resp.content[0].text;
  assert.ok(!text.includes(activeKey), "must not leak activeApiKey from thrown error");
  assert.ok(text.includes("[REDACTED]"));
});

// ---------------------------------------------------------------------------
// Authorized mocked dispatch + ledger reconciliation
// ---------------------------------------------------------------------------

test("executeOpenRouterReview dispatches when opt-in, finite positive ceiling, and valid key are all explicitly set", async () => {
  const config = loadDispatchConfig({});
  const ledger = newLedger();
  let capturedAuth = "";
  let fetchCalls = 0;

  const mockFetch: typeof fetch = async (_url, init) => {
    fetchCalls += 1;
    const headers = init?.headers as Record<string, string>;
    capturedAuth = headers.Authorization;
    return new Response(
      JSON.stringify({
        model: config.modelAllowlist[0],
        choices: [{ message: { content: "LGTM" } }],
        usage: { prompt_tokens: 10, completion_tokens: 5, total_cost: 0.02 },
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    );
  };

  const resp = await executeOpenRouterReview({
    env: authorizedEnv(),
    config,
    input: {
      model_id: config.modelAllowlist[0],
      prompt: "Review this patch",
      max_tokens: 256,
    },
    ledger,
    rateLimit: 20,
    withStateLock: async (fn) => fn(),
    tryAcquireRateToken: () => true,
    fetchImpl: mockFetch,
  });

  assert.equal(fetchCalls, 1);
  assert.equal(capturedAuth, `Bearer ${SYNTHETIC_VALID_KEY}`);
  assert.equal(resp.isError, undefined);
  assert.equal(ledger.committedSpendUsd, 0.02);
  assert.equal(ledger.reservedSpendUsd, 0);
  const parsed = JSON.parse(resp.content[0].text);
  assert.equal(parsed.content, "LGTM");
  assert.equal(parsed.tokens_used, 15);
});

// ---------------------------------------------------------------------------
// Layer 2 compiled MCP entrypoint integration check (P1-0 + IF-1 + IF-7)
// ---------------------------------------------------------------------------

test("compiled MCP entrypoint exits 78 before creating state file on missing opt-in, bad ceiling, or invalid key", () => {
  const thisDir = path.dirname(fileURLToPath(import.meta.url));
  const distIndex = path.join(thisDir, "dist", "index.js");
  assert.ok(fs.existsSync(distIndex), "dist/index.js must be built via pretest before running integration test");

  const rejectCases: Array<{ label: string; env: NodeJS.ProcessEnv }> = [
    // P1-0: real-looking key alone without opt-in or without ceiling
    {
      label: "key-only-no-opt-in-no-ceiling",
      env: { OPENROUTER_API_KEY: SYNTHETIC_SK_KEY },
    },
    {
      label: "key-and-ceiling-but-no-opt-in",
      env: { OPENROUTER_API_KEY: SYNTHETIC_SK_KEY, OPENROUTER_SPEND_CEILING_USD: "1" },
    },
    {
      label: "opt-in-true-not-1",
      env: {
        OPENROUTER_ALLOW_PAID_DISPATCH: "true",
        OPENROUTER_SPEND_CEILING_USD: "1",
        OPENROUTER_API_KEY: SYNTHETIC_SK_KEY,
      },
    },
    {
      label: "opt-in-with-zero-ceiling",
      env: {
        OPENROUTER_ALLOW_PAID_DISPATCH: "1",
        OPENROUTER_SPEND_CEILING_USD: "0",
        OPENROUTER_API_KEY: SYNTHETIC_SK_KEY,
      },
    },
    {
      label: "opt-in-with-missing-ceiling",
      env: {
        OPENROUTER_ALLOW_PAID_DISPATCH: "1",
        OPENROUTER_API_KEY: SYNTHETIC_SK_KEY,
      },
    },
    {
      label: "opt-in-with-overflow-ceiling",
      env: {
        OPENROUTER_ALLOW_PAID_DISPATCH: "1",
        OPENROUTER_SPEND_CEILING_USD: "1e999",
        OPENROUTER_API_KEY: SYNTHETIC_SK_KEY,
      },
    },
    // IF-1: template & NBSP keys even when opt-in & ceiling are valid
    {
      label: "windows-percent-key",
      env: authorizedEnv({ OPENROUTER_API_KEY: "%OPENROUTER_API_KEY%" }),
    },
    {
      label: "prefixed-angle-key",
      env: authorizedEnv({ OPENROUTER_API_KEY: "sk-or-v1-<insert-api-key>" }),
    },
    {
      label: "nbsp-key",
      env: authorizedEnv({ OPENROUTER_API_KEY: "explicit-openrouter\u00a0key-9182736455" }),
    },
    {
      label: "claude-placeholder-key",
      env: authorizedEnv({ OPENROUTER_API_KEY: "${OPENROUTER_API_KEY}" }),
    },
  ];

  for (const tc of rejectCases) {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "or-dispatch-guard-"));
    try {
      const childEnv: NodeJS.ProcessEnv = {
        PATH: process.env.PATH,
        HOME: tmpHome,
        ...tc.env,
      };
      const proc = spawnSync(process.execPath, [distIndex], {
        env: childEnv,
        input: "",
        encoding: "utf8",
        timeout: 5000,
      });
      assert.equal(
        proc.status,
        78,
        `expected exit 78 for ${tc.label}, got ${proc.status}: ${proc.stderr}`,
      );
      const stateFile = path.join(tmpHome, ".config", "interflux", "openrouter-state.json");
      assert.equal(
        fs.existsSync(stateFile),
        false,
        `must not create state file on rejected case ${tc.label}`,
      );
      assert.ok(
        !proc.stderr.includes(SYNTHETIC_SK_KEY),
        `stderr must never echo API key (${tc.label})`,
      );
    } finally {
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  }
});

test("resolvePaidDispatchAuth succeeds only when all three invariants hold", () => {
  const ok = resolvePaidDispatchAuth(authorizedEnv());
  assert.equal(ok.ok, true);
  if (ok.ok) {
    assert.equal(ok.apiKey, SYNTHETIC_VALID_KEY);
    assert.equal(ok.spendCeilingUsd, 1);
  }
});

// ---------------------------------------------------------------------------
// IF-R2-1: Plugin manifests must NOT supply implicit OPENROUTER_SPEND_CEILING_USD
// ---------------------------------------------------------------------------

function expandManifestEnv(
  manifestEnv: Record<string, string>,
  parentEnv: NodeJS.ProcessEnv,
  unsetMode: "unexpanded" | "empty",
): NodeJS.ProcessEnv {
  const out: NodeJS.ProcessEnv = {};
  for (const [k, raw] of Object.entries(manifestEnv)) {
    out[k] = raw.replace(/\$\{([A-Za-z_][A-Za-z0-9_]*)\}/g, (match, name) => {
      if (parentEnv[name] !== undefined) return parentEnv[name]!;
      return unsetMode === "empty" ? "" : match;
    });
  }
  return out;
}

test("IF-R2-1: plugin.json and kimi.plugin.json pass through spend ceiling & opt-in without implicit monetary default", () => {
  const thisDir = path.dirname(fileURLToPath(import.meta.url));
  const repoRoot = path.resolve(thisDir, "..", "..");
  const distIndex = path.join(thisDir, "dist", "index.js");
  assert.ok(fs.existsSync(distIndex), "dist/index.js must be built via pretest");

  for (const rel of [".claude-plugin/plugin.json", "kimi.plugin.json"]) {
    const manifest = JSON.parse(fs.readFileSync(path.join(repoRoot, rel), "utf8"));
    const envSpec: Record<string, string> = manifest.mcpServers["openrouter-dispatch"].env;
    assert.equal(
      envSpec.OPENROUTER_SPEND_CEILING_USD,
      "${OPENROUTER_SPEND_CEILING_USD}",
      `${rel} must not hardcode OPENROUTER_SPEND_CEILING_USD`,
    );
    assert.equal(
      envSpec.OPENROUTER_ALLOW_PAID_DISPATCH,
      "${OPENROUTER_ALLOW_PAID_DISPATCH}",
      `${rel} must pass through OPENROUTER_ALLOW_PAID_DISPATCH`,
    );

    // (a) Unset parent ceiling -> rejected by resolvePaidDispatchAuth AND compiled entrypoint exits 78.
    for (const unsetMode of ["unexpanded", "empty"] as const) {
      const childEnv = expandManifestEnv(
        envSpec,
        {
          OPENROUTER_ALLOW_PAID_DISPATCH: "1",
          OPENROUTER_API_KEY: SYNTHETIC_SK_KEY,
        },
        unsetMode,
      );
      const auth = resolvePaidDispatchAuth(childEnv);
      assert.equal(auth.ok, false, `${rel} (${unsetMode}): unset ceiling must fail closed`);
      if (!auth.ok) assert.equal(auth.error, "unauthorized_invalid_spend_ceiling");

      const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "or-r2-1-"));
      try {
        const proc = spawnSync(process.execPath, [distIndex], {
          env: { PATH: process.env.PATH, HOME: tmpHome, ...childEnv },
          input: "",
          encoding: "utf8",
          timeout: 5000,
        });
        assert.equal(proc.status, 78, `${rel} (${unsetMode}): compiled entrypoint must exit 78`);
      } finally {
        fs.rmSync(tmpHome, { recursive: true, force: true });
      }
    }

    // (b) Parent $0.02 ceiling -> effective ceiling stays $0.02 (never clobbered to $1.00).
    const lowEnv = expandManifestEnv(
      envSpec,
      {
        OPENROUTER_ALLOW_PAID_DISPATCH: "1",
        OPENROUTER_SPEND_CEILING_USD: "0.02",
        OPENROUTER_API_KEY: SYNTHETIC_SK_KEY,
      },
      "unexpanded",
    );
    assert.equal(lowEnv.OPENROUTER_SPEND_CEILING_USD, "0.02");
    const lowAuth = resolvePaidDispatchAuth(lowEnv);
    assert.equal(lowAuth.ok, true);
    if (lowAuth.ok) {
      assert.equal(lowAuth.spendCeilingUsd, 0.02);
    }
  }
});

// ---------------------------------------------------------------------------
// IF-R2-2: Admission & preflight never permit projected exposure > ceiling
// ---------------------------------------------------------------------------

test("IF-R2-2: admitAndReserve and executeOpenRouterReview reject projected spend exceeding ceiling", async () => {
  const config = loadDispatchConfig({ OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50" });

  // Scenario 1: $0.00 spend, $0.01 ceiling, $0.50 estimate -> DENIED (0 fetch, $0.00 committed)
  {
    const ledger = newLedger();
    assert.deepEqual(admitAndReserve(ledger, 0.01, 0.5), { ok: false, kind: "spend" });
    assert.equal(ledger.reservedSpendUsd, 0);

    let fetchCalls = 0;
    const resp = await executeOpenRouterReview({
      env: authorizedEnv({ OPENROUTER_SPEND_CEILING_USD: "0.01" }),
      config,
      input: { model_id: config.modelAllowlist[0], prompt: "Review", max_tokens: 128 },
      ledger,
      rateLimit: 20,
      withStateLock: async (fn) => fn(),
      tryAcquireRateToken: () => true,
      fetchImpl: async () => {
        fetchCalls += 1;
        throw new Error("fetchImpl must not execute when estimate exceeds ceiling");
      },
    });
    assert.equal(fetchCalls, 0);
    assert.equal(resp.isError, true);
    assert.equal(JSON.parse(resp.content[0].text).error, "spend_ceiling_exceeded");
    assert.equal(ledger.committedSpendUsd, 0);
    assert.equal(ledger.reservedSpendUsd, 0);
  }

  // Scenario 2: $0.90 spend, $1.00 ceiling, $0.50 estimate -> DENIED (0 fetch, $0.90 committed)
  {
    const ledger = newLedger();
    ledger.committedSpendUsd = 0.9;
    assert.deepEqual(admitAndReserve(ledger, 1.0, 0.5), { ok: false, kind: "spend" });
    assert.equal(ledger.reservedSpendUsd, 0);

    let fetchCalls = 0;
    const resp = await executeOpenRouterReview({
      env: authorizedEnv({ OPENROUTER_SPEND_CEILING_USD: "1.00" }),
      config,
      input: { model_id: config.modelAllowlist[0], prompt: "Review", max_tokens: 128 },
      ledger,
      rateLimit: 20,
      withStateLock: async (fn) => fn(),
      tryAcquireRateToken: () => true,
      fetchImpl: async () => {
        fetchCalls += 1;
        throw new Error("fetchImpl must not execute when committed + estimate exceeds ceiling");
      },
    });
    assert.equal(fetchCalls, 0);
    assert.equal(resp.isError, true);
    assert.equal(JSON.parse(resp.content[0].text).error, "spend_ceiling_exceeded");
    assert.equal(ledger.committedSpendUsd, 0.9);
    assert.equal(ledger.reservedSpendUsd, 0);
  }

  // Scenario 3: $0.75 spend, $2.00 -> $0.25 lowered ceiling after reservation -> ABORTED (0 fetch, $0.75 committed)
  {
    const ledger = newLedger();
    ledger.committedSpendUsd = 0.75;
    const liveEnv = authorizedEnv({ OPENROUTER_SPEND_CEILING_USD: "2.00" });
    let fetchCalls = 0;

    const resp = await executeOpenRouterReview({
      getEnv: () => liveEnv,
      config,
      input: { model_id: config.modelAllowlist[0], prompt: "Review", max_tokens: 128 },
      ledger,
      rateLimit: 20,
      withStateLock: async (fn) => fn(),
      tryAcquireRateToken: () => {
        // Lower live spend ceiling after reservation succeeds, right before fetchImpl.
        liveEnv.OPENROUTER_SPEND_CEILING_USD = "0.25";
        return true;
      },
      fetchImpl: async () => {
        fetchCalls += 1;
        throw new Error("fetchImpl must not execute after live ceiling drop");
      },
    });
    assert.equal(fetchCalls, 0);
    assert.equal(resp.isError, true);
    assert.equal(JSON.parse(resp.content[0].text).error, "spend_ceiling_exceeded");
    assert.equal(ledger.committedSpendUsd, 0.75);
    assert.equal(ledger.reservedSpendUsd, 0);
  }
});

// ---------------------------------------------------------------------------
// IF-R2-3: Lowercase & mixed-case percent-encoded key reflection redaction
// ---------------------------------------------------------------------------

test("IF-R2-3: lowercase and mixed-case percent-encoded active key never leaks on HTTP 401 or thrown errors", async () => {
  const config = loadDispatchConfig({});
  const activeKey = ["explicit+key", "secret=val", "9182736455"].join("/");
  const upperEnc = encodeURIComponent(activeKey);
  const lowerEnc = upperEnc.replace(/%[0-9A-F]{2}/g, (m) => m.toLowerCase());
  const mixedEnc = upperEnc
    .replace(/%2F/g, "%2f")
    .replace(/%3D/g, "%3d");
  const doubleEnc = lowerEnc.replace(/%/g, "%25");

  assert.notEqual(lowerEnc, upperEnc, "test key must contain hex letters in percent escapes");

  for (const variant of [activeKey, upperEnc, lowerEnc, mixedEnc, doubleEnc]) {
    const out = redactSecrets(`reflected_param=${variant}&ok=1`, activeKey);
    assert.ok(!out.includes(variant), `redactSecrets leaked variant ${variant}`);
    assert.ok(!out.includes(activeKey), "redactSecrets leaked raw activeKey");
    assert.ok(out.includes("[REDACTED]"));
  }

  // HTTP 401 reflecting lowercase %xx encoded key
  {
    const ledger = newLedger();
    const resp = await executeOpenRouterReview({
      env: authorizedEnv({ OPENROUTER_API_KEY: activeKey }),
      config,
      input: { model_id: config.modelAllowlist[0], prompt: "Review", max_tokens: 128 },
      ledger,
      rateLimit: 20,
      withStateLock: async (fn) => fn(),
      tryAcquireRateToken: () => true,
      fetchImpl: async () =>
        new Response(
          JSON.stringify({ error: `Invalid credentials: key=${lowerEnc} raw=${activeKey}` }),
          { status: 401, headers: { "Content-Type": "application/json" } },
        ),
    });
    assert.equal(resp.isError, true);
    const text = resp.content[0].text;
    assert.ok(!text.includes(lowerEnc), "HTTP 401 leaked lowercase percent-encoded key");
    assert.ok(!text.includes(activeKey), "HTTP 401 leaked raw key");
    assert.ok(text.includes("[REDACTED]"));
  }

  // Thrown request exception reflecting lowercase %xx encoded key
  {
    const ledger = newLedger();
    const resp = await executeOpenRouterReview({
      env: authorizedEnv({ OPENROUTER_API_KEY: activeKey }),
      config,
      input: { model_id: config.modelAllowlist[0], prompt: "Review", max_tokens: 128 },
      ledger,
      rateLimit: 20,
      withStateLock: async (fn) => fn(),
      tryAcquireRateToken: () => true,
      fetchImpl: async () => {
        throw new Error(`Upstream failed at https://proxy.example/check?k=${lowerEnc}`);
      },
    });
    assert.equal(resp.isError, true);
    const text = resp.content[0].text;
    assert.ok(!text.includes(lowerEnc), "thrown error leaked lowercase percent-encoded key");
    assert.ok(!text.includes(activeKey), "thrown error leaked raw key");
    assert.ok(text.includes("[REDACTED]"));
  }
});

// ---------------------------------------------------------------------------
// Compiled MCP server stdio end-to-end tests for IF-R2-2 & IF-R2-3
// ---------------------------------------------------------------------------

function runCompiledMcpToolCall(opts: {
  env: NodeJS.ProcessEnv;
  initialCommittedUsd?: number;
  preloadSource: string;
}): {
  status: number | null;
  stdout: string;
  stderr: string;
  toolResult: { content: Array<{ type: string; text: string }>; isError?: boolean };
  persistedSpendUsd: number;
  fetchCalls: number;
} {
  const thisDir = path.dirname(fileURLToPath(import.meta.url));
  const distIndex = path.join(thisDir, "dist", "index.js");
  assert.ok(fs.existsSync(distIndex), "dist/index.js must be built via pretest");

  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "or-mcp-stdio-"));
  try {
    const stateDir = path.join(tmpHome, ".config", "interflux");
    const stateFile = path.join(stateDir, "openrouter-state.json");
    if (opts.initialCommittedUsd !== undefined) {
      fs.mkdirSync(stateDir, { recursive: true });
      fs.writeFileSync(
        stateFile,
        JSON.stringify({
          state_schema_version: STATE_SCHEMA_VERSION,
          tokenBucket: 20,
          lastRefill: Date.now(),
          cumulativeSpendUsd: opts.initialCommittedUsd,
          pending_reservations: {},
          updatedAt: new Date().toISOString(),
        }),
      );
    }

    const fetchCountFile = path.join(tmpHome, "fetch-calls.txt");
    fs.writeFileSync(fetchCountFile, "0");
    const preloadPath = path.join(tmpHome, "preload.mjs");
    fs.writeFileSync(preloadPath, opts.preloadSource);

    const reqs = [
      JSON.stringify({
        jsonrpc: "2.0",
        id: 1,
        method: "initialize",
        params: {
          protocolVersion: "2024-11-05",
          capabilities: {},
          clientInfo: { name: "test-client", version: "1.0.0" },
        },
      }),
      JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }),
      JSON.stringify({
        jsonrpc: "2.0",
        id: 2,
        method: "tools/call",
        params: {
          name: "review_with_model",
          arguments: {
            model_id: DEFAULT_MODEL_ALLOWLIST[0],
            prompt: "Review this patch",
            max_tokens: 128,
          },
        },
      }),
    ].join("\n") + "\n";

    const proc = spawnSync(
      process.execPath,
      ["--import", preloadPath, distIndex],
      {
        env: {
          PATH: process.env.PATH,
          HOME: tmpHome,
          TEST_FETCH_COUNT_FILE: fetchCountFile,
          ...opts.env,
        },
        input: reqs,
        encoding: "utf8",
        timeout: 10000,
      },
    );

    const lines = proc.stdout
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter((l) => l.length > 0)
      .map((l) => JSON.parse(l));
    const callResp = lines.find((m) => m.id === 2);
    assert.ok(
      callResp && callResp.result,
      `missing MCP tools/call response (status=${proc.status}, stderr=${proc.stderr}, stdout=${proc.stdout})`,
    );

    const persisted = fs.existsSync(stateFile)
      ? JSON.parse(fs.readFileSync(stateFile, "utf8")).cumulativeSpendUsd
      : 0;
    const fetchCalls = Number.parseInt(fs.readFileSync(fetchCountFile, "utf8").trim(), 10);

    return {
      status: proc.status,
      stdout: proc.stdout,
      stderr: proc.stderr,
      toolResult: callResp.result,
      persistedSpendUsd: persisted,
      fetchCalls,
    };
  } finally {
    fs.rmSync(tmpHome, { recursive: true, force: true });
  }
}

test("IF-R2-2 compiled MCP server stdio: all 3 spend ceiling scenarios deny with 0 fetch and preserve ledger", () => {
  const zeroFetchPreload = `
import * as fs from "node:fs";
globalThis.fetch = async () => {
  const f = process.env.TEST_FETCH_COUNT_FILE;
  fs.writeFileSync(f, String(Number(fs.readFileSync(f, "utf8")) + 1));
  throw new Error("fetch must not be called");
};
`;

  // 1. $0.00 spend, $0.01 ceiling, $0.50 estimate
  {
    const res = runCompiledMcpToolCall({
      env: authorizedEnv({
        OPENROUTER_SPEND_CEILING_USD: "0.01",
        OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
      }),
      initialCommittedUsd: 0,
      preloadSource: zeroFetchPreload,
    });
    assert.equal(res.fetchCalls, 0);
    assert.equal(res.toolResult.isError, true);
    assert.equal(JSON.parse(res.toolResult.content[0].text).error, "spend_ceiling_exceeded");
    assert.equal(res.persistedSpendUsd, 0);
  }

  // 2. $0.90 spend, $1.00 ceiling, $0.50 estimate
  {
    const res = runCompiledMcpToolCall({
      env: authorizedEnv({
        OPENROUTER_SPEND_CEILING_USD: "1.00",
        OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
      }),
      initialCommittedUsd: 0.9,
      preloadSource: zeroFetchPreload,
    });
    assert.equal(res.fetchCalls, 0);
    assert.equal(res.toolResult.isError, true);
    assert.equal(JSON.parse(res.toolResult.content[0].text).error, "spend_ceiling_exceeded");
    assert.equal(res.persistedSpendUsd, 0.9);
  }

  // 3. $0.75 spend, $2.00 -> $0.25 lowered live after reservation lock saveState, $0.50 estimate
  {
    const lowerCeilingAfterReservePreload = `
import * as fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
let renameCount = 0;
const origRename = fs.promises.rename.bind(fs.promises);
fs.promises.rename = async (...args) => {
  const out = await origRename(...args);
  renameCount += 1;
  // Rename #1 is startup priming; Rename #2 is admission/reservation lock saveState.
  if (renameCount === 2) {
    process.env.OPENROUTER_SPEND_CEILING_USD = "0.25";
  }
  return out;
};
syncBuiltinESMExports();
globalThis.fetch = async () => {
  const f = process.env.TEST_FETCH_COUNT_FILE;
  fs.writeFileSync(f, String(Number(fs.readFileSync(f, "utf8")) + 1));
  throw new Error("fetch must not be called after live ceiling drop");
};
`;
    const res = runCompiledMcpToolCall({
      env: authorizedEnv({
        OPENROUTER_SPEND_CEILING_USD: "2.00",
        OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
      }),
      initialCommittedUsd: 0.75,
      preloadSource: lowerCeilingAfterReservePreload,
    });
    assert.equal(res.fetchCalls, 0);
    assert.equal(res.toolResult.isError, true);
    const body = JSON.parse(res.toolResult.content[0].text);
    assert.equal(body.error, "spend_ceiling_exceeded");
    assert.ok(
      body.message.includes("live ceiling $0.25"),
      `expected preflight live ceiling $0.25 rejection, got: ${body.message}`,
    );
    assert.equal(res.persistedSpendUsd, 0.75);
  }
});

test("IF-R2-3 compiled MCP server stdio: lowercase %xx encoded key never leaks to stdout or stderr on 401 or throw", () => {
  const activeKey = ["explicit+key", "secret=val", "9182736455"].join("/");
  const lowerEnc = encodeURIComponent(activeKey).replace(/%[0-9A-F]{2}/g, (m) => m.toLowerCase());

  // 1. HTTP 401 response body reflecting lowercase %xx encoded key
  {
    const preload401 = `
import * as fs from "node:fs";
globalThis.fetch = async () => {
  const f = process.env.TEST_FETCH_COUNT_FILE;
  fs.writeFileSync(f, String(Number(fs.readFileSync(f, "utf8")) + 1));
  return new Response(
    JSON.stringify({ error: "Auth failed for key=${lowerEnc}" }),
    { status: 401, headers: { "Content-Type": "application/json" } },
  );
};
`;
    const res = runCompiledMcpToolCall({
      env: authorizedEnv({ OPENROUTER_API_KEY: activeKey, OPENROUTER_SPEND_CEILING_USD: "1.00" }),
      preloadSource: preload401,
    });
    assert.equal(res.fetchCalls, 1);
    assert.equal(res.toolResult.isError, true);
    assert.ok(!res.stdout.includes(lowerEnc), "MCP stdout leaked lowercase encoded key on HTTP 401");
    assert.ok(!res.stdout.includes(activeKey), "MCP stdout leaked raw key on HTTP 401");
    assert.ok(!res.stderr.includes(lowerEnc), "MCP stderr leaked lowercase encoded key on HTTP 401");
    assert.ok(!res.stderr.includes(activeKey), "MCP stderr leaked raw key on HTTP 401");
    assert.ok(res.toolResult.content[0].text.includes("[REDACTED]"));
  }

  // 2. Thrown request exception reflecting lowercase %xx encoded key
  {
    const preloadThrow = `
import * as fs from "node:fs";
globalThis.fetch = async () => {
  const f = process.env.TEST_FETCH_COUNT_FILE;
  fs.writeFileSync(f, String(Number(fs.readFileSync(f, "utf8")) + 1));
  throw new Error("Connection reset while posting key=${lowerEnc}");
};
`;
    const res = runCompiledMcpToolCall({
      env: authorizedEnv({ OPENROUTER_API_KEY: activeKey, OPENROUTER_SPEND_CEILING_USD: "1.00" }),
      preloadSource: preloadThrow,
    });
    assert.equal(res.fetchCalls, 1);
    assert.equal(res.toolResult.isError, true);
    assert.ok(!res.stdout.includes(lowerEnc), "MCP stdout leaked lowercase encoded key on throw");
    assert.ok(!res.stdout.includes(activeKey), "MCP stdout leaked raw key on throw");
    assert.ok(!res.stderr.includes(lowerEnc), "MCP stderr leaked lowercase encoded key on throw");
    assert.ok(!res.stderr.includes(activeKey), "MCP stderr leaked raw key on throw");
    assert.ok(res.toolResult.content[0].text.includes("[REDACTED]"));
  }
});

// ---------------------------------------------------------------------------
// IF-R3-1: Cross-process persisted pending_reservations & stale pruning
// ---------------------------------------------------------------------------

function getVerifiedDeadPid(): number {
  const probe = spawnSync(process.execPath, ["-e", ""], { encoding: "utf8" });
  const deadPid = probe.pid;
  assert.ok(typeof deadPid === "number" && deadPid > 0, "expected valid exited child PID");
  // Confirm ESRCH before using it in tests.
  let errCode: string | undefined;
  try {
    process.kill(deadPid, 0);
  } catch (err: unknown) {
    errCode = (err as NodeJS.ErrnoException | undefined)?.code;
  }
  assert.equal(errCode, "ESRCH", `expected exited PID ${deadPid} to report ESRCH`);
  return deadPid;
}

test("IF-R3-1 / IF-R4-1: pending_reservations prune ONLY ESRCH dead PIDs and retain live/EPERM/EACCES holds past TTL", async () => {
  const deadPid = getVerifiedDeadPid();
  assert.equal(isProcessAlive(process.pid), true);
  assert.equal(isProcessAlive(deadPid), false);

  // Verify EPERM and EACCES fail closed (treated as alive, never pruned).
  const origKill = process.kill;
  try {
    for (const errCode of ["EPERM", "EACCES"] as const) {
      (process as { kill: typeof process.kill }).kill = ((
        _pid: number,
        _sig?: string | number,
      ) => {
        const e = new Error("permission denied") as NodeJS.ErrnoException;
        e.code = errCode;
        throw e;
      }) as typeof process.kill;
      assert.equal(
        isProcessAlive(424242),
        true,
        `${errCode} must fail closed as alive`,
      );
    }
  } finally {
    (process as { kill: typeof process.kill }).kill = origKill;
  }

  const now = 1_700_000_000_000;
  const ledger = newLedger();
  replacePendingReservations(ledger, {
    "live-hold": {
      id: "live-hold",
      amount_usd: 0.2,
      pid: process.pid,
      created_at_ms: now - 1000,
      expires_at_ms: now + DEFAULT_RESERVATION_TTL_MS,
    },
    "dead-hold": {
      id: "dead-hold",
      amount_usd: 0.4,
      pid: deadPid,
      created_at_ms: now - 1000,
      expires_at_ms: now + DEFAULT_RESERVATION_TTL_MS,
    },
    "live-past-ttl": {
      id: "live-past-ttl",
      amount_usd: 0.1,
      pid: process.pid,
      created_at_ms: now - 600_000,
      expires_at_ms: now - 301_000,
    },
  });

  // Only the ESRCH dead PID is pruned; live PIDs are retained even well past TTL.
  const pruned = prunePendingReservations(ledger, now + 10_000_000);
  assert.deepEqual(pruned, ["dead-hold"]);
  assert.deepEqual(
    Object.keys(ledger.pendingReservations).sort(),
    ["live-hold", "live-past-ttl"],
  );
  assert.ok(Math.abs(ledger.reservedSpendUsd - 0.3) < 1e-9);
  assert.ok(
    Math.abs(sumPendingReservations(ledger.pendingReservations, "live-hold") - 0.1) < 1e-9,
  );

  // Another $0.25 reservation against $0.50 ceiling fails while live holds ($0.30) are active.
  assert.deepEqual(
    admitAndReserve(ledger, 0.5, 0.25, { nowMs: now }),
    { ok: false, kind: "spend" },
  );
  // $0.20 fits exactly ($0.30 + $0.20 === $0.50).
  const admitted = admitAndReserve(ledger, 0.5, 0.2, { nowMs: now });
  assert.equal(admitted.ok, true);
  if (admitted.ok) {
    assert.ok(Math.abs(ledger.reservedSpendUsd - 0.5) < 1e-9);
    // Reconciling admitted.reservationId removes ONLY that ID, preserving live holds.
    reconcile(ledger, 0.2, 0.05, true, admitted.reservationId);
    assert.equal(ledger.committedSpendUsd, 0.05);
    assert.ok(Math.abs(ledger.reservedSpendUsd - 0.3) < 1e-9);
    assert.deepEqual(
      Object.keys(ledger.pendingReservations).sort(),
      ["live-hold", "live-past-ttl"],
    );
  }

  // Preflight recheck accounts for (committed + otherActiveReservations + thisReservation)
  // and releases only this reservation on rejection without touching otherActiveReservations.
  const preflightLedger = newLedger();
  preflightLedger.committedSpendUsd = 0.2;
  replacePendingReservations(preflightLedger, {
    "other-proc": {
      id: "other-proc",
      amount_usd: 0.4,
      pid: process.pid,
      created_at_ms: now - 500,
      expires_at_ms: now + 60_000,
    },
  });
  const liveEnv = authorizedEnv({ OPENROUTER_SPEND_CEILING_USD: "1.20" });
  const cfg = loadDispatchConfig({ OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50" });
  let fetchCalls = 0;
  let lockCalls = 0;
  const resp = await executeOpenRouterReview({
    getEnv: () => liveEnv,
    config: cfg,
    input: { model_id: cfg.modelAllowlist[0], prompt: "Review", max_tokens: 64 },
    ledger: preflightLedger,
    rateLimit: 20,
    nowMs: () => now,
    withStateLock: async (fn) => {
      lockCalls += 1;
      // On preflight lock (#2), lower live ceiling to $1.00:
      // committed ($0.20) + other-proc ($0.40) + this ($0.50) = $1.10 > $1.00 -> REJECT!
      if (lockCalls === 2) {
        liveEnv.OPENROUTER_SPEND_CEILING_USD = "1.00";
      }
      return fn();
    },
    tryAcquireRateToken: () => true,
    fetchImpl: async () => {
      fetchCalls += 1;
      throw new Error("fetchImpl must not run when total cross-process exposure exceeds live ceiling");
    },
  });
  assert.equal(fetchCalls, 0);
  assert.equal(resp.isError, true);
  assert.equal(JSON.parse(resp.content[0].text).error, "spend_ceiling_exceeded");
  assert.equal(preflightLedger.committedSpendUsd, 0.2);
  assert.equal(preflightLedger.reservedSpendUsd, 0.4);
  assert.deepEqual(Object.keys(preflightLedger.pendingReservations), ["other-proc"]);
});

async function spawnCompiledMcpChild(opts: {
  distIndex: string;
  preloadPath: string;
  homeDir: string;
  env: NodeJS.ProcessEnv;
  prompt: string;
}): Promise<{
  pid: number | undefined;
  status: number | null;
  stdout: string;
  stderr: string;
  toolResult: { content: Array<{ type: string; text: string }>; isError?: boolean };
}> {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, ["--import", opts.preloadPath, opts.distIndex], {
      env: {
        PATH: process.env.PATH,
        HOME: opts.homeDir,
        ...opts.env,
      },
      stdio: ["pipe", "pipe", "pipe"],
    });
    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (d: Buffer) => {
      stdout += d.toString("utf8");
    });
    child.stderr.on("data", (d: Buffer) => {
      stderr += d.toString("utf8");
    });
    child.on("error", reject);
    const reqs =
      [
        JSON.stringify({
          jsonrpc: "2.0",
          id: 1,
          method: "initialize",
          params: {
            protocolVersion: "2024-11-05",
            capabilities: {},
            clientInfo: { name: "r4-2proc-test", version: "1.0.0" },
          },
        }),
        JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }),
        JSON.stringify({
          jsonrpc: "2.0",
          id: 2,
          method: "tools/call",
          params: {
            name: "review_with_model",
            arguments: {
              model_id: DEFAULT_MODEL_ALLOWLIST[0],
              prompt: opts.prompt,
              max_tokens: 64,
            },
          },
        }),
      ].join("\n") + "\n";
    child.stdin.end(reqs);
    child.on("close", (status) => {
      try {
        const lines = stdout
          .split(/\r?\n/)
          .map((l) => l.trim())
          .filter((l) => l.length > 0)
          .map((l) => JSON.parse(l));
        const callResp = lines.find((m) => m.id === 2);
        assert.ok(
          callResp && callResp.result,
          `missing MCP tools/call response (status=${status}, stderr=${stderr}, stdout=${stdout})`,
        );
        resolve({ pid: child.pid, status, stdout, stderr, toolResult: callResp.result });
      } catch (err) {
        reject(err);
      }
    });
  });
}

test("IF-R3-1 compiled MCP server stdio: 2 concurrent processes sharing $0.50 ceiling execute only 1 fetch ($0.50 spend) and recover stale reservations", async () => {
  const thisDir = path.dirname(fileURLToPath(import.meta.url));
  const distIndex = path.join(thisDir, "dist", "index.js");
  assert.ok(fs.existsSync(distIndex), "dist/index.js must be built via pretest");

  // --- Part A: Deterministic paused-fetch overlap between 2 live processes ---
  {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "or-r3-1-overlap-"));
    const stateFile = path.join(tmpHome, ".config", "interflux", "openrouter-state.json");
    let fetchCount = 0;
    let firstArrivedResolve!: () => void;
    const firstArrived = new Promise<void>((r) => {
      firstArrivedResolve = r;
    });
    let releaseFirstResolve!: () => void;
    const releaseFirst = new Promise<void>((r) => {
      releaseFirstResolve = r;
    });

    const server = http.createServer((req, res) => {
      fetchCount += 1;
      const mySeq = fetchCount;
      req.resume();
      req.on("end", async () => {
        if (mySeq === 1) {
          firstArrivedResolve();
          await releaseFirst;
        }
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            model: DEFAULT_MODEL_ALLOWLIST[0],
            choices: [{ message: { content: `ok-${mySeq}` } }],
            usage: { prompt_tokens: 10, completion_tokens: 5, total_cost: 0.5 },
          }),
        );
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const addr = server.address();
    assert.ok(addr && typeof addr !== "string");
    const preloadPath = path.join(tmpHome, "preload.mjs");
    fs.writeFileSync(
      preloadPath,
      `const origFetch = globalThis.fetch;
globalThis.fetch = (_url, init) => origFetch("http://127.0.0.1:${addr.port}/", init);
`,
    );

    try {
      const sharedEnv = authorizedEnv({
        OPENROUTER_SPEND_CEILING_USD: "0.50",
        OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
      });

      // Start process 1 and wait until its outbound fetch is actively paused in-flight.
      const p1Promise = spawnCompiledMcpChild({
        distIndex,
        preloadPath,
        homeDir: tmpHome,
        env: sharedEnv,
        prompt: "Review 1",
      });
      await firstArrived;

      // Verify state file on disk holds exactly 1 active pending reservation while P1 is in flight.
      const midState = JSON.parse(fs.readFileSync(stateFile, "utf8"));
      const midKeys = Object.keys(midState.pending_reservations ?? {});
      assert.equal(midKeys.length, 1, `expected 1 active persisted reservation mid-flight, got ${JSON.stringify(midState)}`);
      assert.equal(midState.pending_reservations[midKeys[0]].amount_usd, 0.5);
      assert.equal(midState.cumulativeSpendUsd, 0);

      // Launch process 2 concurrently while process 1 is still in flight -> MUST reject with 0 fetch!
      const p2 = await spawnCompiledMcpChild({
        distIndex,
        preloadPath,
        homeDir: tmpHome,
        env: sharedEnv,
        prompt: "Review 2",
      });
      assert.equal(p2.toolResult.isError, true);
      assert.equal(JSON.parse(p2.toolResult.content[0].text).error, "spend_ceiling_exceeded");
      assert.equal(fetchCount, 1, "process 2 must NOT execute a second fetch");

      // Release process 1's paused HTTP response and wait for clean reconciliation.
      releaseFirstResolve();
      const p1 = await p1Promise;
      assert.equal(p1.toolResult.isError, undefined);
      assert.equal(JSON.parse(p1.toolResult.content[0].text).content, "ok-1");
      assert.equal(fetchCount, 1, "total fetches across both processes must be exactly 1");

      const finalState = JSON.parse(fs.readFileSync(stateFile, "utf8"));
      assert.equal(finalState.cumulativeSpendUsd, 0.5, "final committed spend must be $0.50");
      assert.deepEqual(
        finalState.pending_reservations,
        {},
        "no leaked pending_reservations may remain after completion",
      );
    } finally {
      server.close();
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  }

  // --- Part B: Simultaneous 2-process Promise.all race with delayed mock HTTP server ---
  {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "or-r3-1-race-"));
    const stateFile = path.join(tmpHome, ".config", "interflux", "openrouter-state.json");
    let fetchCount = 0;

    const server = http.createServer((req, res) => {
      fetchCount += 1;
      req.resume();
      req.on("end", () => {
        setTimeout(() => {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(
            JSON.stringify({
              model: DEFAULT_MODEL_ALLOWLIST[0],
              choices: [{ message: { content: "winner" } }],
              usage: { prompt_tokens: 10, completion_tokens: 5, total_cost: 0.5 },
            }),
          );
        }, 300);
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const addr = server.address();
    assert.ok(addr && typeof addr !== "string");
    const preloadPath = path.join(tmpHome, "preload.mjs");
    fs.writeFileSync(
      preloadPath,
      `const origFetch = globalThis.fetch;
globalThis.fetch = (_url, init) => origFetch("http://127.0.0.1:${addr.port}/", init);
`,
    );

    try {
      const sharedEnv = authorizedEnv({
        OPENROUTER_SPEND_CEILING_USD: "0.50",
        OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
      });
      const [r1, r2] = await Promise.all([
        spawnCompiledMcpChild({ distIndex, preloadPath, homeDir: tmpHome, env: sharedEnv, prompt: "Race A" }),
        spawnCompiledMcpChild({ distIndex, preloadPath, homeDir: tmpHome, env: sharedEnv, prompt: "Race B" }),
      ]);
      const successes = [r1, r2].filter((r) => !r.toolResult.isError);
      const spendRejects = [r1, r2].filter(
        (r) => r.toolResult.isError && JSON.parse(r.toolResult.content[0].text).error === "spend_ceiling_exceeded",
      );
      assert.equal(successes.length, 1, "exactly 1 concurrent process must succeed");
      assert.equal(spendRejects.length, 1, "exactly 1 concurrent process must be rejected with spend_ceiling_exceeded");
      assert.equal(fetchCount, 1, "exactly 1 outbound HTTP fetch must execute");

      const finalState = JSON.parse(fs.readFileSync(stateFile, "utf8"));
      assert.equal(finalState.cumulativeSpendUsd, 0.5);
      assert.deepEqual(finalState.pending_reservations, {});
    } finally {
      server.close();
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  }

  // --- Part C: Dead-PID (ESRCH) reservation recovery via compiled dist/index.js ---
  {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "or-r3-1-dead-pid-"));
    const stateDir = path.join(tmpHome, ".config", "interflux");
    const stateFile = path.join(stateDir, "openrouter-state.json");
    fs.mkdirSync(stateDir, { recursive: true });

    const now = Date.now();
    const staleEntry = {
      id: "stale-dead-pid",
      amount_usd: 0.5,
      pid: getVerifiedDeadPid(),
      created_at_ms: now - 1000,
      expires_at_ms: now + 300_000,
    };

    fs.writeFileSync(
      stateFile,
      JSON.stringify({
        state_schema_version: STATE_SCHEMA_VERSION,
        tokenBucket: 20,
        lastRefill: now,
        cumulativeSpendUsd: 0,
        pending_reservations: { [staleEntry.id]: staleEntry },
        updatedAt: new Date(now).toISOString(),
      }),
    );

    let fetchCount = 0;
    const server = http.createServer((req, res) => {
      fetchCount += 1;
      req.resume();
      req.on("end", () => {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            model: DEFAULT_MODEL_ALLOWLIST[0],
            choices: [{ message: { content: "recovered-dead-pid" } }],
            usage: { prompt_tokens: 10, completion_tokens: 5, total_cost: 0.5 },
          }),
        );
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const addr = server.address();
    assert.ok(addr && typeof addr !== "string");
    const preloadPath = path.join(tmpHome, "preload.mjs");
    fs.writeFileSync(
      preloadPath,
      `const origFetch = globalThis.fetch;
globalThis.fetch = (_url, init) => origFetch("http://127.0.0.1:${addr.port}/", init);
`,
    );

    try {
      const res = await spawnCompiledMcpChild({
        distIndex,
        preloadPath,
        homeDir: tmpHome,
        env: authorizedEnv({
          OPENROUTER_SPEND_CEILING_USD: "0.50",
          OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
        }),
        prompt: "Recover dead-pid",
      });
      assert.equal(res.toolResult.isError, undefined, "dead-pid recovery must succeed");
      assert.equal(JSON.parse(res.toolResult.content[0].text).content, "recovered-dead-pid");
      assert.equal(fetchCount, 1);

      const finalState = JSON.parse(fs.readFileSync(stateFile, "utf8"));
      assert.equal(finalState.state_schema_version, STATE_SCHEMA_VERSION);
      assert.equal(finalState.cumulativeSpendUsd, 0.5);
      assert.deepEqual(finalState.pending_reservations, {});
    } finally {
      server.close();
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  }
});

// ---------------------------------------------------------------------------
// IF-R4-1: Live reservations NEVER expire while owner process is alive
// ---------------------------------------------------------------------------

test("IF-R4-1 compiled MCP server stdio: live reservations survive short TTL (180ms/600ms fetch) and 301s clock advance", async () => {
  const thisDir = path.dirname(fileURLToPath(import.meta.url));
  const distIndex = path.join(thisDir, "dist", "index.js");
  assert.ok(fs.existsSync(distIndex), "dist/index.js must be built via pretest");

  // Scenario (a): Short TTL (180 ms) + slower 600 ms mocked fetch under $0.50 ceiling.
  // Process 2 launches after TTL has elapsed while Process 1's fetch is still in flight
  // -> MUST be rejected (1 total fetch, $0.50 final spend, {} pending after completion).
  {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "or-r4-1-short-ttl-"));
    const stateFile = path.join(tmpHome, ".config", "interflux", "openrouter-state.json");
    let fetchCount = 0;
    let firstArrivedResolve!: () => void;
    const firstArrived = new Promise<void>((r) => {
      firstArrivedResolve = r;
    });

    const server = http.createServer((req, res) => {
      fetchCount += 1;
      const mySeq = fetchCount;
      req.resume();
      req.on("end", () => {
        if (mySeq === 1) firstArrivedResolve();
        setTimeout(() => {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(
            JSON.stringify({
              model: DEFAULT_MODEL_ALLOWLIST[0],
              choices: [{ message: { content: `ttl-ok-${mySeq}` } }],
              usage: { prompt_tokens: 10, completion_tokens: 5, total_cost: 0.5 },
            }),
          );
        }, 600);
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const addr = server.address();
    assert.ok(addr && typeof addr !== "string");
    const preloadPath = path.join(tmpHome, "preload.mjs");
    fs.writeFileSync(
      preloadPath,
      `const origFetch = globalThis.fetch;
globalThis.fetch = (_url, init) => origFetch("http://127.0.0.1:${addr.port}/", init);
`,
    );

    try {
      const sharedEnv = authorizedEnv({
        OPENROUTER_SPEND_CEILING_USD: "0.50",
        OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
        OPENROUTER_RESERVATION_TTL_MS: "180",
      });
      const p1Promise = spawnCompiledMcpChild({
        distIndex,
        preloadPath,
        homeDir: tmpHome,
        env: sharedEnv,
        prompt: "Long fetch under 180ms TTL",
      });
      await firstArrived;
      // Wait past the 180 ms TTL while Process 1's 600 ms fetch is still alive.
      await new Promise((r) => setTimeout(r, 250));

      const p2 = await spawnCompiledMcpChild({
        distIndex,
        preloadPath,
        homeDir: tmpHome,
        env: sharedEnv,
        prompt: "Second process after 180ms TTL",
      });
      assert.equal(p2.toolResult.isError, true, "process 2 must be denied while process 1 is alive");
      assert.equal(JSON.parse(p2.toolResult.content[0].text).error, "spend_ceiling_exceeded");
      assert.equal(fetchCount, 1, "process 2 must execute 0 fetches after short TTL elapsed");

      const p1 = await p1Promise;
      assert.equal(p1.toolResult.isError, undefined);
      assert.equal(JSON.parse(p1.toolResult.content[0].text).content, "ttl-ok-1");
      assert.equal(fetchCount, 1, "strictly 1 total fetch under $0.50 ceiling");

      const finalState = JSON.parse(fs.readFileSync(stateFile, "utf8"));
      assert.equal(finalState.state_schema_version, STATE_SCHEMA_VERSION);
      assert.equal(finalState.cumulativeSpendUsd, 0.5);
      assert.deepEqual(finalState.pending_reservations, {});
    } finally {
      server.close();
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  }

  // Scenario (b): 301 s simulated clock advance while Process 1 is alive and in flight
  // -> MUST retain Process 1's reservation (1 total fetch, $0.50 spend, {} pending).
  {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "or-r4-1-clock-301s-"));
    const stateFile = path.join(tmpHome, ".config", "interflux", "openrouter-state.json");
    let fetchCount = 0;
    let firstArrivedResolve!: () => void;
    const firstArrived = new Promise<void>((r) => {
      firstArrivedResolve = r;
    });
    let releaseFirstResolve!: () => void;
    const releaseFirst = new Promise<void>((r) => {
      releaseFirstResolve = r;
    });

    const server = http.createServer((req, res) => {
      fetchCount += 1;
      const mySeq = fetchCount;
      req.resume();
      req.on("end", async () => {
        if (mySeq === 1) {
          firstArrivedResolve();
          await releaseFirst;
        }
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            model: DEFAULT_MODEL_ALLOWLIST[0],
            choices: [{ message: { content: `clock-ok-${mySeq}` } }],
            usage: { prompt_tokens: 10, completion_tokens: 5, total_cost: 0.5 },
          }),
        );
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const addr = server.address();
    assert.ok(addr && typeof addr !== "string");

    const preload1 = path.join(tmpHome, "preload1.mjs");
    fs.writeFileSync(
      preload1,
      `const origFetch = globalThis.fetch;
globalThis.fetch = (_url, init) => origFetch("http://127.0.0.1:${addr.port}/", init);
`,
    );
    const preload2 = path.join(tmpHome, "preload2.mjs");
    fs.writeFileSync(
      preload2,
      `const origNow = Date.now;
Date.now = () => origNow() + 301_000;
const origFetch = globalThis.fetch;
globalThis.fetch = (_url, init) => origFetch("http://127.0.0.1:${addr.port}/", init);
`,
    );

    try {
      const sharedEnv = authorizedEnv({
        OPENROUTER_SPEND_CEILING_USD: "0.50",
        OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
      });
      const p1Promise = spawnCompiledMcpChild({
        distIndex,
        preloadPath: preload1,
        homeDir: tmpHome,
        env: sharedEnv,
        prompt: "Alive during +301s clock jump",
      });
      await firstArrived;

      const p2 = await spawnCompiledMcpChild({
        distIndex,
        preloadPath: preload2,
        homeDir: tmpHome,
        env: sharedEnv,
        prompt: "Second process at +301s",
      });
      assert.equal(p2.toolResult.isError, true, "process 2 at +301s must still be denied");
      assert.equal(JSON.parse(p2.toolResult.content[0].text).error, "spend_ceiling_exceeded");
      assert.equal(fetchCount, 1, "0 second fetches under +301s simulated clock advance");

      releaseFirstResolve();
      const p1 = await p1Promise;
      assert.equal(p1.toolResult.isError, undefined);
      assert.equal(JSON.parse(p1.toolResult.content[0].text).content, "clock-ok-1");
      assert.equal(fetchCount, 1);

      const finalState = JSON.parse(fs.readFileSync(stateFile, "utf8"));
      assert.equal(finalState.state_schema_version, STATE_SCHEMA_VERSION);
      assert.equal(finalState.cumulativeSpendUsd, 0.5);
      assert.deepEqual(finalState.pending_reservations, {});
    } finally {
      server.close();
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  }
});

// ---------------------------------------------------------------------------
// IF-R4-2: Corrupt / missing shared pending_reservations MUST fail closed
// ---------------------------------------------------------------------------

test("IF-R4-2: strict validation rejects missing, non-object, and malformed pending_reservations fail-closed", async () => {
  const now = 1_700_000_000_000;

  // Non-object / missing pending_reservations values
  for (const badMap of [undefined, null, "corrupt", 123, true, []]) {
    const res = validatePendingReservations(badMap);
    assert.equal(res.ok, false, `expected validation failure for ${JSON.stringify(badMap)}`);
    const ledger = newLedger();
    assert.throws(
      () => replacePendingReservations(ledger, badMap),
      StateCorruptPendingReservationsError,
    );
  }

  // Malformed entries inside pending_reservations
  const badEntries: Array<{ label: string; map: unknown }> = [
    { label: "non-object-entry", map: { r1: "bad" } },
    { label: "null-entry", map: { r1: null } },
    { label: "array-entry", map: { r1: [] } },
    { label: "missing-id", map: { r1: { amount_usd: 0.5, pid: process.pid, created_at_ms: now } } },
    { label: "mismatched-id", map: { r1: { id: "other", amount_usd: 0.5, pid: process.pid, created_at_ms: now } } },
    { label: "zero-amount", map: { r1: { id: "r1", amount_usd: 0, pid: process.pid, created_at_ms: now } } },
    { label: "negative-amount", map: { r1: { id: "r1", amount_usd: -0.5, pid: process.pid, created_at_ms: now } } },
    { label: "string-amount", map: { r1: { id: "r1", amount_usd: "0.5", pid: process.pid, created_at_ms: now } } },
    { label: "float-pid", map: { r1: { id: "r1", amount_usd: 0.5, pid: 12.5, created_at_ms: now } } },
    { label: "zero-pid", map: { r1: { id: "r1", amount_usd: 0.5, pid: 0, created_at_ms: now } } },
    { label: "unsafe-int-pid", map: { r1: { id: "r1", amount_usd: 0.5, pid: Number.MAX_SAFE_INTEGER + 2, created_at_ms: now } } },
    { label: "string-created-at", map: { r1: { id: "r1", amount_usd: 0.5, pid: process.pid, created_at_ms: "bad" } } },
    { label: "zero-created-at", map: { r1: { id: "r1", amount_usd: 0.5, pid: process.pid, created_at_ms: 0 } } },
    { label: "negative-created-at", map: { r1: { id: "r1", amount_usd: 0.5, pid: process.pid, created_at_ms: -1 } } },
    { label: "invalid-expires-at", map: { r1: { id: "r1", amount_usd: 0.5, pid: process.pid, created_at_ms: now, expires_at_ms: "bad" } } },
    { label: "prototype-key", map: JSON.parse('{"__proto__":{"id":"__proto__","amount_usd":0.5,"pid":1,"created_at_ms":1000}}') },
  ];
  for (const tc of badEntries) {
    const res = validatePendingReservations(tc.map);
    assert.equal(res.ok, false, `expected validation failure for ${tc.label}`);
  }

  // parsePersistedState rejects invalid JSON, stripped pending_reservations, bad version, bad spend
  for (const raw of [
    "{not-json",
    "null",
    "[]",
    JSON.stringify({ state_schema_version: 2, cumulativeSpendUsd: 0 }),
    JSON.stringify({ state_schema_version: 2, cumulativeSpendUsd: 0, pending_reservations: "bad" }),
    JSON.stringify({ state_schema_version: 1, cumulativeSpendUsd: 0, pending_reservations: {} }),
    JSON.stringify({ state_schema_version: 2, cumulativeSpendUsd: -1, pending_reservations: {} }),
  ]) {
    assert.throws(
      () => parsePersistedState(raw),
      StateCorruptPendingReservationsError,
      `expected parsePersistedState to fail closed for ${raw}`,
    );
  }

  // executeOpenRouterReview maps StateCorruptPendingReservationsError to fail-closed MCP error with 0 fetch
  const cfg = loadDispatchConfig({});
  let fetchCalls = 0;
  const resp = await executeOpenRouterReview({
    env: authorizedEnv(),
    config: cfg,
    input: { model_id: cfg.modelAllowlist[0], prompt: "Review", max_tokens: 64 },
    ledger: newLedger(),
    rateLimit: 20,
    withStateLock: async () => {
      throw new StateCorruptPendingReservationsError("corrupt reservation map");
    },
    tryAcquireRateToken: () => true,
    fetchImpl: async () => {
      fetchCalls += 1;
      throw new Error("fetchImpl must never run on corrupt reservation state");
    },
  });
  assert.equal(fetchCalls, 0);
  assert.equal(resp.isError, true);
  assert.equal(JSON.parse(resp.content[0].text).error, "state_corrupt_pending_reservations");
});

test("IF-R4-2 compiled MCP server stdio: all 3 corrupt state faults fail closed (0 second fetches, $0.50 spend, damaged state not wiped)", async () => {
  const thisDir = path.dirname(fileURLToPath(import.meta.url));
  const distIndex = path.join(thisDir, "dist", "index.js");
  assert.ok(fs.existsSync(distIndex), "dist/index.js must be built via pretest");

  // First confirm brand-new nonexistent ENOENT state initializes cleanly to state_schema_version: 2
  {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "or-r4-2-enoent-"));
    const stateFile = path.join(tmpHome, ".config", "interflux", "openrouter-state.json");
    const server = http.createServer((req, res) => {
      req.resume();
      req.on("end", () => {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            model: DEFAULT_MODEL_ALLOWLIST[0],
            choices: [{ message: { content: "fresh-ok" } }],
            usage: { prompt_tokens: 5, completion_tokens: 5, total_cost: 0.1 },
          }),
        );
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const addr = server.address();
    assert.ok(addr && typeof addr !== "string");
    const preloadPath = path.join(tmpHome, "preload.mjs");
    fs.writeFileSync(
      preloadPath,
      `const origFetch = globalThis.fetch;
globalThis.fetch = (_url, init) => origFetch("http://127.0.0.1:${addr.port}/", init);
`,
    );
    try {
      assert.equal(fs.existsSync(stateFile), false);
      const res = await spawnCompiledMcpChild({
        distIndex,
        preloadPath,
        homeDir: tmpHome,
        env: authorizedEnv({
          OPENROUTER_SPEND_CEILING_USD: "0.50",
          OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
        }),
        prompt: "Fresh ENOENT init",
      });
      assert.equal(res.toolResult.isError, undefined);
      const state = JSON.parse(fs.readFileSync(stateFile, "utf8"));
      assert.equal(state.state_schema_version, STATE_SCHEMA_VERSION);
      assert.equal(state.cumulativeSpendUsd, 0.1);
      assert.deepEqual(state.pending_reservations, {});
    } finally {
      server.close();
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  }

  // Now run all 3 Codex injected faults while a live Process 1 reservation is active in-flight.
  for (const fault of [
    "missing_pending_reservations",
    "string_pending_reservations",
    "invalid_created_at_ms",
  ] as const) {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), `or-r4-2-${fault}-`));
    const stateFile = path.join(tmpHome, ".config", "interflux", "openrouter-state.json");
    let fetchCount = 0;
    let firstArrivedResolve!: () => void;
    const firstArrived = new Promise<void>((r) => {
      firstArrivedResolve = r;
    });
    let releaseFirstResolve!: () => void;
    const releaseFirst = new Promise<void>((r) => {
      releaseFirstResolve = r;
    });

    const server = http.createServer((req, res) => {
      fetchCount += 1;
      const mySeq = fetchCount;
      req.resume();
      req.on("end", async () => {
        if (mySeq === 1) {
          firstArrivedResolve();
          await releaseFirst;
        }
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            model: DEFAULT_MODEL_ALLOWLIST[0],
            choices: [{ message: { content: `fault-p1-${mySeq}` } }],
            usage: { prompt_tokens: 10, completion_tokens: 5, total_cost: 0.5 },
          }),
        );
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const addr = server.address();
    assert.ok(addr && typeof addr !== "string");
    const preloadPath = path.join(tmpHome, "preload.mjs");
    fs.writeFileSync(
      preloadPath,
      `const origFetch = globalThis.fetch;
globalThis.fetch = (_url, init) => origFetch("http://127.0.0.1:${addr.port}/", init);
`,
    );

    try {
      const sharedEnv = authorizedEnv({
        OPENROUTER_SPEND_CEILING_USD: "0.50",
        OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
      });
      const p1Promise = spawnCompiledMcpChild({
        distIndex,
        preloadPath,
        homeDir: tmpHome,
        env: sharedEnv,
        prompt: `P1 live under ${fault}`,
      });
      await firstArrived;

      // Verify state_schema_version: 2 was stamped before injecting the fault.
      const liveState = JSON.parse(fs.readFileSync(stateFile, "utf8"));
      assert.equal(liveState.state_schema_version, STATE_SCHEMA_VERSION);
      const activeKeys = Object.keys(liveState.pending_reservations);
      assert.equal(activeKeys.length, 1);

      // Inject the exact Codex fault into the live shared state file.
      if (fault === "missing_pending_reservations") {
        delete liveState.pending_reservations;
      } else if (fault === "string_pending_reservations") {
        liveState.pending_reservations = "corrupt-not-a-map";
      } else {
        liveState.pending_reservations[activeKeys[0]].created_at_ms = "not-a-number";
      }
      const damagedRaw = JSON.stringify(liveState, null, 2);
      fs.writeFileSync(stateFile, damagedRaw);

      // Process 2 MUST fail closed with state_corrupt_pending_reservations,
      // execute 0 fetches, and NOT wipe/overwrite the damaged state file.
      const p2 = await spawnCompiledMcpChild({
        distIndex,
        preloadPath,
        homeDir: tmpHome,
        env: sharedEnv,
        prompt: `P2 under ${fault}`,
      });
      assert.equal(p2.toolResult.isError, true, `${fault}: P2 must fail closed`);
      assert.equal(
        JSON.parse(p2.toolResult.content[0].text).error,
        "state_corrupt_pending_reservations",
        `${fault}: expected state_corrupt_pending_reservations`,
      );
      assert.equal(fetchCount, 1, `${fault}: P2 must make 0 fetches`);
      assert.equal(
        fs.readFileSync(stateFile, "utf8"),
        damagedRaw,
        `${fault}: P2 must NOT wipe or overwrite damaged state file`,
      );

      // Release Process 1: total fetches stay 1, final spend is $0.50, and
      // damaged pending_reservations is still NOT silently wiped to `{}`.
      releaseFirstResolve();
      const p1 = await p1Promise;
      assert.equal(p1.toolResult.isError, undefined, `${fault}: P1 must complete cleanly`);
      assert.equal(fetchCount, 1, `${fault}: total fetches must remain strictly 1`);

      const afterP1 = JSON.parse(fs.readFileSync(stateFile, "utf8"));
      assert.equal(afterP1.cumulativeSpendUsd, 0.5, `${fault}: final spend must be $0.50`);
      if (fault === "missing_pending_reservations") {
        assert.equal(
          Object.prototype.hasOwnProperty.call(afterP1, "pending_reservations"),
          false,
          "missing pending_reservations must not be silently replaced with {}",
        );
      } else if (fault === "string_pending_reservations") {
        assert.equal(afterP1.pending_reservations, "corrupt-not-a-map");
      } else {
        assert.equal(
          afterP1.pending_reservations[activeKeys[0]].created_at_ms,
          "not-a-number",
        );
      }

      // A subsequent Process 3 STILL fails closed against the preserved damaged state.
      const p3 = await spawnCompiledMcpChild({
        distIndex,
        preloadPath,
        homeDir: tmpHome,
        env: sharedEnv,
        prompt: `P3 after P1 under ${fault}`,
      });
      assert.equal(p3.toolResult.isError, true);
      assert.equal(
        JSON.parse(p3.toolResult.content[0].text).error,
        "state_corrupt_pending_reservations",
      );
      assert.equal(fetchCount, 1, `${fault}: P3 must also make 0 fetches`);
    } finally {
      server.close();
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  }
});

// ---------------------------------------------------------------------------
// IF-R3-2: Linear-time secret redaction (zero catastrophic backtracking)
// ---------------------------------------------------------------------------

test("IF-R3-2: redactSecrets runs in bounded linear time (<10ms) on 24/100/5000 malformed Bearer spaces/%20 while preserving all redaction cases", () => {
  const activeKey = ["explicit+key", "secret=val", "9182736455"].join("/");
  const upperEnc = encodeURIComponent(activeKey);
  const lowerEnc = upperEnc.replace(/%[0-9A-F]{2}/g, (m) => m.toLowerCase());
  const mixedEnc = upperEnc.replace(/%2F/g, "%2f").replace(/%3D/g, "%3d");
  const doubleEnc = lowerEnc.replace(/%/g, "%25");

  // 1. Bounded linear runtime on adversarial inputs (previously exponential: 24 spaces -> >50ms).
  for (const n of [24, 100, 5_000]) {
    const adversarialCases = [
      "Bearer" + " ".repeat(n) + " ",
      "Bearer" + " ".repeat(n) + "\n",
      "Bearer" + "\n".repeat(n) + "\n",
      "Bearer" + "\r\n".repeat(n) + "\r\n",
      "Bearer" + "\u00a0".repeat(n) + "\u00a0",
      "Bearer" + "%20".repeat(n) + " ",
      "Bearer" + "%0a".repeat(n) + "%0d",
      "Bearer" + "%c2%a0".repeat(n) + " ",
      "Bearer" + " %20\n\r\t\u00a0%09%0a%0d%c2%a0".repeat(n) + "'",
      "Bearer" + " ".repeat(n) + "tok-sensitive-998877",
      "Bearer" + "\n".repeat(n) + "tok-sensitive-998877",
      "Bearer" + "\r\n".repeat(n) + "tok-sensitive-998877",
      "Bearer" + "\u00a0".repeat(n) + "tok-sensitive-998877",
      "Bearer" + "%20".repeat(n) + "tok-sensitive-998877",
      "Bearer" + " \n%20%0a%0d%c2%a0".repeat(n) + "tok-sensitive-998877",
      "sk-or-" + "-".repeat(n),
      "sk-or-" + ".".repeat(n),
      "sk-or-" + ".-_a".repeat(n),
    ];
    for (const input of adversarialCases) {
      const t0 = performance.now();
      const out = redactSecrets(input, activeKey);
      const elapsedMs = performance.now() - t0;
      assert.ok(
        elapsedMs < 10,
        `redactSecrets took ${elapsedMs.toFixed(2)}ms on input length ${input.length} (n=${n}), expected < 10ms`,
      );
      if (input.includes("tok-sensitive-998877")) {
        assert.equal(out, "Bearer [REDACTED]");
      } else if (input.startsWith("sk-or-")) {
        assert.equal(out, "[REDACTED]");
      } else {
        assert.equal(out, input);
      }
    }
  }

  // 2. All 5 key encoding cases + Bearer (space, multiline CR/LF, NBSP, %20/%09/%0a/%0d/%c2%a0) + flat sk-or-*.
  for (const variant of [activeKey, upperEnc, lowerEnc, mixedEnc, doubleEnc]) {
    const out = redactSecrets(`err=${variant}&ok=1`, activeKey);
    assert.ok(!out.includes(variant), `leaked key variant ${variant}`);
    assert.ok(out.includes("[REDACTED]"));
  }
  assert.equal(
    redactSecrets("Authorization: Bearer tok-abc-123, next=1", activeKey),
    "Authorization: Bearer [REDACTED], next=1",
  );
  assert.equal(
    redactSecrets("url=https://ex/p?h=Bearer%20tok-abc-123%20tail=1", activeKey),
    "url=https://ex/p?h=Bearer [REDACTED]%20tail=1",
  );
  assert.equal(
    redactSecrets("Bearer\r\n synthetic_value", activeKey),
    "Bearer [REDACTED]",
  );
  assert.equal(
    redactSecrets("Bearer\nsynthetic_value", activeKey),
    "Bearer [REDACTED]",
  );
  assert.equal(
    redactSecrets("Bearer\u00a0synthetic_value", activeKey),
    "Bearer [REDACTED]",
  );
  assert.equal(
    redactSecrets("Bearer%0d%0a%20synthetic_value", activeKey),
    "Bearer [REDACTED]",
  );
  assert.equal(
    redactSecrets("Bearer%0Asynthetic_value", activeKey),
    "Bearer [REDACTED]",
  );
  assert.equal(
    redactSecrets("Bearer%09synthetic_value", activeKey),
    "Bearer [REDACTED]",
  );
  assert.equal(
    redactSecrets("Bearer%c2%a0synthetic_value", activeKey),
    "Bearer [REDACTED]",
  );
  assert.equal(
    redactSecrets("Bearer%C2%A0synthetic_value", activeKey),
    "Bearer [REDACTED]",
  );
  assert.equal(
    redactSecrets("Bearer\nBearer synthetic_value", activeKey),
    "Bearer\nBearer [REDACTED]",
  );
  const multilineHeader = redactSecrets(
    "Bearer   \nAuthorization: Bearer tok-next-line",
    activeKey,
  );
  assert.ok(!multilineHeader.includes("tok-next-line"));
  assert.equal(multilineHeader, "Bearer [REDACTED] Bearer [REDACTED]");
  assert.equal(
    redactSecrets(`leaked ${SYNTHETIC_SK_KEY} done`, activeKey),
    "leaked [REDACTED] done",
  );

  // IF-R5-2: dotted, %3d-prefixed, and short (4+ char) sk-or-* tokens redact cleanly in O(N).
  const dottedSk = ["sk", "or", "v1", "foo.bar.baz123"].join("-");
  const pct3dSk = ["sk", "or", "v1", "abcd1234"].join("-");
  const shortSk = ["sk", "or", "test"].join("-");
  assert.equal(
    redactSecrets(`err: ${dottedSk} done`, activeKey),
    "err: [REDACTED] done",
  );
  assert.equal(
    redactSecrets(`url=https://ex/?key%3d${pct3dSk}&ok=1`, activeKey),
    "url=https://ex/?key%3d[REDACTED]&ok=1",
  );
  assert.equal(
    redactSecrets(`token=${shortSk} end`, activeKey),
    "token=[REDACTED] end",
  );
  assert.equal(
    redactSecrets(`upper=${shortSk.toUpperCase()} end`, activeKey),
    "upper=[REDACTED] end",
  );
});

// ---------------------------------------------------------------------------
// IF-R4-3 / IF-R5-2 compiled MCP server stdio: Bearer + sk-or-* redaction on HTTP 401
// ---------------------------------------------------------------------------

test("IF-R4-3 compiled MCP server stdio: HTTP 401 reflecting CRLF/LF/NBSP/percent-encoded Bearer never leaks", () => {
  const token = "synthetic_value_9182736455";
  const cases: Array<{ label: string; headerPayload: string }> = [
    { label: "CRLF+space", headerPayload: `Bearer\\r\\n ${token}` },
    { label: "LF", headerPayload: `Bearer\\n${token}` },
    { label: "NBSP", headerPayload: `Bearer\\u00a0${token}` },
    { label: "percent-CRLF-NBSP", headerPayload: `Bearer%0d%0a%c2%a0${token}` },
  ];

  for (const tc of cases) {
    const preload401 = `
import * as fs from "node:fs";
globalThis.fetch = async () => {
  const f = process.env.TEST_FETCH_COUNT_FILE;
  fs.writeFileSync(f, String(Number(fs.readFileSync(f, "utf8")) + 1));
  return new Response(
    "Upstream auth error: ${tc.headerPayload}",
    { status: 401, headers: { "Content-Type": "text/plain" } },
  );
};
`;
    const res = runCompiledMcpToolCall({
      env: authorizedEnv({ OPENROUTER_SPEND_CEILING_USD: "1.00" }),
      preloadSource: preload401,
    });
    assert.equal(res.fetchCalls, 1, `${tc.label}: expected 1 mocked 401 fetch`);
    assert.equal(res.toolResult.isError, true, `${tc.label}: expected MCP error`);
    assert.ok(!res.stdout.includes(token), `${tc.label}: stdout leaked Bearer token`);
    assert.ok(!res.stderr.includes(token), `${tc.label}: stderr leaked Bearer token`);
    assert.ok(
      res.toolResult.content[0].text.includes("Bearer [REDACTED]"),
      `${tc.label}: expected Bearer [REDACTED] in MCP output`,
    );
  }
});

test("IF-R5-2 compiled MCP server stdio: HTTP 401 reflecting dotted, %3d-prefixed, and short sk-or-* tokens never leaks", () => {
  const dottedSk = ["sk", "or", "v1", "foo.bar.baz123"].join("-");
  const pct3dSk = ["sk", "or", "v1", "abcd1234"].join("-");
  const shortSk = ["sk", "or", "test"].join("-");
  const cases: Array<{ label: string; body: string; forbidden: string[] }> = [
    {
      label: "dotted-sk-or",
      body: `Upstream auth error: ${dottedSk} rejected`,
      forbidden: [dottedSk, "foo.bar.baz123", "bar.baz123"],
    },
    {
      label: "percent3d-sk-or",
      body: `Upstream auth error: url=https://ex/?key%3d${pct3dSk}&ok=1`,
      forbidden: [pct3dSk, "abcd1234"],
    },
    {
      label: "short-sk-or",
      body: `Upstream auth error: token=${shortSk} invalid`,
      forbidden: [shortSk],
    },
  ];

  for (const tc of cases) {
    const preload401 = `
import * as fs from "node:fs";
globalThis.fetch = async () => {
  const f = process.env.TEST_FETCH_COUNT_FILE;
  fs.writeFileSync(f, String(Number(fs.readFileSync(f, "utf8")) + 1));
  return new Response(
    ${JSON.stringify(tc.body)},
    { status: 401, headers: { "Content-Type": "text/plain" } },
  );
};
`;
    const res = runCompiledMcpToolCall({
      env: authorizedEnv({ OPENROUTER_SPEND_CEILING_USD: "1.00" }),
      preloadSource: preload401,
    });
    assert.equal(res.fetchCalls, 1, `${tc.label}: expected 1 mocked 401 fetch`);
    assert.equal(res.toolResult.isError, true, `${tc.label}: expected MCP error`);
    for (const secret of tc.forbidden) {
      assert.ok(!res.stdout.includes(secret), `${tc.label}: stdout leaked ${secret}`);
      assert.ok(!res.stderr.includes(secret), `${tc.label}: stderr leaked ${secret}`);
    }
    assert.ok(
      res.toolResult.content[0].text.includes("[REDACTED]"),
      `${tc.label}: expected [REDACTED] in MCP output`,
    );
  }
});

// ---------------------------------------------------------------------------
// IF-R5-1: POSIX-atomic lockfile publication, fail-closed reclamation & release
// ---------------------------------------------------------------------------

test("IF-R5-1: atomic linkSync lockfile publishes non-empty JSON immediately, fails closed on empty/unreadable/live/EPERM under +301s skew, reclaims ESRCH safely, and guards foreign nonce on release", async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "or-r5-1-unit-"));
  const lockPath = path.join(tmpDir, "openrouter-state.json.lock");
  const deadPid = getVerifiedDeadPid();

  try {
    // 1. Atomic linkSync acquisition immediately publishes non-empty JSON with mode 0600,
    // leaves zero .tmp.* files, and releases cleanly (idempotently).
    const release1 = await acquireFileLock(lockPath, {
      waitMs: 200,
      pollMs: 10,
      nonceFactory: () => "nonce-owner-1",
    });
    const st = fs.lstatSync(lockPath);
    assert.equal(st.isFile(), true);
    assert.ok(st.size > 0, "published lockfile must never be empty");
    assert.equal(st.mode & 0o777, 0o600, "lockfile mode must be 0600");
    const parsed = parseLockMetadata(fs.readFileSync(lockPath, "utf8"));
    assert.ok(parsed);
    assert.equal(parsed.pid, process.pid);
    assert.equal(parsed.nonce, "nonce-owner-1");
    assert.ok(parsed.created_at_ms > 0);
    assert.deepEqual(
      fs.readdirSync(tmpDir),
      ["openrouter-state.json.lock"],
      "no stray .tmp.* files may remain after linkSync publication",
    );
    await release1();
    await release1(); // idempotent
    assert.equal(fs.existsSync(lockPath), false);

    // 2. Empty (0-byte), malformed, and unreadable (0o000) lockfiles NEVER get reclaimed
    // even under +301s clock skew and -400s backdated mtime.
    const pastSec = Math.floor((Date.now() - 400_000) / 1000);
    const isRootUser = typeof process.geteuid === "function" && process.geteuid() === 0;
    const badLockKinds: Array<"empty" | "malformed" | "unreadable"> = isRootUser
      ? ["empty", "malformed"]
      : ["empty", "malformed", "unreadable"];
    for (const kind of badLockKinds) {
      if (kind === "empty") {
        fs.writeFileSync(lockPath, "");
      } else if (kind === "malformed") {
        fs.writeFileSync(lockPath, `${deadPid}\n12345\n`);
      } else {
        fs.writeFileSync(
          lockPath,
          JSON.stringify({ pid: deadPid, nonce: "unreadable-dead", created_at_ms: Date.now() }),
          { mode: 0o000 },
        );
      }
      fs.utimesSync(lockPath, pastSec, pastSec);
      const beforeIno = fs.lstatSync(lockPath).ino;

      await assert.rejects(
        () =>
          acquireFileLock(lockPath, {
            waitMs: 120,
            pollMs: 15,
            nowMs: () => Date.now() + 301_000,
          }),
        /lock wait exceeded/,
        `${kind} lockfile must fail closed rather than being broken`,
      );
      const afterSt = fs.lstatSync(lockPath);
      assert.equal(afterSt.ino, beforeIno, `${kind} lockfile inode must remain untouched`);
      if (kind === "unreadable") fs.chmodSync(lockPath, 0o600);
      fs.unlinkSync(lockPath);
    }

    // 3. Live PID and EPERM/EACCES lockfiles are NEVER stolen even at +301s clock skew
    // and -400s backdated mtime.
    for (const mode of ["live-pid", "eperm"] as const) {
      const payload = JSON.stringify({
        pid: mode === "live-pid" ? process.pid : 424242,
        nonce: `hold-${mode}`,
        created_at_ms: Date.now() - 400_000,
      });
      fs.writeFileSync(lockPath, payload, { mode: 0o600 });
      fs.utimesSync(lockPath, pastSec, pastSec);
      const beforeIno = fs.lstatSync(lockPath).ino;

      const origKill = process.kill;
      if (mode === "eperm") {
        (process as { kill: typeof process.kill }).kill = ((
          _pid: number,
          _sig?: string | number,
        ) => {
          const e = new Error("EPERM") as NodeJS.ErrnoException;
          e.code = "EPERM";
          throw e;
        }) as typeof process.kill;
      }
      try {
        await assert.rejects(
          () =>
            acquireFileLock(lockPath, {
              waitMs: 120,
              pollMs: 15,
              nowMs: () => Date.now() + 301_000,
            }),
          /lock wait exceeded/,
          `${mode} lockfile must NEVER be broken`,
        );
      } finally {
        (process as { kill: typeof process.kill }).kill = origKill;
      }
      assert.equal(fs.lstatSync(lockPath).ino, beforeIno);
      assert.equal(fs.readFileSync(lockPath, "utf8"), payload);
      fs.unlinkSync(lockPath);
    }

    // 4. Dead-PID (ESRCH) lockfile is safely reclaimed under two simultaneous waiters
    // (preserving strict mutual exclusion: maxConcurrent === 1) AND even when a previous
    // reclaimer died leaving a dead-PID `.reclaim` guard behind.
    fs.writeFileSync(
      lockPath,
      JSON.stringify({ pid: deadPid, nonce: "dead-lock-1", created_at_ms: Date.now() }),
      { mode: 0o600 },
    );
    fs.writeFileSync(
      `${lockPath}.reclaim`,
      JSON.stringify({ pid: deadPid, nonce: "dead-reclaim-1", created_at_ms: Date.now() }),
      { mode: 0o600 },
    );

    let inCritical = 0;
    let maxConcurrent = 0;
    let completed = 0;
    const worker = async (label: string) => {
      const release = await acquireFileLock(lockPath, {
        waitMs: 3_000,
        pollMs: 10,
        nonceFactory: () => `${label}-${Math.random().toString(16).slice(2)}`,
      });
      try {
        inCritical += 1;
        maxConcurrent = Math.max(maxConcurrent, inCritical);
        const cur = readLockMetadata(lockPath);
        assert.equal(cur.status, "valid");
        assert.equal(cur.meta.pid, process.pid);
        await new Promise((r) => setTimeout(r, 40));
        completed += 1;
      } finally {
        inCritical -= 1;
        await release();
      }
    };

    await Promise.all([worker("w1"), worker("w2"), worker("w3"), worker("w4")]);
    assert.equal(completed, 4, "all 4 waiters must complete cleanly after dead-PID reclaim");
    assert.equal(maxConcurrent, 1, "mutual exclusion must hold strictly across concurrent reclaimers");
    assert.deepEqual(fs.readdirSync(tmpDir), [], "no lock/reclaim/tmp files may remain");

    // 5. Safe lock release: NEVER unlinks a lockfile bearing a foreign nonce.
    const releaseA = await acquireFileLock(lockPath, {
      waitMs: 200,
      pollMs: 10,
      nonceFactory: () => "nonce-holder-A",
    });
    const foreignPayload = JSON.stringify({
      pid: process.pid,
      nonce: "nonce-holder-B",
      created_at_ms: Date.now(),
    });
    fs.writeFileSync(lockPath, foreignPayload, { mode: 0o600 });
    assert.equal(
      releaseLockByNonce(lockPath, process.pid, "nonce-holder-A"),
      false,
      "releaseLockByNonce must refuse foreign nonce",
    );
    await releaseA();
    assert.equal(fs.existsSync(lockPath), true, "foreign lockfile must NOT be unlinked");
    assert.equal(fs.readFileSync(lockPath, "utf8"), foreignPayload);
    assert.equal(
      releaseLockByNonce(lockPath, process.pid, "nonce-holder-B"),
      true,
      "releaseLockByNonce must unlink matching owner+nonce",
    );
    assert.equal(fs.existsSync(lockPath), false);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("IF-R5-1 compiled MCP server stdio: empty/unreadable/live lockfile under +301s skew fails closed (0 fetches) and dead-PID lockfile recovers safely across 2 concurrent processes", async () => {
  const thisDir = path.dirname(fileURLToPath(import.meta.url));
  const distIndex = path.join(thisDir, "dist", "index.js");
  assert.ok(fs.existsSync(distIndex), "dist/index.js must be built via pretest");
  const deadPid = getVerifiedDeadPid();

  // Part A: Pre-existing 0-byte empty, unreadable (0o000), AND live-PID lockfiles under
  // +301s clock skew + -400s backdated mtime -> Process 2 MUST NEVER break lockfile and
  // MUST execute 0 fetches (tested both at startup and mid-session on tools/call)!
  const isRoot = typeof process.geteuid === "function" && process.geteuid() === 0;
  const partAKinds: Array<"empty-0-byte" | "unreadable-0000" | "live-pid" | "empty-at-tool-call"> =
    isRoot
      ? ["empty-0-byte", "live-pid", "empty-at-tool-call"]
      : ["empty-0-byte", "unreadable-0000", "live-pid", "empty-at-tool-call"];
  for (const kind of partAKinds) {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), `or-r5-1-stdio-${kind}-`));
    const stateDir = path.join(tmpHome, ".config", "interflux");
    const stateFile = path.join(stateDir, "openrouter-state.json");
    const lockFile = `${stateFile}.lock`;
    fs.mkdirSync(stateDir, { recursive: true });

    let fetchCount = 0;
    const server = http.createServer((req, res) => {
      fetchCount += 1;
      req.resume();
      req.on("end", () => {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            model: DEFAULT_MODEL_ALLOWLIST[0],
            choices: [{ message: { content: "should-not-run" } }],
            usage: { prompt_tokens: 5, completion_tokens: 5, total_cost: 0.5 },
          }),
        );
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const addr = server.address();
    assert.ok(addr && typeof addr !== "string");

    const preloadSkew = path.join(tmpHome, "preload-skew.mjs");
    fs.writeFileSync(
      preloadSkew,
      `const origNow = Date.now;
Date.now = () => origNow() + 301_000;
const origFetch = globalThis.fetch;
globalThis.fetch = (_url, init) => origFetch("http://127.0.0.1:${addr.port}/", init);
`,
    );

    try {
      const pastSec = Math.floor((Date.now() - 400_000) / 1000);
      const lockPayload =
        kind === "empty-0-byte" || kind === "empty-at-tool-call"
          ? ""
          : kind === "unreadable-0000"
            ? JSON.stringify({
                pid: deadPid,
                nonce: "unreadable-stdio-nonce",
                created_at_ms: Date.now() - 400_000,
              })
            : JSON.stringify({
                pid: process.pid,
                nonce: "live-stdio-nonce",
                created_at_ms: Date.now() - 400_000,
              });

      if (kind === "empty-at-tool-call") {
        // Let Process 2 finish startup & MCP initialize cleanly FIRST, then place a 0-byte
        // lockfile with -400s mtime before sending tools/call under +301s clock skew.
        const child = spawn(
          process.execPath,
          ["--import", preloadSkew, distIndex],
          {
            env: {
              PATH: process.env.PATH,
              HOME: tmpHome,
              ...authorizedEnv({
                OPENROUTER_SPEND_CEILING_USD: "0.50",
                OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
                OPENROUTER_LOCK_WAIT_MS: "350",
              }),
            },
            stdio: ["pipe", "pipe", "pipe"],
          },
        );
        let stdout = "";
        let stderr = "";
        let initResolve!: () => void;
        const initDone = new Promise<void>((r) => (initResolve = r));
        child.stdout.on("data", (d: Buffer) => {
          stdout += d.toString("utf8");
          if (stdout.includes('"id":1')) initResolve();
        });
        child.stderr.on("data", (d: Buffer) => (stderr += d.toString("utf8")));
        child.stdin.write(
          [
            JSON.stringify({
              jsonrpc: "2.0",
              id: 1,
              method: "initialize",
              params: {
                protocolVersion: "2024-11-05",
                capabilities: {},
                clientInfo: { name: "r5-1-test", version: "1.0.0" },
              },
            }),
            JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }),
          ].join("\n") + "\n",
        );
        await initDone;

        fs.writeFileSync(lockFile, "", { mode: 0o600 });
        fs.utimesSync(lockFile, pastSec, pastSec);
        const beforeIno = fs.lstatSync(lockFile).ino;

        const closed = new Promise<number | null>((resolve, reject) => {
          child.on("error", reject);
          child.on("close", resolve);
        });
        child.stdin.end(
          JSON.stringify({
            jsonrpc: "2.0",
            id: 2,
            method: "tools/call",
            params: {
              name: "review_with_model",
              arguments: {
                model_id: DEFAULT_MODEL_ALLOWLIST[0],
                prompt: "Must fail closed on 0-byte lock at tool call",
                max_tokens: 64,
              },
            },
          }) + "\n",
        );
        await closed;

        const msgs = stdout
          .split(/\r?\n/)
          .map((l) => l.trim())
          .filter(Boolean)
          .map((l) => JSON.parse(l));
        const callMsg = msgs.find((m) => m.id === 2);
        assert.ok(callMsg, `expected JSON-RPC response for id=2 (stderr=${stderr})`);
        const isFailedClosed =
          Boolean(callMsg.error) || Boolean(callMsg.result?.isError);
        assert.equal(isFailedClosed, true, "tools/call must fail closed on 0-byte lockfile");
        assert.match(JSON.stringify(callMsg), /lock wait exceeded/);
        assert.equal(fetchCount, 0, "empty-at-tool-call: must execute strictly 0 fetches");
        assert.equal(fs.existsSync(lockFile), true, "empty-at-tool-call: lockfile must NOT be broken");
        assert.equal(fs.lstatSync(lockFile).ino, beforeIno);
        assert.equal(fs.readFileSync(lockFile, "utf8"), "");
        continue;
      }

      fs.writeFileSync(lockFile, lockPayload, {
        mode: kind === "unreadable-0000" ? 0o000 : 0o600,
      });
      fs.utimesSync(lockFile, pastSec, pastSec);
      const beforeIno = fs.lstatSync(lockFile).ino;

      const childOutcome = await new Promise<{
        status: number | null;
        stdout: string;
        stderr: string;
      }>((resolve, reject) => {
        const child = spawn(
          process.execPath,
          ["--import", preloadSkew, distIndex],
          {
            env: {
              PATH: process.env.PATH,
              HOME: tmpHome,
              ...authorizedEnv({
                OPENROUTER_SPEND_CEILING_USD: "0.50",
                OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
                OPENROUTER_LOCK_WAIT_MS: "350",
              }),
            },
            stdio: ["pipe", "pipe", "pipe"],
          },
        );
        let stdout = "";
        let stderr = "";
        child.stdout.on("data", (d: Buffer) => (stdout += d.toString("utf8")));
        child.stderr.on("data", (d: Buffer) => (stderr += d.toString("utf8")));
        child.on("error", reject);
        child.stdin.end(
          [
            JSON.stringify({
              jsonrpc: "2.0",
              id: 1,
              method: "initialize",
              params: {
                protocolVersion: "2024-11-05",
                capabilities: {},
                clientInfo: { name: "r5-1-test", version: "1.0.0" },
              },
            }),
            JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }),
            JSON.stringify({
              jsonrpc: "2.0",
              id: 2,
              method: "tools/call",
              params: {
                name: "review_with_model",
                arguments: {
                  model_id: DEFAULT_MODEL_ALLOWLIST[0],
                  prompt: `Must fail closed on ${kind}`,
                  max_tokens: 64,
                },
              },
            }),
          ].join("\n") + "\n",
        );
        child.on("close", (status) => resolve({ status, stdout, stderr }));
      });

      assert.notEqual(childOutcome.status, 0, `${kind}: child must fail closed on lock timeout`);
      assert.match(childOutcome.stderr, /lock wait exceeded/);
      assert.equal(fetchCount, 0, `${kind}: must execute strictly 0 fetches`);
      assert.equal(fs.existsSync(lockFile), true, `${kind}: lockfile must NOT be broken/unlinked`);
      assert.equal(fs.lstatSync(lockFile).ino, beforeIno, `${kind}: lockfile inode must be unchanged`);
      if (kind === "unreadable-0000") fs.chmodSync(lockFile, 0o600);
      assert.equal(fs.readFileSync(lockFile, "utf8"), lockPayload, `${kind}: lockfile contents must be untouched`);
    } finally {
      if (fs.existsSync(lockFile)) {
        try {
          fs.chmodSync(lockFile, 0o600);
        } catch {
          // ignore
        }
      }
      server.close();
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  }

  // Part B: 2 simultaneous compiled MCP server processes (one with +301s clock skew)
  // contend over a dead-PID (ESRCH) lockfile under a $0.50 ceiling -> dead lock is safely
  // reclaimed, strictly 1 process succeeds, 1 is rejected (spend_ceiling_exceeded),
  // 1 total fetch, $0.50 final spend, {} pending, and zero stray lock/reclaim/tmp files.
  {
    const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "or-r5-1-stdio-dead-race-"));
    const stateDir = path.join(tmpHome, ".config", "interflux");
    const stateFile = path.join(stateDir, "openrouter-state.json");
    const lockFile = `${stateFile}.lock`;
    fs.mkdirSync(stateDir, { recursive: true });
    fs.writeFileSync(
      lockFile,
      JSON.stringify({
        pid: deadPid,
        nonce: "dead-stdio-lock",
        created_at_ms: Date.now() - 10_000,
      }),
      { mode: 0o600 },
    );

    let fetchCount = 0;
    const server = http.createServer((req, res) => {
      fetchCount += 1;
      const mySeq = fetchCount;
      req.resume();
      req.on("end", () => {
        setTimeout(() => {
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(
            JSON.stringify({
              model: DEFAULT_MODEL_ALLOWLIST[0],
              choices: [{ message: { content: `dead-reclaim-ok-${mySeq}` } }],
              usage: { prompt_tokens: 10, completion_tokens: 5, total_cost: 0.5 },
            }),
          );
        }, 250);
      });
    });
    await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
    const addr = server.address();
    assert.ok(addr && typeof addr !== "string");

    const preloadNormal = path.join(tmpHome, "preload-normal.mjs");
    fs.writeFileSync(
      preloadNormal,
      `const origFetch = globalThis.fetch;
globalThis.fetch = (_url, init) => origFetch("http://127.0.0.1:${addr.port}/", init);
`,
    );
    const preloadSkew = path.join(tmpHome, "preload-skew.mjs");
    fs.writeFileSync(
      preloadSkew,
      `const origNow = Date.now;
Date.now = () => origNow() + 301_000;
const origFetch = globalThis.fetch;
globalThis.fetch = (_url, init) => origFetch("http://127.0.0.1:${addr.port}/", init);
`,
    );

    try {
      const sharedEnv = authorizedEnv({
        OPENROUTER_SPEND_CEILING_USD: "0.50",
        OPENROUTER_ESTIMATED_CALL_COST_USD: "0.50",
      });
      const [r1, r2] = await Promise.all([
        spawnCompiledMcpChild({
          distIndex,
          preloadPath: preloadNormal,
          homeDir: tmpHome,
          env: sharedEnv,
          prompt: "Dead-lock race A",
        }),
        spawnCompiledMcpChild({
          distIndex,
          preloadPath: preloadSkew,
          homeDir: tmpHome,
          env: sharedEnv,
          prompt: "Dead-lock race B (+301s)",
        }),
      ]);

      const successes = [r1, r2].filter((r) => !r.toolResult.isError);
      const spendRejects = [r1, r2].filter(
        (r) =>
          r.toolResult.isError &&
          JSON.parse(r.toolResult.content[0].text).error === "spend_ceiling_exceeded",
      );
      assert.equal(successes.length, 1, "exactly 1 process must win after dead-lock reclaim");
      assert.equal(spendRejects.length, 1, "exactly 1 process must hit spend_ceiling_exceeded");
      assert.equal(fetchCount, 1, "total fetches must be strictly 1");

      const finalState = JSON.parse(fs.readFileSync(stateFile, "utf8"));
      assert.equal(finalState.state_schema_version, STATE_SCHEMA_VERSION);
      assert.equal(finalState.cumulativeSpendUsd, 0.5);
      assert.deepEqual(finalState.pending_reservations, {});
      assert.deepEqual(
        fs.readdirSync(stateDir),
        ["openrouter-state.json"],
        "no stray lock, reclaim, or tmp files may remain in stateDir",
      );
    } finally {
      server.close();
      fs.rmSync(tmpHome, { recursive: true, force: true });
    }
  }
});
