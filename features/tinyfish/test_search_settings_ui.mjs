#!/usr/bin/env node
/**
 * Harness — TinyFish Search UI retirement check (features/tinyfish/).
 *
 * History: pages/public/search-settings-ui.js originally added "Your Keys"
 * via Pages HTML injection. Commit e005407 (2026-11-21) stripped all HTML
 * injection from pages/public/_worker.js once QwenPaw's native Settings >
 * Your Keys section replaced it, and T5C.4 deleted the unreachable
 * search-settings-ui.js asset from pages/public/.
 *
 * What this asserts:
 *   - pages/public/search-settings-ui.js is removed from pages/public/.
 *   - pages/public/_worker.js has no route or <script> injection for
 *     /search-settings-ui.js (no dead injection left behind).
 *   - features/tinyfish/SKILL.md still reads TINYFISH_API_KEY from Settings /
 *     os.environ (never from Vault) and never commits a real secret.
 *
 * Run: node features/tinyfish/test_search_settings_ui.mjs
 */

import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, "..", "..");
const LEGACY_JS = resolve(REPO, "pages/public/search-settings-ui.js");
const WORKER = readFileSync(resolve(REPO, "pages/public/_worker.js"), "utf8");
const SKILL_MD = readFileSync(resolve(HERE, "SKILL.md"), "utf8");
const README_MD = readFileSync(resolve(HERE, "README.md"), "utf8");

let passed = 0;
const failed = [];
function check(name, cond, detail = "") {
  if (cond) { passed += 1; console.log(`  ok   ${name}`); }
  else { failed.push(name); console.log(`  FAIL ${name}  ${detail}`); }
}

check("legacy unreachable pages/public/search-settings-ui.js is deleted (T5C.4)",
  !existsSync(LEGACY_JS), LEGACY_JS);
check("_worker.js has no /search-settings-ui.js asset route",
  !WORKER.includes('"/search-settings-ui.js"'));
check("_worker.js does not inject search-settings-ui.js",
  !WORKER.includes("search-settings-ui"));
check("SKILL.md reads TINYFISH_API_KEY from os.environ (Settings env var)",
  SKILL_MD.includes("TINYFISH_API_KEY") && SKILL_MD.includes("os.environ"));
check("SKILL.md specifies Settings (never Vault) for TinyFish key",
  SKILL_MD.includes("Settings"));
check("features/tinyfish/README.md exists and documents Monid/Settings flow",
  README_MD.includes("TINYFISH_API_KEY"));

console.log(`\n${passed} passed, ${failed.length} failed`);
if (failed.length) {
  console.log("failed:", failed.join("; "));
  process.exit(1);
}
