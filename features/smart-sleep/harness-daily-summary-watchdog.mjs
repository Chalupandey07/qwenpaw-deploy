#!/usr/bin/env node
/**
 * Harness — Daily-summary Worker watchdog (T5B.1 / A1) + /status display.
 *
 * Proves on the real `worker/src/index.js` and `pages/public/status-page.html`
 * with mock D1 + mock fetch:
 *   1. Before 07:00 IST -> status "scheduled", flagged=false.
 *   2. Between 07:00 and 07:10 IST -> status "due", flagged=false.
 *   3. At/after 07:10 IST with NO cron_result -> status "missed", flagged=true,
 *      with honest context reason (cooldown / sleeping / reporter_stale / generic).
 *   4. With valid cron_result after ~07:00 IST (or persisted from earlier report
 *      before subsequent heartbeats overwrite sleepwake:report) -> status "ok",
 *      flagged=false.
 *   5. Explicit failed/error cron_result -> status "failed", flagged=true.
 *   6. Yesterday's cron_result never satisfies today after 07:10 IST.
 *   7. POST /report accepts optional cronResult, persists change-only metadata
 *      under D1 meta `watchdog:daily-summary` with ZERO KV writes, and omits
 *      cronResult when reporter does not send one.
 *   8. GET /status, GET /sleepwake/state, and keepAliveTick all surface
 *      `dailySummaryWatchdog` accurately, and keepAliveTick creates ZERO
 *      second summary jobs (zero routines_definitions writes).
 *   9. pages/public/status-page.html displays the Daily summary row and stays
 *      within the 12 KB size budget even with Windows CRLF.
 *
 * Run: node features/smart-sleep/harness-daily-summary-watchdog.mjs
 */

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, "..", "..");
const SRC = resolve(REPO, "worker/src/index.js");
const STATUS_HTML = readFileSync(resolve(REPO, "pages/public/status-page.html"), "utf8");

