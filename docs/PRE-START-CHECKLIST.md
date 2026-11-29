# Pre-start checklist — before starting qwenpaw (or waking/starting a machine)

**Source:** InstaBox Support (Can Lyu), 2026-11-29. The check is process-name
based: any RUNNING process whose program or path names the legacy browser
brand pauses the sandbox. A copy installed on disk does not count; API access
does not count. A notice stays in force 7 DAYS (a repeat inside it pauses at
once); a further pause can DISABLE the account. Do NOT start qwenpaw until
every step below passes. Record the output of each step.

## Step 1 — Docker container's restart policy (source 1)
- Confirm `instabox/docker-compose.yml` has `restart: always` (intentional —
  the console must autostart). Confirm the image tag matches the running
  container (`qwenpaw-agentx:2.3.0-source12`).
- Confirm the container does NOT start a browser binary: the supervisord
  template (`instabox/supervisord.conf.template`) runs only `dbus` + `app`
  (the console); `xvfb`/`xfce4` are autostart=false. The console's Playwright
  uses Chromium (`PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium`) —
  InstaBox explicitly allows Chromium via Playwright. No change needed here.
- Confirm `instabox/qwenpaw.service` is the unit that starts the container
  (`ExecStart=/usr/bin/docker compose up -d`, `WantedBy=multi-user.target`).

## Step 2 — Agent image's autostart + browser server autostart (source 2)
- Confirm the browser-server autostart user service
  (`~/.config/systemd/user/aicontrol-browser.service`) points at the renamed
  binary: `AICONTROL_EXECUTABLE=/data/home/aicontrol/browser/aicontrol-bin`
  (`152.0.4 / beta.30`). No `ExecStart`, path, or environment in the unit may
  contain the old brand name. If it still points at the old cache path,
  update it or disable it (`systemctl --user disable aicontrol-browser.service`)
  before starting qwenpaw. Record the check output.
- Confirm the bridge service (`features/computer/aicontrol-bridge.service`
  once confirmed against the live machine) is the renamed unit, points at
  `/data/home/aicontrol/bridge/bridge.py` and the renamed browser, and uses
  `AICONTROL_BRIDGE_TOKEN`. Confirm the system-vs-user location and exact
  `ExecStart` against the live machine before relying on this step.

## Step 3 — Computer feature's browser setting (source 3)
- Confirm the Computer feature's browser is the renamed browser
  (`aicontrol-browser` server on 9377, bridge on 8899) — see
  `features/computer/AICONTROL-INSTALL.md`.
- Confirm the desktop default is `aicontrol.desktop`
  (`DISPLAY=:1 xdg-settings get default-web-browser` -> `aicontrol.desktop`).
- Confirm the desktop autostart folder is empty
  (`ls /data/home/.config/autostart/` -> empty) and the XFCE panel launcher
  has no browser entry.

## Step 4 — Live process check (the proof — REQUIRED, last step)
- With the machine running and the console up, run:
  `ps aux`; `ls -l /proc/*/exe`; `tr '\0' ' ' < /proc/<pid>/cmdline` for
  every browser/node/bridge PID.
- Confirm ZERO case-insensitive matches for the old brand name in any running
  process program name, path, or open file path. Record the exact output.
- Only after this step passes is it safe to call the browser proven against
  InstaBox's check. A grep of the repo is NOT proof.

## Step 5 — Do not start if any step fails
- If any step fails, STOP. Fix it, re-run the checklist from step 1, and do
  not start qwenpaw until all steps pass. Do not wake the test machine or
  start the main machine without Rohan's explicit go-ahead.
