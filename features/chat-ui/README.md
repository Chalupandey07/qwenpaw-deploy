# Chat UI — Rakazo Look (`features/chat-ui/`)

Additive CSS theme pack and safe installer bringing [elie222/rakazo](https://github.com/elie222/rakazo)'s clean dark/light surface palette, user message bubbles, composer ring focus, and `.rk-chat-markdown` editorial typography to the QwenPaw console **without removing or hiding any existing control**.

## Deployment Status & Honest Scope

- **Pages reverse proxy rule (`harness-rebrand.mjs` / `T114`):** `pages/public/_worker.js` does not inject CSS/HTML into upstream console HTML.
- **Included now & verified locally:**
  - `features/chat-ui/rakazo-chat.css` — additive stylesheet guaranteed by `features/chat-ui/test_chat_ui.mjs` to preserve every existing control (`0` `display:none` / `visibility:hidden` rules).
  - `features/chat-ui/rakazo-chat-preview.html` — offline interactive preview in light & dark mode with all QwenPaw controls (`Model`, `Smart Mode`, `Thinking` levels, `Tools`, `Attach`, `Interrupt & send`, `Computer`, `Vault`, `Pages`, `Settings`).
  - `features/chat-ui/apply_chat_theme.py` — idempotent installer for `qwenpaw-source/` once Muse's VM / container image rebuild window is open:

```bash
python3 features/chat-ui/apply_chat_theme.py --source /path/to/qwenpaw-source --apply
```