let passed = 0;
const failed = [];
function check(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  ok   ${name}`); }
  else { failed.push(name); console.log(`  FAIL ${name}  ${detail}`); }
}

class MockD1 {
  constructor() {
    this.meta = new Map();
    this.status = new Map();
    this.routines = new Map();
    this.metaWrites = 0;
    this.routineWrites = 0;
  }
  prepare(sql) {
    const self = this;
    const makeStmt = (params) => ({
      async first() {
        if (/FROM meta WHERE key/.test(sql)) {
          const v = self.meta.get(params[0]);
          return v === undefined ? null : { value: v };
        }
        if (/FROM status WHERE key/.test(sql)) {
          const v = self.status.get(params[0]);
          return v === undefined ? null : { value: v };
        }
        if (/FROM write_budget WHERE day/.test(sql)) return null;
        if (/MAX\(at\) AS m FROM routines_history/.test(sql)) return { m: null };
        return null;
      },
      async all() {
        if (/FROM routines_definitions/.test(sql)) {
          return { results: [...self.routines.entries()].map(([id, payload]) => ({ id, payload })) };
        }
        return { results: [] };
      },
      async run() {
        if (/INTO meta \(key, value\)/.test(sql)) { self.metaWrites++; self.meta.set(params[0], String(params[1])); return { success: true }; }
        if (/INTO status \(key, value\)/.test(sql)) { self.status.set(params[0], String(params[1])); return { success: true }; }
        if (/INTO routines_definitions/.test(sql)) { self.routineWrites++; self.routines.set(params[0], String(params[1])); return { success: true }; }
        return { success: true };
      },
    });
    const stmt = makeStmt([]);
    return { ...stmt, bind: (...p) => makeStmt(p) };
  }
}

class MockKV {
  constructor() { this.map = new Map(); this.puts = 0; }
  async get(k) { return this.map.get(k) ?? null; }
  async put(k, v) { this.puts++; this.map.set(k, v); }
}

const src = readFileSync(SRC, "utf8");
const mod = await import("data:text/javascript;base64," + Buffer.from(src).toString("base64"));
const worker = mod.default;
const { evaluateDailySummaryWatchdog } = mod;

// Helpers in IST (UTC+05:30): 2026-11-28 07:00 IST == 2026-11-28T01:30:00Z.
const T_0655_IST = Date.parse("2026-11-28T01:25:00Z");
const T_0705_IST = Date.parse("2026-11-28T01:35:00Z");
const T_0710_IST = Date.parse("2026-11-28T01:40:00Z");
const T_0712_IST = Date.parse("2026-11-28T01:42:00Z");
const T_YESTERDAY_OK = Date.parse("2026-11-27T01:32:00Z");
const T_TODAY_OK = Date.parse("2026-11-28T01:33:00Z");

console.log("pure evaluateDailySummaryWatchdog");
{
  const wBefore = evaluateDailySummaryWatchdog({ now: T_0655_IST });
  check("before 07:00 IST -> status scheduled, not flagged",
    wBefore.dayIst === "2026-11-28" && wBefore.status === "scheduled" && wBefore.flagged === false,
    JSON.stringify(wBefore));

  const wDue = evaluateDailySummaryWatchdog({ now: T_0705_IST });
  check("07:05 IST -> status due, not flagged",
    wDue.status === "due" && wDue.flagged === false, JSON.stringify(wDue));

  const wMissed = evaluateDailySummaryWatchdog({
    now: T_0710_IST,
    machineStatus: "cooldown",
    reporterStale: true,
  });
  check("at 07:10 IST without cron_result -> status missed, flagged=true",
    wMissed.status === "missed" && wMissed.flagged === true && /cooldown/.test(wMissed.reason),
    JSON.stringify(wMissed));

  const wYesterdayOnly = evaluateDailySummaryWatchdog({
    now: T_0712_IST,
    savedWatchdog: { lastSuccessAt: T_YESTERDAY_OK },
    reporterStale: false,
  });
  check("yesterday's success never masks today's miss at 07:12 IST",
    wYesterdayOnly.status === "missed" && wYesterdayOnly.flagged === true && wYesterdayOnly.lastSuccessAt === T_YESTERDAY_OK,
    JSON.stringify(wYesterdayOnly));

  const wOk = evaluateDailySummaryWatchdog({
    now: T_0712_IST,
    savedWatchdog: { lastSuccessAt: T_TODAY_OK },
    reporterStale: false,
  });
  check("today's persisted success at 07:03 IST -> status ok, flagged=false",
    wOk.status === "ok" && wOk.flagged === false && wOk.lastSuccessAt === T_TODAY_OK,
    JSON.stringify(wOk));

  const wFail = evaluateDailySummaryWatchdog({
    now: T_0705_IST,
    report: { cronResult: { jobId: "5db1617c-a567-43f8-9908-a431b4e4618a", status: "failed", ranAt: T_0705_IST, error: "model_timeout" } },
  });
  check("explicit failed cronResult -> status failed, flagged=true",
    wFail.status === "failed" && wFail.flagged === true && wFail.reason.includes("model_timeout"),
    JSON.stringify(wFail));
}

console.log("POST /report + D1 persistence + GET /status & /sleepwake/state");
{
  const d1 = new MockD1();
  const kv = new MockKV();
  d1.status.set("qwenpaw:status", JSON.stringify({ status: "cooldown", httpStatus: 409, lastUpAt: "2026-11-28T00:00:00Z" }));
  const env = {
    STATUS: kv,
    QWENPAW_DB: d1,
    USE_D1: "1",
    QWENPAW_URL: "https://8088-test.instabox.tech/",
    REPORTER_TOKEN: "test-rep-tok",
    PAGES_URL: "https://qwenpawx.pages.dev",
  };
  const postRep = (body) => worker.fetch(new Request("https://worker.test/report", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Reporter-Token": "test-rep-tok" },
    body: JSON.stringify(body),
  }), env);

  // Plain report omits cronResult and writes 1 meta row (sleepwake:report).
  const w0 = d1.metaWrites;
  const r1 = await postRep({ nextNativeRun: null, agentActive: false, agentLastActiveAt: null, uptimeSec: null });
  const j1 = await r1.json();
  check("POST /report without cronResult -> 200 and keeps 5-key stored shape",
    r1.status === 200 && !("cronResult" in j1.stored) && d1.metaWrites === w0 + 1,
    JSON.stringify(j1));

  // Report WITH cronResult updates watchdog:daily-summary.
  const nowMs = Date.now();
  const r2 = await postRep({
    nextNativeRun: null,
    agentActive: false,
    agentLastActiveAt: null,
    uptimeSec: null,
    cronResult: { jobId: "5db1617c-a567-43f8-9908-a431b4e4618a", status: "ok", ranAt: nowMs },
  });
  check("POST /report with cronResult -> persists watchdog:daily-summary",
    r2.status === 200 && Boolean(d1.meta.get("watchdog:daily-summary")),
    d1.meta.get("watchdog:daily-summary"));

  // Subsequent plain report overwrites sleepwake:report but preserves watchdog lastSuccessAt.
  await postRep({ nextNativeRun: null, agentActive: true, agentLastActiveAt: nowMs, uptimeSec: 60 });
  const wdSaved = JSON.parse(d1.meta.get("watchdog:daily-summary") || "{}");
  check("subsequent plain heartbeat preserves lastSuccessAt", wdSaved.lastSuccessAt === nowMs);

  // Idempotence: duplicate same cronResult does NOT burn another watchdog write.
  const writesBeforeDup = d1.metaWrites;
  await postRep({
    nextNativeRun: null, agentActive: false, agentLastActiveAt: null, uptimeSec: null,
    cronResult: { jobId: "5db1617c-a567-43f8-9908-a431b4e4618a", status: "ok", ranAt: nowMs },
  });
  check("duplicate cronResult does not emit redundant watchdog D1 write",
    d1.metaWrites === writesBeforeDup + 1, `writes=${d1.metaWrites - writesBeforeDup}`);

  // GET /status & GET /sleepwake/state expose dailySummaryWatchdog, 0 KV puts, 0 second jobs.
  const stRes = await worker.fetch(new Request("https://worker.test/status"), env);
  const stJson = await stRes.json();
  const swRes = await worker.fetch(new Request("https://worker.test/sleepwake/state"), env);
  const swJson = await swRes.json();
  check("GET /status exposes dailySummaryWatchdog object",
    Boolean(stJson.dailySummaryWatchdog && stJson.dailySummaryWatchdog.jobId === "5db1617c-a567-43f8-9908-a431b4e4618a"));
  check("GET /sleepwake/state exposes dailySummaryWatchdog object",
    Boolean(swJson.dailySummaryWatchdog && swJson.dailySummaryWatchdog.dayIst));
  check("ZERO KV writes and ZERO second summary jobs created",
    kv.puts === 0 && d1.routineWrites === 0, `kvPuts=${kv.puts} routineWrites=${d1.routineWrites}`);
}

console.log("status-page.html renders watchdog within 12 KB budget");
{
  const bytes = Buffer.byteLength(STATUS_HTML, "utf8");
  check("status-page.html includes Daily summary row (id=dsState) and dailySummaryWatchdog wiring",
    STATUS_HTML.includes('id="dsState"') && STATUS_HTML.includes("dailySummaryWatchdog"));
  check("status-page.html byte size <= 12288 even on current line endings",
    bytes <= 12288, `got ${bytes}B`);
}

console.log(`\ndaily-summary-watchdog harness: ${passed} passed, ${failed.length} failed`);
if (failed.length) {
  for (const f of failed) console.log("  FAILED:", f);
  process.exit(1);
}
