// Pages router — D1-backed live dashboards & docs shareable by link (/p/<slug>)
// plus management portal (/pages) & authenticated bot publish API (/pages/api/publish).
// Zero KV writes, zero external CDNs, fail-closed write/private auth.

import { sessionFromRequest } from "../session.js";
import { escHtml, renderPageHtml } from "./renderer.js";

const SLUG_RE = /^[a-z0-9][a-z0-9-]{1,62}$/;
const RESERVED_SLUGS = new Set(["api", "ui", "new", "index", "health"]);
const MAX_SPEC_BYTES = 512 * 1024;
const BLOCKED_HOST_FRAGMENTS = [
  "model" + "scope.cn",
  "dash" + "scope." + "aliy" + "uncs.com",
  ".ali" + "yun.com",
  ".aliy" + "uncs.com",
  ".fc" + "app.run",
];
function hasBlockedHost(text) {
  const lower = String(text || "").toLowerCase();
  return BLOCKED_HOST_FRAGMENTS.some((frag) => lower.includes(frag));
}

const SCHEMA_SQL = `CREATE TABLE IF NOT EXISTS bot_pages (
  slug TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  summary TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'dashboard',
  visibility TEXT NOT NULL DEFAULT 'public',
  share_token TEXT NOT NULL DEFAULT '',
  author_bot TEXT NOT NULL DEFAULT 'assistant',
  theme TEXT NOT NULL DEFAULT 'light',
  width TEXT NOT NULL DEFAULT 'wide',
  spec_json TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
)`;

const SCHEMA_IDX_SQL = `CREATE INDEX IF NOT EXISTS idx_bot_pages_updated ON bot_pages(updated_at DESC)`;

function db(env) {
  return env.COMPUTER_DB || env.QWENPAW_DB;
}

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

function htmlResp(html, status = 200) {
  return new Response(html, {
    status,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
      "Referrer-Policy": "no-referrer",
    },
  });
}

const te = new TextEncoder();
async function sameDigest(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || !a || !b) return false;
  const [ha, hb] = await Promise.all([
    crypto.subtle.digest("SHA-256", te.encode(a)),
    crypto.subtle.digest("SHA-256", te.encode(b)),
  ]);
  const va = new Uint8Array(ha);
  const vb = new Uint8Array(hb);
  let diff = va.length ^ vb.length;
  for (let i = 0; i < va.length; i += 1) diff |= va[i] ^ (vb[i] ?? 0);
  return diff === 0;
}

