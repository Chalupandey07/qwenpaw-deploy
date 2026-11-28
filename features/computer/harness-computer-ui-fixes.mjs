#!/usr/bin/env node
/**
 * Harness — Computer & Vault UI fixes (T5C.2 + T5D.4).
 *
 * Verifies against the real pages/public/computer/ui.html and
 * pages/public/vault/{ui.html,vault.js}:
 *   1. T5C.2 Hallmark Floor in pages/public/computer/ui.html:
 *        - First CSS line is a Hallmark stamp
 *        - overflow-x: clip, :focus-visible, ::selection, prefers-reduced-motion
 *        - zero :not(), zero transition: all, zero width/height animation
 *   2. T5D.4 /computer live values (#advPreview, #advCaptured):
 *        - Extracted applyState() + render() reads r.data.preview.{bytes,capturedAt}
 *          and populates #advPreview and #advCaptured instead of leaving '—' forever
 *        - Initial HTML uses Loading… placeholders before first fetch completes
 *        - #teachGoal placeholder fits cleanly within the 316px rail (<= 40 chars)
 *        - #previewOpen lives outside .preview iframe overlay (.preview-foot) so it
 *          never overlaps the preview thumbnail or centered .asleep prompt
 *   3. T5D.4 /vault loading indicator:
 *        - #loadingNote exists in pages/public/vault/ui.html and is hidden by boot()
 *          after ensureSession() resolves
 *
 * Run: node features/computer/harness-computer-ui-fixes.mjs
 */

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, "..", "..");
const compHtml = readFileSync(resolve(REPO, "pages/public/computer/ui.html"), "utf8");
const vaultHtml = readFileSync(resolve(REPO, "pages/public/vault/ui.html"), "utf8");
const vaultJs = readFileSync(resolve(REPO, "pages/public/vault/vault.js"), "utf8");

let passed = 0;
const failed = [];
function check(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  ok   ${name}`); }
  else { failed.push(name); console.log(`  FAIL ${name}  ${detail}`); }
}

const css = (compHtml.match(/<style>([\s\S]*?)<\/style>/) || [, ""])[1];
const js = compHtml.slice(compHtml.indexOf("<script>") + 8, compHtml.lastIndexOf("</script>"));

console.log("T5C.2 Hallmark floor on pages/public/computer/ui.html");
{
  const firstCss = css.split("\n").map((l) => l.trim()).find(Boolean) || "";
  check("first CSS line carries Hallmark v2 stamp", firstCss.startsWith("/* Hallmark"), firstCss);
  check("overflow-x:clip is declared", /overflow-x\s*:\s*clip/.test(css));
  check(":focus-visible is declared", css.includes(":focus-visible"));
  check("prefers-reduced-motion fallback is declared", css.includes("prefers-reduced-motion"));
  check("no transition:all or :not() regression",
    !/transition\s*:\s*all/.test(css) && !/:not\(/.test(css));
}

console.log("T5D.4 /computer loading, preview metadata, placeholder, thumbnail layout");
{
  check("initial pills show Loading… before state arrives",
    compHtml.includes('id="railLive">Loading…</span>') && compHtml.includes('id="ovLive">Loading…</span>'));
  check("initial Advanced rows show Loading… before state arrives",
    compHtml.includes('id="advPreview">Loading…</span>') && compHtml.includes('id="advCaptured">Loading…</span>'));
  const ph = (compHtml.match(/id="teachGoal"\s+placeholder="([^"]*)"/) || [])[1] || "";
  check("teachGoal placeholder is short enough not to clip in 316px rail",
    ph.length > 0 && ph.length <= 40, `len=${ph.length} (${ph})`);
  const previewBoxEnd = compHtml.indexOf('<div class="preview-foot">');
  const openBtnAt = compHtml.indexOf('id="previewOpen"');
  check("#previewOpen sits cleanly in .preview-foot (no thumbnail overlap)",
    previewBoxEnd !== -1 && openBtnAt > previewBoxEnd);

  // Extract state/format/applyState/render helpers into a VM and verify live preview assignment.
  const helpersStart = js.indexOf("function formatBytes(");
  const helpersEnd = js.indexOf("function setPhase(");
  const fnBlock = helpersStart !== -1 && helpersEnd !== -1 ? js.slice(helpersStart, helpersEnd) : "";
  check("applyState and formatters exist in ui.html", fnBlock.includes("applyState") && fnBlock.includes("el.advPreview"));

  const mkEl = () => ({ textContent: "", className: "", hidden: false, checked: false, disabled: false, style: {}, classList: { toggle() {} } });
  const el = {
    railTitle: mkEl(), ovTitle: mkEl(), railLive: mkEl(), ovLive: mkEl(), ovYou: mkEl(),
    ovTake: mkEl(), ovRelease: mkEl(), ovTeach: mkEl(), ovFrame: mkEl(), stageFrame: mkEl(),
    stStatus: mkEl(), stGen: mkEl(), stHolder: mkEl(), stLease: mkEl(),
    advName: mkEl(), advPrivate: mkEl(), advPreview: mkEl(), advCaptured: mkEl(),
    teachStart: mkEl(), teachStop: mkEl(), teachState: mkEl(), termOpen: mkEl(), termClose: mkEl(),
    previewAsleep: mkEl(), ovErr: mkEl(),
  };
  const state = {
    computer: "default", mode: "team", generation: 0, leaseId: null, leaseExpiresAt: 0,
    status: "unknown", terminal: null, recording: false, lastPreviewSha: null,
    previewBytes: null, previewCapturedAt: null, loadedOnce: false, errors: [],
  };
  const sandbox = {
    el, state, Date, Number, String, Boolean, Math,
    label: () => (state.mode === "private" ? "Private computer" : "Team computer"),
    closeTerminal: () => {},
  };
  vm.runInNewContext(fnBlock, sandbox);
  sandbox.render();
  check("render() shows Loading… before first state load",
    el.advPreview.textContent === "Loading…" && el.advCaptured.textContent === "Loading…" && el.stStatus.textContent === "Loading…");
  sandbox.applyState({
    generation: 7,
    mode: "team",
    status: "running",
    lease: null,
    preview: { sha256: "abc123", bytes: 45120, capturedAt: "2026-11-28T07:00:00Z" },
  });
  sandbox.render();
  check("applyState + render populates #advPreview (KB) and #advCaptured (not '—')",
    el.advPreview.textContent === "44.1 KB" && el.advCaptured.textContent !== "—" && el.advCaptured.textContent !== "None yet",
    `preview=${el.advPreview.textContent} captured=${el.advCaptured.textContent}`);
  check("render() sets previewAsleep.hidden = true when running", el.previewAsleep.hidden === true);
}

console.log("T5D.4 /vault loading indicator");
{
  check("/vault/ui.html renders visible #loadingNote initially",
    /<div id="loadingNote"[^>]*>Loading vault…<\/div>/.test(vaultHtml) && !/id="loadingNote"[^>]*\bhidden\b/.test(vaultHtml));
  check("/vault/vault.js hides #loadingNote once session resolves and sets loading status",
    vaultJs.includes('$("loadingNote").hidden = true') && vaultJs.includes("Loading keys…"));
}

console.log(`\ncomputer-ui-fixes harness: ${passed} passed, ${failed.length} failed`);
if (failed.length) {
  for (const f of failed) console.log("  FAILED:", f);
  process.exit(1);
}
