import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import * as fs from "node:fs/promises";
import * as path from "node:path";
import * as os from "node:os";
import {
  STATE_SCHEMA_VERSION,
  StateCorruptPendingReservationsError,
  acquireFileLock,
  buildInputSchema,
  executeOpenRouterReview,
  loadDispatchConfig,
  mergeCommittedMonotonic,
  newLedger,
  parsePersistedState,
  prunePendingReservations,
  replacePendingReservations,
  resolvePaidDispatchAuth,
  type DispatchInput,
  type PersistedState,
  type StateLockMode,
} from "./dispatch-core.js";

// Hard Invariant #1 (Layer 2 — process startup): refuse startup BEFORE touching
// state files, registering MCP tools, or opening any transport unless
// OPENROUTER_ALLOW_PAID_DISPATCH=1, a finite positive OPENROUTER_SPEND_CEILING_USD,
// and an explicit printable-ASCII non-placeholder OPENROUTER_API_KEY are all set.
const startupAuth = resolvePaidDispatchAuth(process.env);
if (!startupAuth.ok) {
  console.error(
    `openrouter-dispatch MCP disabled (${startupAuth.error}/${startupAuth.code}): ${startupAuth.reason}`,
  );
  console.error(
    "Set OPENROUTER_ALLOW_PAID_DISPATCH=1, a finite positive OPENROUTER_SPEND_CEILING_USD, and an explicit valid OPENROUTER_API_KEY to enable cross-model review dispatch.",
  );
  // Exit 78 (EX_CONFIG) signals a config problem to Claude Code rather than clean shutdown.
  process.exit(78);
}

const RATE_LIMIT = parseInt(process.env.OPENROUTER_RATE_LIMIT || "20", 10);

const config = loadDispatchConfig();

// Rate-limit + spend state is persisted so concurrent MCP instances share one
// budget. Without persistence each session saw the full RATE_LIMIT and
// spend ceiling independently — at scale the ceiling became effectively
// unbounded (blueprint §8 risk 4, phase2.3 A-P1-5).
const STATE_DIR = path.join(os.homedir(), ".config", "interflux");
const STATE_FILE = path.join(STATE_DIR, "openrouter-state.json");
const LOCK_FILE = `${STATE_FILE}.lock`;
const parsedLockWaitMs = Number.parseInt(
  process.env.OPENROUTER_LOCK_WAIT_MS ?? "",
  10,
);
const LOCK_WAIT_MS =
  Number.isFinite(parsedLockWaitMs) && parsedLockWaitMs > 0
    ? Math.min(parsedLockWaitMs, 300_000)
    : 30_000;
const LOCK_POLL_MS = 25;

const refillRate = RATE_LIMIT / 60000; // tokens per ms
let tokenBucket = RATE_LIMIT;
let lastRefill = Date.now();

// Spend is tracked as a committed/reserved ledger (see dispatch-core.ts). Both
// committedSpendUsd and active pending_reservations are persisted inside the
// shared locked state file so concurrent MCP processes enforce one spend ceiling.
const ledger = newLedger();

async function acquireLock(): Promise<() => Promise<void>> {
  return acquireFileLock(LOCK_FILE, {
    waitMs: LOCK_WAIT_MS,
    pollMs: LOCK_POLL_MS,
  });
}

async function loadState(): Promise<void> {
  let raw: string;
  try {
    raw = await fs.readFile(STATE_FILE, "utf8");
  } catch (err: unknown) {
    const code = (err as NodeJS.ErrnoException | undefined)?.code;
    if (code === "ENOENT") {
      // Brand-new nonexistent state file: cleanly initialize v2 defaults and
      // prune any dead local entries.
      prunePendingReservations(ledger);
      return;
    }
    throw new StateCorruptPendingReservationsError(
      `Failed to read persisted state file (${code ?? "unknown error"}); failing closed without overwriting damaged state.`,
    );
  }

  const parsed = parsePersistedState(raw);
  if (parsed.tokenBucket !== undefined) {
    tokenBucket = Math.min(RATE_LIMIT, parsed.tokenBucket);
  }
  if (parsed.lastRefill !== undefined) {
    lastRefill = parsed.lastRefill;
  }
  // Monotonic merge: a same-user local process (or a rolled-back state file)
  // cannot lower the committed ledger to reclaim budget.
  mergeCommittedMonotonic(ledger, parsed.cumulativeSpendUsd);
  replacePendingReservations(ledger, parsed.pending_reservations);
  prunePendingReservations(ledger);
}

