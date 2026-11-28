#!/usr/bin/env node
/**
 * Harness — Website Rakazo Pages (/pages, /p/<slug>, charts, tables, PDF print, D1 store, auth).
 * Run: node features/botpages/harness-website-pages.mjs
 */

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, "..", "..");

const { handlePages, handlePublicPage } = await import(pathToFileURL(resolve(REPO, "pages/public/pages/router.js")).href);
const { mintSession, SESSION_COOKIE } = await import(pathToFileURL(resolve(REPO, "pages/public/session.js")).href);
const { renderPageHtml } = await import(pathToFileURL(resolve(REPO, "pages/public/pages/renderer.js")).href);
const WORKER_SRC = readFileSync(resolve(REPO, "pages/public/_worker.js"), "utf8");
const PAGES_UI_HTML = readFileSync(resolve(REPO, "pages/public/pages/ui.html"), "utf8");

let passed = 0;
const failed = [];
function check(name, cond, detail = "") {
  if (cond) { passed += 1; console.log(`  ok   ${name}`); }
  else { failed.push(name); console.log(`  FAIL ${name}  ${detail}`); }
}

class MockD1Pages {
  constructor() {
    this.rows = new Map();
    this.schemaReady = false;
  }
  prepare(sql) {
    const self = this;
    const make = (params = []) => ({
      bind(...args) { return make(args); },
      async run() {
        if (/CREATE TABLE IF NOT EXISTS bot_pages/i.test(sql) || /CREATE INDEX/i.test(sql)) {
          self.schemaReady = true;
          return { success: true };
        }
        if (/INSERT INTO bot_pages/i.test(sql)) {
          const [slug, title, summary, kind, visibility, share_token, author_bot, theme, width, spec_json, version, created_at, updated_at] = params;
          const prev = self.rows.get(slug);
          self.rows.set(slug, {
            slug, title, summary, kind, visibility, share_token, author_bot,
            theme, width, spec_json, version,
            created_at: prev ? prev.created_at : created_at,
            updated_at,
          });
          return { success: true };
        }
        if (/DELETE FROM bot_pages/i.test(sql)) {
          self.rows.delete(params[0]);
          return { success: true };
        }
        return { success: true };
      },
      async first() {
        if (/FROM bot_pages WHERE slug/i.test(sql)) {
          return self.rows.get(params[0]) || null;
        }
        return null;
      },
      async all() {
        if (/FROM bot_pages/i.test(sql)) {
          const res = [...self.rows.values()].sort((a, b) => b.updated_at - a.updated_at);
          return { results: res };
        }
        return { results: [] };
      },
    });
    return make([]);
  }
}

const d1 = new MockD1Pages();
const kvReadsWrites = { calls: 0 };
const env = {
  COMPUTER_DB: d1,
  VAULT_BROKER_TOKEN: "broker-secret-token-for-test-only",
  COMPUTER_SYNC_TOKEN: "sync-secret-token-for-test-only",
  COMPUTER_SESSION_SECRET: "session-signing-secret-for-test-only",
  ASSETS: {
    async fetch(req) {
      const p = new URL(req.url).pathname;
      if (p === "/pages/ui.html") return new Response(PAGES_UI_HTML, { status: 200, headers: { "Content-Type": "text/html" } });
      return new Response("not found", { status: 404 });
    },
  },
  STATUS_KV: {
    async get() { kvReadsWrites.calls++; throw new Error("unexpected KV get"); },
    async put() { kvReadsWrites.calls++; throw new Error("unexpected KV put"); },
  },
};

const req = (path, init = {}) => new Request(`https://qwenpawx.pages.dev${path}`, init);

console.log("1. Static routing & zero polling checks");
check("_worker.js wires /pages route", WORKER_SRC.includes('if (path === "/pages" || path.startsWith("/pages/"))'));
check("_worker.js wires /p route", WORKER_SRC.includes('if (path === "/p" || path.startsWith("/p/"))'));
check("renderer & router have zero setInterval loops", !readFileSync(resolve(REPO, "pages/public/pages/renderer.js"), "utf8").includes("setInterval") && !readFileSync(resolve(REPO, "pages/public/pages/router.js"), "utf8").includes("setInterval"));

console.log("2. Fail-closed API auth & static /pages shell");
{
  const uiRes = await handlePages(req("/pages"), env, new URL("https://qwenpawx.pages.dev/pages"));
  check("GET /pages serves static ui.html (200)", uiRes.status === 200 && (await uiRes.text()).includes("Live Dashboards"));

  const unauthList = await handlePages(req("/pages/api/list"), env, new URL("https://qwenpawx.pages.dev/pages/api/list"));
  check("GET /pages/api/list without auth -> 401", unauthList.status === 401);

  const unauthPub = await handlePages(req("/pages/api/publish", {
    method: "POST",
    body: JSON.stringify({ slug: "x-test", title: "X" }),
  }), env, new URL("https://qwenpawx.pages.dev/pages/api/publish"));
  check("POST /pages/api/publish without token -> 401", unauthPub.status === 401);
}

