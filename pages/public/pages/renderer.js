// Rakazo-inspired pure SSR Page renderer for QwenPaw (/p/<slug>).
// Renders live dashboards & docs with interactive inline SVG charts,
// sortable tables, workflow diagrams, markdown typography, and crisp A4
// PDF export via @media print — zero external CDNs, zero China assets,
// zero polling timers.

export function escHtml(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function safeHref(raw) {
  if (typeof raw !== "string") return "";
  const u = raw.trim();
  if (!u) return "";
  if (u.startsWith("/") && !u.startsWith("//")) return u;
  try {
    const parsed = new URL(u);
    if (parsed.protocol === "https:" || parsed.protocol === "http:") return parsed.toString();
  } catch {
    return "";
  }
  return "";
}

const CHART_COLORS = [
  "#2563eb",
  "#10b981",
  "#f59e0b",
  "#8b5cf6",
  "#ef4444",
  "#06b6d4",
];

function fmtNum(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v ?? "");
  if (Math.abs(n) >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (Math.abs(n) >= 10_000) return `${(n / 1_000).toFixed(1)}k`;
  if (Number.isInteger(n)) return n.toLocaleString("en-US");
  return Number(n.toFixed(2)).toLocaleString("en-US");
}

function niceScale(values, floorVal, ceilingVal) {
  const nums = values.map(Number).filter(Number.isFinite);
  let lo = floorVal !== undefined ? Number(floorVal) : Math.min(0, ...(nums.length ? nums : [0]));
  let hi = ceilingVal !== undefined ? Number(ceilingVal) : Math.max(...(nums.length ? nums : [1]));
  if (hi <= lo) hi = lo + 1;
  const span = hi - lo;
  const rawStep = span / 4;
  const mag = Math.pow(10, Math.floor(Math.log10(rawStep)));
  const norm = rawStep / mag;
  const mult = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10;
  const step = mult * mag;
  const minTick = Math.floor(lo / step) * step;
  const maxTick = Math.ceil(hi / step) * step;
  const ticks = [];
  for (let t = minTick; t <= maxTick + step * 0.001; t += step) {
    ticks.push(Number(t.toFixed(6)));
    if (ticks.length > 8) break;
  }
  return { min: ticks[0], max: ticks[ticks.length - 1], ticks };
}

function renderInlineMarkdown(raw) {
  const escaped = escHtml(raw);
  // Links: [label](url) — validate protocol strictly
  let out = escaped.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, label, url) => {
    const clean = safeHref(url.replace(/&amp;/g, "&"));
    if (!clean) return label;
    return `<a href="${escHtml(clean)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });
  out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
  out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  return out;
}

export function renderMarkdown(text) {
  const lines = String(text ?? "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let inCode = false;
  let codeLines = [];
  let listTag = null;

  const closeList = () => {
    if (listTag) {
      out.push(`</${listTag}>`);
      listTag = null;
    }
  };

  for (const line of lines) {
    if (line.trim().startsWith("```")) {
      closeList();
      if (!inCode) {
        inCode = true;
        codeLines = [];
      } else {
        out.push(`<pre><code>${escHtml(codeLines.join("\n"))}</code></pre>`);
        inCode = false;
      }
      continue;
    }
    if (inCode) {
      codeLines.push(line);
      continue;
    }
    const trim = line.trim();
    if (!trim) {
      closeList();
      continue;
    }
    const h = /^(#{1,4})\s+(.+)$/.exec(trim);
    if (h) {
      closeList();
      const lvl = h[1].length;
      out.push(`<h${lvl}>${renderInlineMarkdown(h[2])}</h${lvl}>`);
      continue;
    }
    if (trim.startsWith("> ")) {
      closeList();
      out.push(`<blockquote><p>${renderInlineMarkdown(trim.slice(2))}</p></blockquote>`);
      continue;
    }
    const ul = /^[-*]\s+(.+)$/.exec(trim);
    if (ul) {
      if (listTag !== "ul") {
        closeList();
        listTag = "ul";
        out.push("<ul>");
      }
      out.push(`<li>${renderInlineMarkdown(ul[1])}</li>`);
      continue;
    }
    const ol = /^\d+\.\s+(.+)$/.exec(trim);
    if (ol) {
      if (listTag !== "ol") {
        closeList();
        listTag = "ol";
        out.push("<ol>");
      }
      out.push(`<li>${renderInlineMarkdown(ol[1])}</li>`);
      continue;
    }
    closeList();
    out.push(`<p>${renderInlineMarkdown(trim)}</p>`);
  }
  closeList();
  if (inCode && codeLines.length) {
    out.push(`<pre><code>${escHtml(codeLines.join("\n"))}</code></pre>`);
  }
  return `<div class="rk-md">${out.join("\n")}</div>`;
}