async function saveState(): Promise<void> {
  prunePendingReservations(ledger);
  const payload: PersistedState = {
    state_schema_version: STATE_SCHEMA_VERSION,
    tokenBucket,
    lastRefill,
    cumulativeSpendUsd: ledger.committedSpendUsd,
    pending_reservations: { ...ledger.pendingReservations },
    updatedAt: new Date().toISOString(),
  };
  const tmp = `${STATE_FILE}.tmp.${process.pid}.${Date.now()}`;
  await fs.writeFile(tmp, JSON.stringify(payload, null, 2), { mode: 0o600 });
  await fs.rename(tmp, STATE_FILE);
}

async function withStateLock<T>(
  fn: () => Promise<T> | T,
  options?: { mode?: StateLockMode },
): Promise<T> {
  await fs.mkdir(STATE_DIR, { recursive: true, mode: 0o700 });
  const release = await acquireLock();
  try {
    if (options?.mode !== "reconcile") {
      await loadState();
      const out = await fn();
      await saveState();
      return out;
    }

    // Reconcile mode (finally block of an already-admitted call):
    // If disk state is valid, run the normal load -> reconcile -> save path.
    // If disk state was damaged externally while this request was in flight,
    // NEVER silently wipe or normalize `pending_reservations` to `{}`: preserve
    // the damaged `pending_reservations` field (or its absence) verbatim while
    // monotonically recording any actual committed spend increase.
    let rawBefore: string | undefined;
    let diskCorrupt = false;
    try {
      await loadState();
    } catch (err: unknown) {
      if (!(err instanceof StateCorruptPendingReservationsError)) {
        throw err;
      }
      diskCorrupt = true;
      try {
        rawBefore = await fs.readFile(STATE_FILE, "utf8");
      } catch {
        rawBefore = undefined;
      }
    }

    let preservedObj: Record<string, unknown> | undefined;
    if (diskCorrupt && rawBefore !== undefined) {
      try {
        const parsed = JSON.parse(rawBefore) as unknown;
        if (
          parsed !== null &&
          typeof parsed === "object" &&
          !Array.isArray(parsed) &&
          typeof (parsed as Record<string, unknown>).cumulativeSpendUsd ===
            "number" &&
          Number.isFinite(
            (parsed as Record<string, unknown>).cumulativeSpendUsd,
          ) &&
          ((parsed as Record<string, unknown>).cumulativeSpendUsd as number) >=
            0
        ) {
          preservedObj = parsed as Record<string, unknown>;
          mergeCommittedMonotonic(
            ledger,
            preservedObj.cumulativeSpendUsd as number,
          );
        }
      } catch {
        preservedObj = undefined;
      }
    }

    const committedBefore = ledger.committedSpendUsd;
    const out = await fn();

    if (!diskCorrupt) {
      await saveState();
      return out;
    }

    if (preservedObj && ledger.committedSpendUsd > committedBefore) {
      const mergedSpend = Math.max(
        preservedObj.cumulativeSpendUsd as number,
        ledger.committedSpendUsd,
      );
      if (mergedSpend > (preservedObj.cumulativeSpendUsd as number)) {
        preservedObj.cumulativeSpendUsd = mergedSpend;
        preservedObj.updatedAt = new Date().toISOString();
        const tmp = `${STATE_FILE}.tmp.${process.pid}.${Date.now()}`;
        await fs.writeFile(tmp, JSON.stringify(preservedObj, null, 2), {
          mode: 0o600,
        });
        await fs.rename(tmp, STATE_FILE);
      }
    }
    return out;
  } finally {
    await release();
  }
}

function tryAcquireInMemory(): boolean {
  const now = Date.now();
  const elapsed = now - lastRefill;
  tokenBucket = Math.min(RATE_LIMIT, tokenBucket + elapsed * refillRate);
  lastRefill = now;
  if (tokenBucket >= 1) {
    tokenBucket -= 1;
    return true;
  }
  return false;
}

// Prime from disk on startup so a restart inherits the ongoing budget.
// If an existing state file is corrupt, preserve it untouched (do NOT wipe or
// crash on startup) so paid admissions fail closed with
// `state_corrupt_pending_reservations`.
try {
  await withStateLock(async () => {});
} catch (err: unknown) {
  if (err instanceof StateCorruptPendingReservationsError) {
    console.error(`openrouter-state: ${err.message}`);
  } else {
    throw err;
  }
}

const server = new McpServer({
  name: "openrouter-dispatch",
  version: "0.1.0",
});

server.tool(
  "review_with_model",
  "Dispatch a review prompt to a model via OpenRouter",
  buildInputSchema(config),
  async (input: DispatchInput) =>
    executeOpenRouterReview({
      getEnv: () => process.env,
      config,
      input,
      ledger,
      rateLimit: RATE_LIMIT,
      withStateLock,
      tryAcquireRateToken: tryAcquireInMemory,
      fetchImpl: fetch,
    }),
);

const transport = new StdioServerTransport();
await server.connect(transport);