console.log("3. Bot publish + SSR charts (line, bar, donut) + sortable table + diagram + PDF print CSS");
{
  const specPayload = {
    slug: "qwen-metrics",
    title: "Qwen Operations Report <script>alert(1)</script>",
    summary: "Daily telemetry summary",
    kind: "dashboard",
    visibility: "public",
    authorBot: "metrics-bot",
    blocks: [
      { type: "metrics", title: "KPIs", items: [{ label: "Uptime", value: "99.9%", delta: "+0.2%", trend: "up", tone: "success" }] },
      { type: "chart", chartType: "line", title: "Latency Trend", unit: "ms", labels: ["D1", "D2", "D3"], series: [{ name: "p50", values: [3.1, 2.8, 2.5] }], referenceLine: { value: 3.0, label: "SLA" } },
      { type: "chart", chartType: "bar", title: "Task Volume", unit: "runs", items: [{ label: "Mon", value: 42 }, { label: "Tue", value: 58 }] },
      { type: "chart", chartType: "donut", title: "Memory Split", items: [{ label: "Decisions", value: 60 }, { label: "Lessons", value: 40 }] },
      { type: "table", title: "Runs", columns: [{ key: "name", label: "Job" }, { key: "ms", label: "Latency", align: "right" }], rows: [{ name: "compact", ms: "4.2" }] },
      { type: "diagram", title: "Flow", nodes: [{ id: "a", label: "Run" }, { id: "b", label: "Save" }], edges: [["a", "b", "ok"]] },
      { type: "markdown", title: "Notes", markdown: "See [safe](https://example.com) and [xss](javascript:alert(1))." },
    ],
  };

  const pubRes = await handlePages(req("/pages/api/publish", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Vault-Broker-Token": env.VAULT_BROKER_TOKEN },
    body: JSON.stringify(specPayload),
  }), env, new URL("https://qwenpawx.pages.dev/pages/api/publish"));
  const pubJson = await pubRes.json();
  check("bot publish creates public page (201)", pubRes.status === 201 && pubJson.ok && pubJson.page.shareUrl.endsWith("/p/qwen-metrics"));

  const viewRes = await handlePublicPage(req("/p/qwen-metrics"), env, new URL("https://qwenpawx.pages.dev/p/qwen-metrics"));
  const viewHtml = await viewRes.text();
  check("GET /p/qwen-metrics returns 200 HTML", viewRes.status === 200);
  check("XSS script tag escaped cleanly in title", !viewHtml.includes("<script>alert(1)</script>") && viewHtml.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
  check("javascript: href dropped cleanly", !/href\s*=\s*["']\s*javascript:/i.test(viewHtml));
  check("renders inline SVG line/bar/donut/diagram charts", (viewHtml.match(/<svg /g) || []).length >= 4);
  check("renders Download PDF button + @media print light A4 rules", viewHtml.includes("window.print()") && viewHtml.includes("@media print") && viewHtml.includes("Download PDF"));
  check("renders sortable table button", viewHtml.includes("rk-sort-btn"));

  const dataRes = await handlePublicPage(req("/p/qwen-metrics/data.json"), env, new URL("https://qwenpawx.pages.dev/p/qwen-metrics/data.json"));
  const dataJson = await dataRes.json();
  check("GET /p/qwen-metrics/data.json serves structured spec", dataRes.status === 200 && dataJson.spec?.blocks?.length === 7);
}

console.log("4. Private token-link gating, session cookie editing, 404, China block & delete");
{
  const privRes = await handlePages(req("/pages/api/publish", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Sync-Token": env.COMPUTER_SYNC_TOKEN },
    body: JSON.stringify({ slug: "secret-doc", title: "Private Brief", kind: "doc", visibility: "private", blocks: [{ type: "markdown", markdown: "Top notes." }] }),
  }), env, new URL("https://qwenpawx.pages.dev/pages/api/publish"));
  const privJson = await privRes.json();
  check("private page mints share token URL (?k=)", privRes.status === 201 && privJson.page.shareUrl.includes("?k="));

  const noKey = await handlePublicPage(req("/p/secret-doc"), env, new URL("https://qwenpawx.pages.dev/p/secret-doc"));
  check("private page without token or session -> 403", noKey.status === 403);

  const shareUrlObj = new URL(privJson.page.shareUrl);
  const withKey = await handlePublicPage(req(shareUrlObj.pathname + shareUrlObj.search), env, shareUrlObj);
  check("private page with valid ?k= token -> 200", withKey.status === 200 && (await withKey.text()).includes("Top notes."));

  const chinaRes = await handlePages(req("/pages/api/publish", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Vault-Broker-Token": env.VAULT_BROKER_TOKEN },
    body: JSON.stringify({ slug: "bad-cn", title: "CN", blocks: [{ type: "markdown", markdown: "https://dash" + "scope." + "aliy" + "uncs.com/test" }] }),
  }), env, new URL("https://qwenpawx.pages.dev/pages/api/publish"));
  check("China host rejected cleanly -> 400", chinaRes.status === 400);

  const missing = await handlePublicPage(req("/p/no-such-page"), env, new URL("https://qwenpawx.pages.dev/p/no-such-page"));
  check("unknown slug returns 404", missing.status === 404);

  const cookieVal = await mintSession(env.COMPUTER_SESSION_SECRET);
  const listWithSess = await handlePages(req("/pages/api/list", { headers: { Cookie: `${SESSION_COOKIE}=${cookieVal}` } }), env, new URL("https://qwenpawx.pages.dev/pages/api/list"));
  const listJson = await listWithSess.json();
  check("session cookie lists saved pages cleanly", listWithSess.status === 200 && listJson.pages.length === 2);

  const delRes = await handlePages(req("/pages/api/delete", {
    method: "POST",
    headers: { "Content-Type": "application/json", Cookie: `${SESSION_COOKIE}=${cookieVal}` },
    body: JSON.stringify({ slug: "secret-doc" }),
  }), env, new URL("https://qwenpawx.pages.dev/pages/api/delete"));
  check("session cookie deletes page -> 200", delRes.status === 200 && (await handlePublicPage(req("/p/secret-doc"), env, new URL("https://qwenpawx.pages.dev/p/secret-doc"))).status === 404);
  check("zero KV operations across entire flow", kvReadsWrites.calls === 0);
}

console.log(`\n${passed} passed, ${failed.length} failed`);
process.exit(failed.length === 0 ? 0 : 1);
