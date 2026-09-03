# PC-automation — CasinoPlus Automation Pipeline

Unattended, scheduled end-to-end automation for the CasinoPlus web app. Every
2 hours it drives a real Chrome browser and a real Android phone through
sign-up/login, deposit (Top Up via GCash), withdrawal, and customer-support
(Live Chat + Callback) test cases, records the whole run on video, fills in the
team's results spreadsheet, and posts a report card to a Lark group chat.

A companion visual walkthrough of the flow below is in
[`flowchart.html`](flowchart.html) — open it in a browser.

## Why it's built this way (the short version)

| Problem | Solution used here |
|---|---|
| CasinoPlus is behind a Cloudflare bot challenge | [`SeleniumBase`](https://github.com/seleniumbase/SeleniumBase)'s `sb_cdp.Chrome()` drives a **real, installed Google Chrome** (not a bundled/headless browser) and can auto-solve or GUI-click the Cloudflare Turnstile |
| Need precise, fast DOM interaction on top of that same browser | [`Playwright`](https://playwright.dev/) connects **over the same CDP endpoint** SeleniumBase already opened (`connect_over_cdp`), so both libraries drive one shared Chrome tab |
| OTP login and the deposit step need a **real phone number and a real GCash app** | An Android phone stays plugged in (or paired wirelessly) and is driven via `adb` — reading SMS for the OTP, tapping through GCash's UI, pushing the payment QR image into its storage |
| Reviewers need to see what happened on the phone too, not just the browser | [`scrcpy`](https://github.com/Genymobile/scrcpy) mirrors the phone screen onto the Mac; `window_utils.py` arranges the browser (left ~75%) and the scrcpy window (right ~25%) side by side before recording |
| Every run needs a video + a paper trail | `ffmpeg` records the whole run to `.mp4`; `lark_bot.py` uploads it and updates the day's results spreadsheet in Lark Drive |
| A DOM selector can go stale even when the feature still genuinely works | `ai_verify.py` shells out to the locally-authenticated `claude -p` CLI as a **second opinion** on a screenshot before a step is marked FAIL |
| The team works in 2-hour shifts | `launchd` fires `run.sh` on the hour, every 2 hours, matching the shift slots baked into `sheet_updater.py` |

## How a run actually works

`run.sh` is the entry point (run manually, or fired by `launchd` on schedule). One run does, in order:

1. **Lock check** — refuses to start if another run's lock file (`downloaded_files/automation.lock`) is still held by a live PID, so two runs never fight over the same Chrome/phone/report file at once.
2. **Start recording** — `screen_recorder.py start` launches `ffmpeg` against the configured display (`RECORDING_SCREEN_INDEX`).
3. **`visit_site.py`** — a browser warm-up/sanity check: opens a page, types a URL into the address bar to show the autocomplete dropdown, navigates, and confirms an HTTP 200.
4. **`main.py`** — logs in via **phone number + OTP**: opens the CasinoPlus login popup, solves the Cloudflare challenge, submits the phone number, requests a code, then `otp_helper.py` polls the phone's SMS inbox over `adb` until a new 4-digit code appears and types it in.
5. **`script.py`** — the main test suite, run in one continuous browser + phone session:
   - Password login (fresh session), Cloudflare solve, popup/announcement cleanup.
   - **Callback**: opens the support widget, requests a callback with the account's phone number, solves the captcha, confirms.
   - **Live Agent Chat**: switches to the Live Agent tab, waits for the third-party chat widget iframe to load, sends a test message and an image attachment.
   - **Top Up (deposit)**: opens the Top Up modal, picks an amount, selects GCash, opens the payment QR in a popup, screenshots it, pushes that image onto the phone's storage over `adb push`, opens the GCash app, logs in with the MPIN if needed, scans the QR from the gallery, confirms the payment, closes GCash.
   - **Transaction history check**: back on CasinoPlus, filters the account's transaction history to "Top Up" and confirms a Success record — falling back to `ai_verify_screenshot()` if the status text isn't where expected.
   - **Withdrawal**: requests a max-amount withdrawal, confirms twice, then polls (reloading the page) for up to ~20–25 minutes for the status to flip to Success, screenshots the final result — again with an AI-verifier fallback on timeout.
   - Every step's PASS/FAIL is recorded in an in-memory map keyed to the results spreadsheet's row numbers, then written to `downloaded_files/last_run_results.json` for the next stage to pick up.
6. **Cleanup (always runs, success or failure)** — stops the recorder, then runs `lark_bot.py`, which:
   - Reads `last_run_results.json` for the real per-row PASS/FAIL results and any error notes.
   - `sheet_updater.py` opens (or creates from `larkdrive/PC_Web Template Copy.xlsx`) today's `larkdrive/PC_Web_YYYY-MM-DD.xlsx`, finds the tab for the current 2-hour shift, and fills in start/end time and every test-case result (Manual EKYC rows are deliberately left blank — a human still does that part).
   - Uploads the recording to the Lark Drive **recordings** folder and the day's spreadsheet to the **reports** folder (converted to a native Lark Sheet; reruns on the same day replace, rather than duplicate, that day's sheet — tracked in `downloaded_files/lark_report_state.json`).
   - Posts a report card to the Lark group chat with links to the video, the sheet, and a reminder to do Manual EKYC.
7. Removes the lock file.

## Project files

| File | Role |
|---|---|
| `run.sh` | Orchestrator: lock file, recorder, runs the 3 scripts below in order, always reports the outcome |
| `setup.sh` | One-time automated setup for a fresh Mac (see below) |
| `SETUP.md` | Deep-dive reference: dependency install details, ADB pairing (USB + wireless), macOS permission grants |
| `visit_site.py` | Warm-up browser check before the real flow starts |
| `main.py` | Phone + OTP login flow |
| `script.py` | The full test suite: password login, callback, live chat, top up/GCash, withdrawal |
| `otp_helper.py` | Polls the phone's SMS inbox via `adb` for the OTP |
| `ai_verify.py` | Screenshot-based fallback verifier via the `claude -p` CLI |
| `window_utils.py` | Detects monitor bounds (via `Quartz`) and arranges the browser + scrcpy windows for recording |
| `screen_recorder.py` | Starts/stops the `ffmpeg` screen recording |
| `sheet_updater.py` | Fills the day's shift tab in the results Excel workbook |
| `lark_bot.py` | Lark API client: token auth, file upload (incl. chunked upload + Sheet conversion), group chat notification card |
| `debug_sms.py` | Manual one-off utility to dump the phone's raw SMS inbox via `adb` — not part of the pipeline |
| `topup.py`, `withdraw.py`, `callback_livechat.py` | Earlier single-flow prototypes from before `script.py` combined everything into one session — kept for reference, not invoked by `run.sh` |
| `.env` / `.env.example` | Credentials and per-machine config (see table below) |
| `larkdrive/PC_Web Template Copy.xlsx` | Master results spreadsheet template, copied fresh for each new day |
| `downloaded_files/` | Runtime state: lock file, last run's results JSON, Lark report state, launchd logs |
| `recordings/` | Local `.mp4`s (only today's are kept locally; older ones live in Lark Drive) |

## Setting up on a new Mac

This has only ever been run on macOS (it depends on `launchd`, `Quartz`/AppleScript
window positioning, and Homebrew casks).

1. **Clone the repo** somewhere *outside* `~/Desktop`, `~/Documents`, `~/Downloads`
   (e.g. `~/PC-automation`) — those folders are TCC-protected and need an extra
   Full Disk Access grant otherwise. See `SETUP.md` §5 if you can't avoid it.
2. **Run the automated setup**:
   ```bash
   ./setup.sh
   ```
   This installs Homebrew (if missing), `ffmpeg` + `android-platform-tools` (adb)
   + `scrcpy` + Google Chrome, creates the Python venv, installs
   `requirements.txt`, installs Playwright's Chromium, copies `.env.example` →
   `.env`, and generates a `launchd` plist pointing at *this* machine's actual
   path. It prints a checklist at the end for everything it can't automate.
3. **Fill in real values in `.env`** (see table below).
4. **Pair the Android phone** and **grant the three macOS permissions**
   (Full Disk Access, Screen Recording, Accessibility) — both steps are
   deliberately manual (macOS blocks scripting them) and are covered in full,
   with troubleshooting, in **`SETUP.md`**.
5. **Test manually**: `./run.sh` — watch it complete one full cycle cleanly
   before scheduling anything.
6. **Load the scheduler**:
   ```bash
   launchctl load ~/Library/LaunchAgents/com.pcweb.automation.plist
   ```
   It's already configured (by `setup.sh`) to fire on the hour, every 2 hours,
   around the clock.

### `.env` reference

| Variable | Where it comes from |
|---|---|
| `USERNAME`, `PASSWORD` | The CasinoPlus test account's login phone number and password |
| `GCASH_MPIN` | The test GCash account's 6-digit MPIN, used to unlock the app if it isn't already logged in |
| `IMAGE_PATH` | Path to an image file sent as the Live Chat attachment |
| `LARK_APP_ID`, `LARK_APP_SECRET` | From a **custom app** created in the [Lark Developer Console](https://open.larksuite.com/app) — needs Drive (file/sheet), Wiki, and IM (chat message) permission scopes |
| `LARK_CHAT_ID` | The target group chat's ID (`oc_...`) — the app must be added as a bot member of that chat first |
| `LARK_RECORDINGS_FOLDER_TOKEN` / `LARK_REPORT_FOLDER_TOKEN` | Folder (or Wiki node) tokens for where videos vs. spreadsheets get uploaded — visible in that folder's URL in Lark Drive/Wiki |
| `LARK_DOMAIN` | Your Lark tenant's domain (e.g. `yourcompany.larksuite.com`), used to build clickable links in the notification card |
| `LARK_EKYC_URL` | Link to the team's Manual EKYC testing instructions, included in the report card |
| `RECORDING_SCREEN_INDEX` | Which display `ffmpeg`/window positioning should use: `0` = built-in, `1`/`2`/... = external monitors in connection order |

Never commit `.env` — it's already in `.gitignore`.
