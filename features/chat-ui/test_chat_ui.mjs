#!/usr/bin/env node
/**
 * Test harness — Rakazo Chat UI theme + installer + Zero-Removed-Options invariant.
 * Run: node features/chat-ui/test_chat_ui.mjs
 */

import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const css = readFileSync(resolve(HERE, "rakazo-chat.css"), "utf8");
const preview = readFileSync(resolve(HERE, "rakazo-chat-preview.html"), "utf8");
const modelSelectorTsx = readFileSync(resolve(HERE, "ModelSelector.tsx"), "utf8");

let passed = 0;
const failed = [];
function check(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  ok   ${name}`); }
  else { failed.push(name); console.log(`  FAIL ${name}  ${detail}`); }
}

console.log("1. Rakazo design tokens, grouped model selector, & mobile rules");
for (const token of ["#0a0a0a", "#1884fc", "#3e3e3e", "#232323", "#ffffff", "#1c1c1c", "--rk-chat-user", "--rk-sidebar", "--rk-ring", ".rk-chat-markdown", ".rk-model-trigger", ".rk-model-popover", "min-height: 44px"]) {
  check(`CSS includes token/class ${token}`, css.includes(token));
}
check("ModelSelector.tsx groups models + embeds Thinking pills", modelSelectorTsx.includes("providerId") && modelSelectorTsx.includes("rk-thinking-pills") && modelSelectorTsx.includes("XHigh"));
check("semibold bold override (font-weight: 600)", css.includes("font-weight: 600;"));
check("zero display:none rules (zero options removed)", !/display\s*:\s*none/i.test(css));
check("zero visibility:hidden rules", !/visibility\s*:\s*hidden/i.test(css));
check("zero opacity:0 rules", !/opacity\s*:\s*0(?:\s*;|$)/im.test(css));
check("no setInterval or external CDN URLs", !css.includes("setInterval") && !/https?:\/\//i.test(css) && !/https?:\/\//i.test(preview));

console.log("2. Interactive preview preserves 100% of QwenPaw options");
for (const opt of ["Smart Mode", "Thinking: Default", "XHigh", "Interrupt &amp; send", "Attach", "Tools / MCP", "Model", "Computer", "Vault", "Pages", "Settings", "Rest Machine"]) {
  check(`preview exposes option '${opt}'`, preview.includes(opt));
}

console.log("3. Non-destructive apply_chat_theme.py CLI on React source fixture");
const tmp = mkdtempSync(join(tmpdir(), "qwenpaw-chat-ui-"));
try {
  mkdirSync(join(tmp, "src"), { recursive: true });
  writeFileSync(join(tmp, "src", "index.css"), "body { margin: 0; }\n");
  writeFileSync(join(tmp, "src", "ChatComposer.tsx"), "<Toolbar><SmartMode/><ThinkingSelect/><Send/></Toolbar>\n");

  const pyBin = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
  const runPy = (args) => spawnSync(pyBin, [resolve(HERE, "apply_chat_theme.py"), "--source", tmp, ...args], { encoding: "utf8" });
  const rApply = runPy(["--apply"]);
  check("apply exits 0", rApply.status === 0, rApply.stderr || rApply.stdout);
  check("check exits 0 after apply", runPy(["--check"]).status === 0);
  check("index.css imports rakazo-chat.css", readFileSync(join(tmp, "src", "index.css"), "utf8").includes('@import "./rakazo-chat.css"'));
  check("ChatComposer.tsx untouched (zero options altered)", readFileSync(join(tmp, "src", "ChatComposer.tsx"), "utf8").includes("<SmartMode/><ThinkingSelect/><Send/>"));
  check("revert exits 0 cleanly", runPy(["--revert"]).status === 0 && runPy(["--check"]).status === 1);

  // Also test real qwenpaw-source layout (console/src/styles/rakazo-chat.css)
  mkdirSync(join(tmp, "console", "src", "styles"), { recursive: true });
  writeFileSync(join(tmp, "console", "src", "App.tsx"), 'import "./styles/rakazo-chat.css";\n');
  check("apply on console/src layout exits 0", runPy(["--apply"]).status === 0);
  check("console/src/styles/rakazo-chat.css updated cleanly", readFileSync(join(tmp, "console", "src", "styles", "rakazo-chat.css"), "utf8").includes(".rk-model-trigger"));
} finally {
  rmSync(tmp, { recursive: true, force: true });
}

console.log(`\n${passed} passed, ${failed.length} failed`);
process.exit(failed.length === 0 ? 0 : 1);