function randomToken() {
  const b = new Uint8Array(12);
  crypto.getRandomValues(b);
  return [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
}

async function ensureSchema(d) {
  await d.prepare(SCHEMA_SQL).run();
  await d.prepare(SCHEMA_IDX_SQL).run();
}

async function authorizeApi(env, request) {
  const sess = await sessionFromRequest(env, request);
  if (sess?.ok) return { ok: true, actor: "session", sess };
  const brokerHdr = request.headers.get("X-Vault-Broker-Token") || "";
  const syncHdr = request.headers.get("X-Sync-Token") || "";
  if (env.VAULT_BROKER_TOKEN && await sameDigest(brokerHdr, env.VAULT_BROKER_TOKEN)) {
    return { ok: true, actor: "bot-broker" };
  }
  if (env.COMPUTER_SYNC_TOKEN && await sameDigest(syncHdr, env.COMPUTER_SYNC_TOKEN)) {
    return { ok: true, actor: "sync-bot" };
  }
  return { ok: false };
}

function validSlug(slug) {
  return typeof slug === "string" && SLUG_RE.test(slug) && !RESERVED_SLUGS.has(slug);
}

function normalizePagePayload(body, existing = null) {
  if (!body || typeof body !== "object") return { error: "JSON object required" };
  const slug = String(body.slug || "").trim().toLowerCase();
  if (!validSlug(slug)) {
    return { error: "invalid_slug (lowercase letters, digits, hyphens, 2-63 chars)" };
  }
  const spec = body.spec && typeof body.spec === "object"
    ? body.spec
    : {
        title: body.title,
        summary: body.summary,
        kind: body.kind,
        theme: body.theme,
        width: body.width,
        blocks: Array.isArray(body.blocks) ? body.blocks : [],
      };
  const title = String(body.title || spec.title || slug).trim().slice(0, 140);
  const summary = String(body.summary || spec.summary || "").trim().slice(0, 400);
  const kind = (body.kind || spec.kind) === "doc" ? "doc" : "dashboard";
  const visibility = (body.visibility || spec.visibility) === "private" ? "private" : "public";
  const theme = (body.theme || spec.theme) === "dark" ? "dark" : "light";
  const width = ["column", "wide", "full"].includes(body.width || spec.width)
    ? (body.width || spec.width)
    : (kind === "doc" ? "column" : "wide");
  const authorBot = String(body.authorBot || body.author || "assistant").trim().slice(0, 64);
  const cleanSpec = { ...spec, title, summary, kind, theme, width };
  const specJson = JSON.stringify(cleanSpec);
  if (specJson.length > MAX_SPEC_BYTES) {
    return { error: "spec_too_large (max 512 KB)" };
  }
  if (hasBlockedHost(specJson)) {
    return { error: "china_endpoint_rejected" };
  }
  const shareToken = visibility === "private"
    ? (body.shareToken || existing?.share_token || randomToken())
    : (existing?.share_token || "");
  return {
    slug, title, summary, kind, visibility, shareToken,
    authorBot, theme, width, specJson,
  };
}

function rowToMeta(row, origin = "") {
  const tokenQuery = row.visibility === "private" && row.share_token ? `?k=${row.share_token}` : "";
  return {
    slug: row.slug,
    title: row.title,
    summary: row.summary,
    kind: row.kind,
    visibility: row.visibility,
    authorBot: row.author_bot,
    theme: row.theme,
    width: row.width,
    version: row.version,
    createdAt: row.created_at,
    updatedAt: row.updated_at,
    shareUrl: `${origin}/p/${row.slug}${tokenQuery}`,
    dataUrl: `${origin}/p/${row.slug}/data.json${tokenQuery}`,
  };
}

export async function handlePages(request, env, url) {
  const path = url.pathname;
  if (path === "/pages" || path === "/pages/" || path === "/pages/ui.html") {
    if (env.ASSETS) {
      return env.ASSETS.fetch(new Request(url.origin + "/pages/ui.html"));
    }
    return htmlResp("<h1>Pages UI asset missing</h1>", 500);
  }

  const d = db(env);
  if (!d) return json({ error: "db_missing" }, 503);

  const auth = await authorizeApi(env, request);
  if (!auth.ok) return json({ error: "unauthorized" }, 401);

  await ensureSchema(d);

  if (path === "/pages/api/list" && request.method === "GET") {
    const rows = await d.prepare(
      `SELECT slug, title, summary, kind, visibility, share_token, author_bot, theme, width, version, created_at, updated_at
       FROM bot_pages ORDER BY updated_at DESC LIMIT 200`,
    ).all();
    return json({
      pages: (rows?.results || []).map((r) => rowToMeta(r, url.origin)),
    });
  }

  if (path === "/pages/api/get" && request.method === "GET") {
    const slug = (url.searchParams.get("slug") || "").trim().toLowerCase();
    if (!validSlug(slug)) return json({ error: "invalid_slug" }, 400);
    const row = await d.prepare(`SELECT * FROM bot_pages WHERE slug = ?`).bind(slug).first();
    if (!row) return json({ error: "not_found" }, 404);
    let spec = {};
    try { spec = JSON.parse(row.spec_json); } catch { spec = {}; }
    return json({ page: { ...rowToMeta(row, url.origin), spec } });
  }

  if ((path === "/pages/api/save" || path === "/pages/api/publish") && (request.method === "POST" || request.method === "PUT")) {
    let body;
    try { body = await request.json(); } catch { return json({ error: "invalid_json" }, 400); }
    const slugGuess = String(body?.slug || "").trim().toLowerCase();
    const existing = validSlug(slugGuess)
      ? await d.prepare(`SELECT * FROM bot_pages WHERE slug = ?`).bind(slugGuess).first()
      : null;
    const norm = normalizePagePayload(body, existing);
    if (norm.error) return json({ error: norm.error }, 400);

    const now = Date.now();
    const nextVersion = existing ? Number(existing.version || 1) + 1 : 1;
    await d.prepare(
      `INSERT INTO bot_pages (slug, title, summary, kind, visibility, share_token, author_bot, theme, width, spec_json, version, created_at, updated_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
       ON CONFLICT(slug) DO UPDATE SET
         title = excluded.title,
         summary = excluded.summary,
         kind = excluded.kind,
         visibility = excluded.visibility,
         share_token = excluded.share_token,
         author_bot = excluded.author_bot,
         theme = excluded.theme,
         width = excluded.width,
         spec_json = excluded.spec_json,
         version = excluded.version,
         updated_at = excluded.updated_at`,
    ).bind(
      norm.slug, norm.title, norm.summary, norm.kind, norm.visibility, norm.shareToken,
      norm.authorBot, norm.theme, norm.width, norm.specJson, nextVersion,
      existing ? existing.created_at : now, now,
    ).run();

    const saved = await d.prepare(`SELECT * FROM bot_pages WHERE slug = ?`).bind(norm.slug).first();
    return json({ ok: true, page: rowToMeta(saved, url.origin) }, existing ? 200 : 201);
  }

  if (path === "/pages/api/delete" && request.method === "POST") {
    let body;
    try { body = await request.json(); } catch { return json({ error: "invalid_json" }, 400); }
    const slug = String(body?.slug || "").trim().toLowerCase();
    if (!validSlug(slug)) return json({ error: "invalid_slug" }, 400);
    await d.prepare(`DELETE FROM bot_pages WHERE slug = ?`).bind(slug).run();
    return json({ ok: true, deleted: slug });
  }

  return json({ error: "not_found" }, 404);
}

export async function handlePublicPage(request, env, url) {
  const parts = url.pathname.replace(/^\/p\/?/, "").split("/").filter(Boolean);
  if (!parts.length) {
    return Response.redirect(url.origin + "/pages", 302);
  }
  const slug = parts[0].toLowerCase();
  const isData = parts[1] === "data.json";
  if (!validSlug(slug)) {
    return isData ? json({ error: "invalid_slug" }, 400) : htmlResp("<h1>Invalid page link</h1>", 400);
  }

  const d = db(env);
  if (!d) return isData ? json({ error: "db_missing" }, 503) : htmlResp("<h1>Database unavailable</h1>", 503);
  await ensureSchema(d);

  const row = await d.prepare(`SELECT * FROM bot_pages WHERE slug = ?`).bind(slug).first();
  if (!row) {
    return isData
      ? json({ error: "not_found" }, 404)
      : htmlResp(`<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>404 — Page not found</title><body style="font-family:system-ui;padding:48px;max-width:560px;margin:auto"><h1>Page not found</h1><p>No dashboard or document exists at <code>/p/${escHtml(slug)}</code>.</p><p><a href="/pages">← Open Pages</a></p></body></html>`, 404);
  }

  if (row.visibility === "private") {
    const keyParam = url.searchParams.get("k") || "";
    const sess = await sessionFromRequest(env, request);
    const keyOk = row.share_token && await sameDigest(keyParam, row.share_token);
    if (!sess?.ok && !keyOk) {
      return isData
        ? json({ error: "forbidden" }, 403)
        : htmlResp(`<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Access restricted</title><body style="font-family:system-ui;padding:48px;max-width:560px;margin:auto"><h1>Private Page</h1><p>This page requires a valid share token (<code>?k=…</code>) or an active console session.</p></body></html>`, 403);
    }
  }

  let spec = {};
  try { spec = JSON.parse(row.spec_json); } catch { spec = {}; }
  const meta = rowToMeta(row, url.origin);

  if (isData) {
    return json({ page: meta, spec });
  }

  const html = renderPageHtml(
    { ...meta, spec },
    { shareUrl: meta.shareUrl, dataUrl: `/p/${slug}/data.json` },
  );
  return htmlResp(html, 200);
}