function renderMetrics(block) {
  const items = Array.isArray(block.items) ? block.items : [];
  if (!items.length) return "";
  const cards = items.map((m) => {
    const tone = ["accent", "success", "warning", "danger"].includes(m.tone) ? m.tone : "";
    const trend = m.trend === "up" ? "↑" : m.trend === "down" ? "↓" : m.trend === "flat" ? "→" : "";
    const delta = m.delta ? `<div class="rk-kpi-delta ${escHtml(tone)}">${trend ? trend + " " : ""}${escHtml(m.delta)}</div>` : "";
    const sub = m.sub ? `<div class="rk-kpi-sub">${escHtml(m.sub)}</div>` : "";
    return `<div class="rk-kpi">
      <div class="rk-kpi-label">${escHtml(m.label || "Metric")}</div>
      <div class="rk-kpi-val">${escHtml(m.value ?? "—")}</div>
      ${delta}${sub}
    </div>`;
  }).join("");
  return `<div class="rk-kpi-grid">${cards}</div>`;
}

function renderLineOrAreaChart(block, uid) {
  const isArea = block.chartType === "area";
  const series = Array.isArray(block.series) && block.series.length
    ? block.series
    : [{ name: block.seriesName || "Value", values: (Array.isArray(block.points) ? block.points : []).map((p) => Number(p.value)) }];
  const labels = Array.isArray(block.labels) && block.labels.length
    ? block.labels.map(String)
    : (Array.isArray(block.points) ? block.points : []).map((p, i) => String(p.label ?? i + 1));

  const n = Math.max(labels.length, ...series.map((s) => (Array.isArray(s.values) ? s.values.length : 0)));
  if (n === 0) return `<div class="rk-empty">No chart data provided.</div>`;

  const allVals = series.flatMap((s) => (s.values || []).filter((v) => Number.isFinite(Number(v))));
  const scale = niceScale(allVals, block.floor, block.ceiling);
  const W = 680;
  const H = 240;
  const pad = { left: 54, right: 16, top: 18, bottom: 32 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;

  const xAt = (i) => (n === 1 ? pad.left + plotW / 2 : pad.left + (i / (n - 1)) * plotW);
  const yAt = (v) => pad.top + ((scale.max - v) / (scale.max - scale.min || 1)) * plotH;
  const unit = block.unit ? ` ${String(block.unit)}` : "";

  const gridLines = scale.ticks.map((t) => {
    const y = yAt(t).toFixed(1);
    return `<g class="rk-grid-row">
      <line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" class="rk-grid-line" />
      <text x="${pad.left - 8}" y="${Number(y) + 4}" text-anchor="end" class="rk-axis-label">${escHtml(fmtNum(t))}</text>
    </g>`;
  }).join("");

  const labelStep = Math.max(1, Math.ceil(n / 6));
  const xLabels = labels.map((lbl, i) => {
    if (i !== 0 && i !== n - 1 && i % labelStep !== 0) return "";
    const anchor = i === 0 ? "start" : i === n - 1 ? "end" : "middle";
    return `<text x="${xAt(i).toFixed(1)}" y="${H - 8}" text-anchor="${anchor}" class="rk-axis-label">${escHtml(lbl.slice(0, 14))}</text>`;
  }).join("");

  let refMarkup = "";
  if (block.referenceLine && Number.isFinite(Number(block.referenceLine.value))) {
    const ry = yAt(Number(block.referenceLine.value)).toFixed(1);
    refMarkup = `<line x1="${pad.left}" y1="${ry}" x2="${W - pad.right}" y2="${ry}" stroke="var(--warning)" stroke-dasharray="5 4" stroke-width="1.5" />
      <text x="${W - pad.right}" y="${Number(ry) - 5}" text-anchor="end" class="rk-ref-label">${escHtml(block.referenceLine.label || fmtNum(block.referenceLine.value))}</text>`;
  }

  const seriesMarkup = series.map((s, si) => {
    const color = s.color || CHART_COLORS[si % CHART_COLORS.length];
    const vals = Array.isArray(s.values) ? s.values : [];
    let d = "";
    let areaD = "";
    let firstX = null;
    let lastX = null;
    const pts = [];
    for (let i = 0; i < vals.length; i++) {
      const v = Number(vals[i]);
      if (!Number.isFinite(v)) continue;
      const cx = xAt(i);
      const cy = yAt(v);
      d += `${d ? " L" : "M"}${cx.toFixed(1)} ${cy.toFixed(1)}`;
      if (firstX === null) firstX = cx;
      lastX = cx;
      pts.push({ i, cx, cy, v, label: labels[i] ?? `#${i + 1}` });
    }
    if ((isArea || series.length === 1) && d && firstX !== null) {
      const base = (pad.top + plotH).toFixed(1);
      areaD = `<path d="${d} L${lastX.toFixed(1)} ${base} L${firstX.toFixed(1)} ${base} Z" fill="${color}" fill-opacity="${isArea ? "0.18" : "0.10"}" />`;
    }
    const dots = pts.map((p) => {
      const tip = `${s.name || "Value"} (${p.label}): ${fmtNum(p.v)}${unit}`;
      return `<circle cx="${p.cx.toFixed(1)}" cy="${p.cy.toFixed(1)}" r="4" fill="${color}" stroke="var(--card)" stroke-width="1.5" class="rk-dot" data-tip="${escHtml(tip)}"><title>${escHtml(tip)}</title></circle>`;
    }).join("");
    return `<g data-series="${si}">${areaD}<path d="${d}" fill="none" stroke="${color}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />${dots}</g>`;
  }).join("");

  const legend = series.length > 1 || series[0]?.name
    ? `<div class="rk-legend">${series.map((s, si) => {
        const c = s.color || CHART_COLORS[si % CHART_COLORS.length];
        return `<span class="rk-legend-item"><span class="rk-swatch" style="background:${escHtml(c)}"></span>${escHtml(s.name || `Series ${si + 1}`)}</span>`;
      }).join("")}</div>`
    : "";

  return `<div class="rk-chart-wrap" id="chart-${uid}">
    <svg viewBox="0 0 ${W} ${H}" class="rk-svg" role="img" aria-label="${escHtml(block.title || "Line chart")}">
      ${gridLines}${xLabels}${refMarkup}${seriesMarkup}
    </svg>
    <div class="rk-tip" hidden></div>
    ${legend}
  </div>`;
}

function renderBarChart(block, uid) {
  const items = Array.isArray(block.items) && block.items.length
    ? block.items
    : (Array.isArray(block.points) ? block.points : []);
  if (!items.length) return `<div class="rk-empty">No bar chart data provided.</div>`;
  const vals = items.map((it) => Number(it.value || 0));
  const scale = niceScale([0, ...vals], block.floor ?? 0, block.ceiling);
  const W = 680;
  const H = 240;
  const pad = { left: 54, right: 16, top: 22, bottom: 36 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;
  const slotW = plotW / items.length;
  const barW = Math.max(10, Math.min(48, slotW * 0.62));
  const yAt = (v) => pad.top + ((scale.max - v) / (scale.max - scale.min || 1)) * plotH;
  const zeroY = yAt(Math.max(scale.min, Math.min(scale.max, 0)));
  const unit = block.unit ? ` ${String(block.unit)}` : "";

  const gridLines = scale.ticks.map((t) => {
    const y = yAt(t).toFixed(1);
    return `<g>
      <line x1="${pad.left}" y1="${y}" x2="${W - pad.right}" y2="${y}" class="rk-grid-line" />
      <text x="${pad.left - 8}" y="${Number(y) + 4}" text-anchor="end" class="rk-axis-label">${escHtml(fmtNum(t))}</text>
    </g>`;
  }).join("");

  const bars = items.map((it, i) => {
    const v = Number(it.value || 0);
    const color = it.color || block.color || CHART_COLORS[0];
    const x = pad.left + i * slotW + (slotW - barW) / 2;
    const vy = yAt(v);
    const top = Math.min(vy, zeroY);
    const bh = Math.max(2, Math.abs(zeroY - vy));
    const lbl = String(it.label ?? `#${i + 1}`);
    const tip = `${lbl}: ${fmtNum(v)}${unit}`;
    const showVal = items.length <= 12
      ? `<text x="${(x + barW / 2).toFixed(1)}" y="${(top - 5).toFixed(1)}" text-anchor="middle" class="rk-bar-val">${escHtml(fmtNum(v))}</text>`
      : "";
    return `<g class="rk-bar-group">
      <rect x="${x.toFixed(1)}" y="${top.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="5" fill="${escHtml(color)}" class="rk-dot" data-tip="${escHtml(tip)}"><title>${escHtml(tip)}</title></rect>
      ${showVal}
      <text x="${(x + barW / 2).toFixed(1)}" y="${H - 10}" text-anchor="middle" class="rk-axis-label">${escHtml(lbl.slice(0, 12))}</text>
    </g>`;
  }).join("");

  return `<div class="rk-chart-wrap" id="chart-${uid}">
    <svg viewBox="0 0 ${W} ${H}" class="rk-svg" role="img" aria-label="${escHtml(block.title || "Bar chart")}">
      ${gridLines}${bars}
    </svg>
    <div class="rk-tip" hidden></div>
  </div>`;
}

function renderDonutChart(block, uid) {
  const items = Array.isArray(block.items) ? block.items : [];
  const total = items.reduce((acc, it) => acc + Math.max(0, Number(it.value || 0)), 0);
  if (!items.length || total <= 0) return `<div class="rk-empty">No donut breakdown data provided.</div>`;

  const size = 210;
  const cx = size / 2;
  const cy = size / 2;
  const r = 74;
  const strokeW = 26;
  const circ = 2 * Math.PI * r;
  let offset = 0;

  const arcs = items.map((it, i) => {
    const val = Math.max(0, Number(it.value || 0));
    const frac = val / total;
    const len = frac * circ;
    const color = it.color || CHART_COLORS[i % CHART_COLORS.length];
    const pct = (frac * 100).toFixed(1);
    const tip = `${it.label || `Slice ${i + 1}`}: ${fmtNum(val)} (${pct}%)`;
    const el = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${escHtml(color)}" stroke-width="${strokeW}" stroke-dasharray="${len.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 ${cx} ${cy})" class="rk-dot" data-tip="${escHtml(tip)}"><title>${escHtml(tip)}</title></circle>`;
    offset += len;
    return el;
  }).join("");

  const legend = items.map((it, i) => {
    const val = Math.max(0, Number(it.value || 0));
    const pct = ((val / total) * 100).toFixed(1);
    const color = it.color || CHART_COLORS[i % CHART_COLORS.length];
    return `<div class="rk-donut-row">
      <span class="rk-swatch" style="background:${escHtml(color)}"></span>
      <span class="rk-donut-lbl">${escHtml(it.label || `Item ${i + 1}`)}</span>
      <span class="rk-donut-num">${escHtml(fmtNum(val))} <small>(${pct}%)</small></span>
    </div>`;
  }).join("");

  return `<div class="rk-donut-layout" id="chart-${uid}">
    <div class="rk-chart-wrap rk-donut-svg-wrap">
      <svg viewBox="0 0 ${size} ${size}" width="190" height="190" class="rk-svg" role="img" aria-label="${escHtml(block.title || "Distribution chart")}">
        ${arcs}
        <text x="${cx}" y="${cy - 2}" text-anchor="middle" class="rk-donut-total">${escHtml(fmtNum(total))}</text>
        <text x="${cx}" y="${cy + 16}" text-anchor="middle" class="rk-axis-label">${escHtml(block.totalLabel || "Total")}</text>
      </svg>
      <div class="rk-tip" hidden></div>
    </div>
    <div class="rk-donut-legend">${legend}</div>
  </div>`;
}

function renderDiagram(block) {
  const nodes = Array.isArray(block.nodes) ? block.nodes : [];
  if (!nodes.length) return `<div class="rk-empty">No diagram nodes provided.</div>`;
  const W = Math.max(520, nodes.length * 165);
  const H = 110;
  const nodeW = 132;
  const nodeH = 54;
  const gap = (W - 24 - nodes.length * nodeW) / Math.max(1, nodes.length - 1);
  const pos = new Map();

  const boxes = nodes.map((nd, i) => {
    const x = 12 + i * (nodeW + gap);
    const y = 26;
    pos.set(nd.id || nd.label, { x, y, cx: x + nodeW / 2, cy: y + nodeH / 2 });
    return `<g>
      <rect x="${x.toFixed(1)}" y="${y}" width="${nodeW}" height="${nodeH}" rx="10" fill="var(--card)" stroke="var(--border-strong)" stroke-width="1.4" />
      <text x="${(x + nodeW / 2).toFixed(1)}" y="${y + 24}" text-anchor="middle" class="rk-diag-title">${escHtml(String(nd.label || nd.id).slice(0, 18))}</text>
      ${nd.sub ? `<text x="${(x + nodeW / 2).toFixed(1)}" y="${y + 41}" text-anchor="middle" class="rk-axis-label">${escHtml(String(nd.sub).slice(0, 20))}</text>` : ""}
    </g>`;
  }).join("");

  const edges = (Array.isArray(block.edges) ? block.edges : []).map((ed) => {
    const fromId = Array.isArray(ed) ? ed[0] : ed.from;
    const toId = Array.isArray(ed) ? ed[1] : ed.to;
    const label = Array.isArray(ed) ? ed[2] : ed.label;
    const a = pos.get(fromId);
    const b = pos.get(toId);
    if (!a || !b) return "";
    const x1 = a.x + nodeW;
    const x2 = b.x;
    const y = a.cy;
    return `<g>
      <line x1="${x1.toFixed(1)}" y1="${y}" x2="${(x2 - 6).toFixed(1)}" y2="${y}" stroke="var(--link)" stroke-width="1.8" />
      <polygon points="${x2.toFixed(1)},${y} ${(x2 - 7).toFixed(1)},${y - 4} ${(x2 - 7).toFixed(1)},${y + 4}" fill="var(--link)" />
      ${label ? `<text x="${((x1 + x2) / 2).toFixed(1)}" y="${y - 7}" text-anchor="middle" class="rk-axis-label">${escHtml(label)}</text>` : ""}
    </g>`;
  }).join("");

  return `<div class="rk-chart-wrap"><svg viewBox="0 0 ${W} ${H}" class="rk-svg" role="img" aria-label="${escHtml(block.title || "Flow diagram")}">${edges}${boxes}</svg></div>`;
}

function renderTable(block, uid) {
  const cols = Array.isArray(block.columns) ? block.columns : [];
  const rows = Array.isArray(block.rows) ? block.rows : [];
  if (!cols.length) return "";
  const ths = cols.map((c, idx) => {
    const label = typeof c === "string" ? c : (c.label || c.key || `Col ${idx + 1}`);
    const align = typeof c === "object" && c.align === "right" ? ' class="num"' : "";
    return `<th${align}><button type="button" class="rk-sort-btn" data-table="${uid}" data-col="${idx}">${escHtml(label)} <span class="rk-sort-ind">⇅</span></button></th>`;
  }).join("");

  const trs = rows.map((row) => {
    const cells = cols.map((c, idx) => {
      const key = typeof c === "string" ? c : c.key;
      const val = Array.isArray(row) ? row[idx] : row[key];
      const align = typeof c === "object" && c.align === "right" ? ' class="num"' : "";
      return `<td${align}>${escHtml(val ?? "")}</td>`;
    }).join("");
    return `<tr>${cells}</tr>`;
  }).join("");

  return `<div class="rk-table-wrap"><table class="rk-table" id="tbl-${uid}"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`;
}

function renderSteps(block) {
  const items = Array.isArray(block.items) ? block.items : [];
  return `<ol class="rk-steps">${items.map((st, idx) => {
    const obj = typeof st === "string" ? { title: st, status: "done" } : st;
    const status = ["done", "active", "pending"].includes(obj.status) ? obj.status : "done";
    const mark = status === "done" ? "✓" : status === "active" ? "•" : String(idx + 1);
    return `<li class="rk-step rk-step-${status}"><span class="rk-step-dot">${mark}</span><div><div class="rk-step-title">${escHtml(obj.title || "")}</div>${obj.detail ? `<div class="rk-step-detail">${escHtml(obj.detail)}</div>` : ""}</div></li>`;
  }).join("")}</ol>`;
}

function renderCallout(block) {
  const tone = ["info", "success", "warning", "danger"].includes(block.tone) ? block.tone : "info";
  return `<div class="rk-callout rk-callout-${tone}">
    ${block.title ? `<div class="rk-callout-title">${escHtml(block.title)}</div>` : ""}
    <div class="rk-callout-body">${renderMarkdown(block.body || block.text || "")}</div>
  </div>`;
}

function renderBlock(block, state) {
  if (!block || typeof block !== "object") return "";
  const type = String(block.type || "markdown");
  state.uid += 1;
  const uid = state.uid;

  let inner = "";
  if (type === "metrics") inner = renderMetrics(block);
  else if (type === "chart") {
    const ct = String(block.chartType || "line");
    if (ct === "bar") inner = renderBarChart(block, uid);
    else if (ct === "donut" || ct === "pie") inner = renderDonutChart(block, uid);
    else inner = renderLineOrAreaChart(block, uid);
  } else if (type === "table") inner = renderTable(block, uid);
  else if (type === "diagram") inner = renderDiagram(block);
  else if (type === "steps") inner = renderSteps(block);
  else if (type === "callout") inner = renderCallout(block);
  else if (type === "grid") {
    const cols = Number(block.columns) === 3 ? 3 : 2;
    const kids = (Array.isArray(block.items) ? block.items : []).map((child) => renderBlock(child, state)).join("");
    return `<div class="rk-grid rk-grid-${cols}">${kids}</div>`;
  } else {
    inner = renderMarkdown(block.markdown || block.body || block.text || "");
  }

  if (type === "callout" && !block.card) return inner;
  const cardAttr = block.card === false ? "" : ' data-card="1"';
  const head = block.title || block.subtitle
    ? `<div class="rk-sec-head">${block.title ? `<h2 class="rk-sec-title">${escHtml(block.title)}</h2>` : ""}${block.subtitle ? `<span class="rk-sec-sub">${escHtml(block.subtitle)}</span>` : ""}</div>`
    : "";
  return `<section class="rk-section"${cardAttr}>${head}${inner}</section>`;
}

export function renderPageHtml(record, { shareUrl = "", dataUrl = "" } = {}) {
  const spec = typeof record.spec === "object" && record.spec ? record.spec : {};
  const title = record.title || spec.title || "Untitled Page";
  const summary = record.summary || spec.summary || "";
  const kind = (record.kind || spec.kind || "dashboard") === "doc" ? "doc" : "dashboard";
  const defaultTheme = (record.theme || spec.theme) === "dark" ? "dark" : "light";
  const width = ["column", "wide", "full"].includes(record.width || spec.width)
    ? (record.width || spec.width)
    : (kind === "doc" ? "column" : "wide");
  const blocks = Array.isArray(spec.blocks) ? spec.blocks : [];
  const state = { uid: 0 };
  const bodyHtml = blocks.map((b) => renderBlock(b, state)).join("\n");
  const updatedStr = record.updatedAt
    ? new Date(record.updatedAt).toISOString().replace("T", " ").slice(0, 16) + " UTC"
    : "";
  const safeSpecJson = JSON.stringify(spec)
    .replace(/</g, "\\u003c")
    .replace(/>/g, "\\u003e")
    .replace(/&/g, "\\u0026");

  return `<!DOCTYPE html>
<html lang="en" data-theme="${defaultTheme}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${escHtml(title)} — Pages</title>
<style>
  :root, [data-theme="light"] {
    color-scheme: light;
    --background: #ffffff;
    --foreground: #1c1c1c;
    --card: #f7f7f8;
    --card-border: #1c1c1c1a;
    --border-strong: #1c1c1c2e;
    --muted: #f2f2f2;
    --muted-fg: #1c1c1c9e;
    --faint-fg: #1c1c1c70;
    --link: #0b6dd3;
    --primary: #1c1c1c;
    --primary-fg: #fcfcfc;
    --success: #00854a;
    --warning: #aa6300;
    --danger: #cd2834;
    --grid: #1c1c1c12;
  }
  [data-theme="dark"] {
    color-scheme: dark;
    --background: #0a0a0a;
    --foreground: #f5f5f5;
    --card: #161618;
    --card-border: #f5f5f51a;
    --border-strong: #f5f5f530;
    --muted: #232326;
    --muted-fg: #f5f5f5a8;
    --faint-fg: #f5f5f57a;
    --link: #4d9bff;
    --primary: #f5f5f5;
    --primary-fg: #121212;
    --success: #00ba69;
    --warning: #e28600;
    --danger: #ff6463;
    --grid: #f5f5f514;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    background: var(--background);
    color: var(--foreground);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", sans-serif;
    line-height: 1.55;
    -webkit-font-smoothing: antialiased;
  }
  .rk-topbar {
    position: sticky; top: 0; z-index: 20;
    background: color-mix(in srgb, var(--background) 88%, transparent);
    backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--card-border);
    padding: 10px 20px;
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  }
  .rk-top-left, .rk-top-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .rk-brand { color: var(--muted-fg); text-decoration: none; font-size: 13px; font-weight: 500; }
  .rk-brand:hover { color: var(--foreground); }
  .rk-badge {
    font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: .04em;
    padding: 2px 8px; border-radius: 999px; background: var(--muted); color: var(--muted-fg);
    border: 1px solid var(--card-border);
  }
  .rk-btn {
    border: 1px solid var(--card-border); background: var(--muted); color: var(--foreground);
    padding: 6px 12px; border-radius: 8px; font: inherit; font-size: 13px; font-weight: 500;
    cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; gap: 6px;
  }
  .rk-btn:hover { border-color: var(--border-strong); }
  .rk-btn.primary { background: var(--primary); color: var(--primary-fg); border-color: transparent; }
  .rk-page { max-width: 780px; margin: 0 auto; padding: 28px 24px 64px; display: flex; flex-direction: column; gap: 18px; }
  .rk-page[data-width="wide"] { max-width: 1200px; }
  .rk-page[data-width="full"] { max-width: none; }
  .rk-header { display: flex; flex-direction: column; gap: 8px; padding-bottom: 14px; border-bottom: 1px solid var(--card-border); }
  .rk-title { margin: 0; font-size: 30px; line-height: 1.18; font-weight: 600; letter-spacing: -0.015em; }
  .rk-summary { margin: 0; font-size: 16px; color: var(--muted-fg); }
  .rk-meta { font-size: 12px; color: var(--faint-fg); display: flex; gap: 14px; flex-wrap: wrap; }
  .rk-grid { display: grid; gap: 16px; }
  .rk-grid-2 { grid-template-columns: repeat(auto-fit, minmax(310px, 1fr)); }
  .rk-grid-3 { grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); }
  .rk-section { min-width: 0; display: flex; flex-direction: column; gap: 12px; }
  .rk-section[data-card] {
    background: var(--card); border: 1px solid var(--card-border);
    border-radius: 14px; padding: 18px 20px; break-inside: avoid;
  }
  .rk-sec-head { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; flex-wrap: wrap; }
  .rk-sec-title { margin: 0; font-size: 16px; font-weight: 600; }
  .rk-sec-sub { font-size: 12px; color: var(--faint-fg); }
  .rk-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(165px, 1fr)); gap: 12px; }
  .rk-kpi { background: var(--background); border: 1px solid var(--card-border); border-radius: 12px; padding: 14px 16px; }
  .rk-kpi-label { font-size: 12px; color: var(--muted-fg); font-weight: 500; }
  .rk-kpi-val { font-size: 24px; font-weight: 600; letter-spacing: -0.02em; margin-top: 4px; font-variant-numeric: tabular-nums; }
  .rk-kpi-delta { font-size: 12px; margin-top: 4px; font-weight: 500; color: var(--muted-fg); }
  .rk-kpi-delta.success { color: var(--success); }
  .rk-kpi-delta.warning { color: var(--warning); }
  .rk-kpi-delta.danger { color: var(--danger); }
  .rk-kpi-delta.accent { color: var(--link); }
  .rk-kpi-sub { font-size: 11px; color: var(--faint-fg); margin-top: 2px; }
  .rk-chart-wrap { position: relative; width: 100%; }
  .rk-svg { width: 100%; height: auto; display: block; overflow: visible; }
  .rk-grid-line { stroke: var(--grid); stroke-width: 1; }
  .rk-axis-label { fill: var(--faint-fg); font-size: 11px; font-variant-numeric: tabular-nums; }
  .rk-bar-val { fill: var(--foreground); font-size: 11px; font-weight: 600; font-variant-numeric: tabular-nums; }
  .rk-ref-label { fill: var(--warning); font-size: 11px; font-weight: 600; }
  .rk-diag-title { fill: var(--foreground); font-size: 12px; font-weight: 600; }
  .rk-dot { cursor: pointer; transition: opacity .15s; }
  .rk-dot:hover { opacity: .82; }
  .rk-tip {
    position: absolute; pointer-events: none; background: var(--primary); color: var(--primary-fg);
    padding: 5px 9px; border-radius: 6px; font-size: 12px; font-weight: 500; white-space: nowrap;
    box-shadow: 0 4px 14px rgba(0,0,0,.22); transform: translate(-50%, -115%); z-index: 5;
  }
  .rk-legend { display: flex; flex-wrap: wrap; gap: 14px; margin-top: 8px; font-size: 12px; color: var(--muted-fg); }
  .rk-legend-item, .rk-donut-row { display: inline-flex; align-items: center; gap: 6px; }
  .rk-swatch { width: 10px; height: 10px; border-radius: 3px; flex-shrink: 0; }
  .rk-donut-layout { display: flex; align-items: center; gap: 22px; flex-wrap: wrap; }
  .rk-donut-svg-wrap { width: 190px; flex-shrink: 0; }
  .rk-donut-total { fill: var(--foreground); font-size: 20px; font-weight: 600; font-variant-numeric: tabular-nums; }
  .rk-donut-legend { display: flex; flex-direction: column; gap: 8px; flex: 1; min-width: 180px; }
  .rk-donut-row { justify-content: space-between; font-size: 13px; }
  .rk-donut-lbl { flex: 1; }
  .rk-donut-num { font-variant-numeric: tabular-nums; font-weight: 600; }
  .rk-table-wrap { overflow-x: auto; }
  .rk-table { width: 100%; border-collapse: collapse; font-size: 14px; font-variant-numeric: tabular-nums; }
  .rk-table th, .rk-table td { padding: 9px 10px; text-align: left; border-bottom: 1px solid var(--card-border); }
  .rk-table th.num, .rk-table td.num { text-align: right; }
  .rk-sort-btn { background: none; border: 0; padding: 0; color: var(--muted-fg); font: inherit; font-weight: 600; font-size: 12px; cursor: pointer; }
  .rk-steps { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 10px; }
  .rk-step { display: flex; gap: 10px; align-items: flex-start; }
  .rk-step-dot { width: 22px; height: 22px; border-radius: 999px; display: inline-flex; align-items: center; justify-content: center; font-size: 12px; font-weight: 600; background: var(--muted); border: 1px solid var(--border-strong); flex-shrink: 0; }
  .rk-step-done .rk-step-dot { background: color-mix(in srgb, var(--success) 16%, transparent); color: var(--success); border-color: var(--success); }
  .rk-step-active .rk-step-dot { background: color-mix(in srgb, var(--link) 18%, transparent); color: var(--link); border-color: var(--link); }
  .rk-step-title { font-weight: 500; font-size: 14px; }
  .rk-step-detail { font-size: 13px; color: var(--muted-fg); }
  .rk-callout { border-left: 3px solid var(--link); background: var(--card); border-radius: 10px; padding: 12px 16px; border-top: 1px solid var(--card-border); border-right: 1px solid var(--card-border); border-bottom: 1px solid var(--card-border); }
  .rk-callout-success { border-left-color: var(--success); }
  .rk-callout-warning { border-left-color: var(--warning); }
  .rk-callout-danger { border-left-color: var(--danger); }
  .rk-callout-title { font-weight: 600; margin-bottom: 4px; font-size: 14px; }
  .rk-md p, .rk-md ul, .rk-md ol, .rk-md pre, .rk-md blockquote { margin: 0.6em 0; }
  .rk-md > :first-child { margin-top: 0; }
  .rk-md > :last-child { margin-bottom: 0; }
  .rk-md strong { font-weight: 600; }
  .rk-md h1, .rk-md h2, .rk-md h3 { margin: 0.9em 0 0.35em; font-weight: 600; }
  .rk-md ul, .rk-md ol { padding-left: 1.4em; }
  .rk-md code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: .9em; background: var(--muted); padding: 1px 5px; border-radius: 5px; border: 1px solid var(--card-border); }
  .rk-md pre { background: var(--muted); border: 1px solid var(--card-border); padding: 12px; border-radius: 10px; overflow-x: auto; }
  .rk-md pre code { background: none; border: 0; padding: 0; }
  .rk-md a { color: var(--link); text-underline-offset: 2px; }
  .rk-print-foot { display: none; }
  @media print {
    @page { size: A4; margin: 14mm; }
    :root, [data-theme="dark"], [data-theme="light"] {
      color-scheme: light !important;
      --background: #ffffff !important;
      --foreground: #1c1c1c !important;
      --card: #f6f6f7 !important;
      --card-border: #d4d4d8 !important;
      --border-strong: #a1a1aa !important;
      --muted: #f4f4f5 !important;
      --muted-fg: #52525b !important;
      --faint-fg: #71717a !important;
      --grid: #e4e4e7 !important;
    }
    html, body { background: #ffffff !important; color: #1c1c1c !important; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    .no-print { display: none !important; }
    .rk-page { padding: 0; max-width: none !important; }
    .rk-section[data-card], .rk-kpi, .rk-callout, .rk-table-wrap { break-inside: avoid; }
    .rk-print-foot { display: block; margin-top: 24px; padding-top: 10px; border-top: 1px solid #d4d4d8; font-size: 11px; color: #52525b; }
  }
</style>
</head>
<body>
<header class="rk-topbar no-print">
  <div class="rk-top-left">
    <a class="rk-brand" href="/pages">← All Pages</a>
    <span class="rk-badge">${kind === "doc" ? "Document" : "Live Dashboard"}</span>
  </div>
  <div class="rk-top-actions">
    <button type="button" class="rk-btn" id="refreshBtn">Refresh</button>
    <button type="button" class="rk-btn" id="themeBtn">Theme</button>
    <button type="button" class="rk-btn" id="copyBtn">Copy link</button>
    <button type="button" class="rk-btn" id="jsonBtn">JSON</button>
    <button type="button" class="rk-btn primary" id="pdfBtn">Download PDF</button>
  </div>
</header>
<main class="rk-page" data-width="${escHtml(width)}">
  <header class="rk-header">
    <h1 class="rk-title">${escHtml(title)}</h1>
    ${summary ? `<p class="rk-summary">${escHtml(summary)}</p>` : ""}
    <div class="rk-meta">
      <span>Slug: <code>${escHtml(record.slug || "")}</code></span>
      ${record.authorBot ? `<span>By ${escHtml(record.authorBot)}</span>` : ""}
      ${updatedStr ? `<span>Updated ${escHtml(updatedStr)}</span>` : ""}
      <span>Version v${escHtml(record.version || 1)}</span>
    </div>
  </header>
  ${bodyHtml || '<section class="rk-section" data-card="1"><p class="rk-summary">This page has no blocks yet.</p></section>'}
  <footer class="rk-print-foot">${escHtml(title)} • ${escHtml(shareUrl || `/p/${record.slug || ""}`)} • Exported via AgentX Pages</footer>
</main>
<script type="application/json" id="pageSpecData">${safeSpecJson}</script>
<script>
(() => {
  const root = document.documentElement;
  document.getElementById("themeBtn")?.addEventListener("click", () => {
    root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
  });
  document.getElementById("pdfBtn")?.addEventListener("click", () => window.print());
  const copyBtn = document.getElementById("copyBtn");
  copyBtn?.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(window.location.href);
      copyBtn.textContent = "Copied!";
      setTimeout(() => { copyBtn.textContent = "Copy link"; }, 1800);
    } catch {
      copyBtn.textContent = "Copy URL from bar";
    }
  });
  document.getElementById("jsonBtn")?.addEventListener("click", () => {
    const raw = document.getElementById("pageSpecData")?.textContent || "{}";
    const blob = new Blob([raw], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "${escHtml((record.slug || "page") + ".json")}";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });
  const refreshBtn = document.getElementById("refreshBtn");
  const dataEndpoint = ${JSON.stringify(dataUrl || `/p/${record.slug || ""}/data.json`)};
  refreshBtn?.addEventListener("click", async () => {
    refreshBtn.disabled = true;
    refreshBtn.textContent = "Reloading…";
    try {
      const r = await fetch(dataEndpoint + window.location.search, { cache: "no-store" });
      if (r.ok) window.location.reload();
    } finally {
      refreshBtn.disabled = false;
      refreshBtn.textContent = "Refresh";
    }
  });
  // Interactive hover tooltips for SVG chart points / bars / slices
  document.querySelectorAll(".rk-chart-wrap").forEach((wrap) => {
    const tip = wrap.querySelector(".rk-tip");
    if (!tip) return;
    wrap.querySelectorAll(".rk-dot").forEach((el) => {
      el.addEventListener("mouseenter", () => {
        const rect = wrap.getBoundingClientRect();
        const er = el.getBoundingClientRect();
        tip.textContent = el.getAttribute("data-tip") || "";
        tip.style.left = (er.left - rect.left + er.width / 2) + "px";
        tip.style.top = (er.top - rect.top) + "px";
        tip.hidden = false;
      });
      el.addEventListener("mouseleave", () => { tip.hidden = true; });
    });
  });
  // Decimal-aware table sorting
  document.querySelectorAll(".rk-sort-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tbl = document.getElementById("tbl-" + btn.dataset.table);
      const col = Number(btn.dataset.col);
      if (!tbl || !tbl.tBodies[0]) return;
      const asc = btn.dataset.dir !== "asc";
      btn.dataset.dir = asc ? "asc" : "desc";
      const rows = Array.from(tbl.tBodies[0].rows);
      rows.sort((a, b) => {
        const av = (a.cells[col]?.textContent || "").trim();
        const bv = (b.cells[col]?.textContent || "").trim();
        const an = Number(av.replace(/[,%$]/g, ""));
        const bn = Number(bv.replace(/[,%$]/g, ""));
        const cmp = (Number.isFinite(an) && Number.isFinite(bn) && av !== "" && bv !== "")
          ? an - bn
          : av.localeCompare(bv, undefined, { numeric: true });
        return asc ? cmp : -cmp;
      });
      rows.forEach((r) => tbl.tBodies[0].appendChild(r));
    });
  });
})();
</script>
</body>
</html>`;
}
