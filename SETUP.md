# Setup Guide

How the dependencies for this project were installed, and how to reconnect the
Android phone via ADB after a reboot, cable swap, or setting up on a new Mac.

## 1. Homebrew (package manager for macOS)

Everything below (`ffmpeg`, `adb`, `scrcpy`, Chrome) gets installed through
Homebrew. Check if it's already installed:
```bash
which brew
```
If nothing prints, install it:
```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

## 2. System dependencies

Installed with:
```bash
brew install ffmpeg android-platform-tools scrcpy
brew install --cask google-chrome
```

What each one is for:
| Package | Used for |
|---|---|
| `ffmpeg` | `screen_recorder.py` uses it to record the screen during each run |
| `android-platform-tools` | Provides `adb` - controls the Android phone (tap, type, read screen, install/launch apps) |
| `scrcpy` | Mirrors the phone's screen onto the Mac display, so the recording shows what's happening on the phone too |
| Google Chrome | The actual browser SeleniumBase/Playwright drive - not a bundled browser, your real installed Chrome |

Verify each installed correctly:
```bash
ffmpeg -version
adb --version
scrcpy --version
```

### How ADB specifically gets installed, and what its "service" actually is

There's no separate "install adb" step - `adb` comes bundled inside the
`android-platform-tools` Homebrew cask. Installing that one package is all
that's needed:
```bash
brew install android-platform-tools
```

This puts the binary at `/opt/homebrew/bin/adb` (Apple Silicon Macs),
symlinked from the actual versioned install under
`/opt/homebrew/Caskroom/android-platform-tools/<version>/`. Check exactly
what's installed and confirm it's current:
```bash
adb version
# Android Debug Bridge version 1.0.41
# Version 37.0.1-15733141
# Installed as /opt/homebrew/bin/adb

brew info android-platform-tools    # shows the latest available version to compare against
```

**There's no separate ADB service to install or enable.** What people call
"the ADB service" is just `adb`'s own background server process, which it
spins up automatically the first time any `adb` command runs - you'll see
this exact output the first time in a fresh shell:
```
* daemon not running; starting now at tcp:5037
* daemon started successfully
```
That daemon listens locally on `tcp:5037` and is what actually holds the
connection to your phone open. It's not a `launchd` service, doesn't need
`brew services start`, and isn't configured anywhere - it just exists for as
long as something needs it, and restarting it is just:
```bash
adb kill-server && adb start-server
```

## 3. Python environment

```bash
cd ~/PC-automation
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
playwright install chromium
```

`requirements.txt` is a pinned snapshot (`pip freeze`) of every package this
project actually uses - `playwright`, `seleniumbase`, `python-dotenv`,
`requests`, `openpyxl`, `pyautogui`, and the `pyobjc` packages
(`window_utils.py` uses `Quartz`/`AppKit` to find monitor positions).

The `playwright install chromium` step is separate from installing Chrome
above - Playwright downloads its **own** browser binary for
`visit_site.py`'s `p.chromium.launch(...)` call, distinct from the system
Chrome that SeleniumBase drives.

**All of the above (steps 1-3) is exactly what `./setup.sh` automates** -
run that instead of typing these commands by hand, unless you specifically
want to understand or customize one piece.

## 4. Connecting the Android phone via ADB

### First-time setup on the phone

**Stock Android / Pixel / Samsung:**
1. Settings → About Phone → tap **Build Number** 7 times in a row (this unlocks Developer Options)
2. Settings → System → **Developer Options** → enable **USB debugging**

**Xiaomi / Redmi (MIUI or HyperOS)** — both paths above are in different places:
1. Settings → **About phone** → tap **OS version** 7 times (labelled **MIUI version** on MIUI 14
   and older). The phone currently in use is a Redmi 13C on HyperOS `V816` / Android 14.
2. Settings → **Additional settings** → **Developer options** → enable **USB debugging**.
   It is *not* under Settings → System on MIUI.
3. **USB debugging (Security settings)** is a separate Xiaomi-only toggle that gates *simulating
   input* over adb, and enabling it demands a signed-in Mi account, an inserted SIM, and mobile
   data. Test whether you actually need it before going through that — on the Redmi 13C
   (HyperOS V816) plain `input` already works with it **off**:
   ```bash
   adb shell input keyevent KEYCODE_SLEEP; sleep 2; adb shell dumpsys power | grep -m1 mWakefulness
   adb shell input keyevent KEYCODE_WAKEUP; sleep 2; adb shell dumpsys power | grep -m1 mWakefulness
   ```
   If `mWakefulness` flips `Asleep` → `Awake`, simulated input works and you can leave the toggle
   off. If it never changes, that toggle is what's blocking you.
4. Two MIUI-specific settings this pipeline needs, because a run is 25-40 min unattended:
   - Screen lock set to **None** (Settings → Passwords & security → Screen lock) and Developer
     options → **Stay awake**. Nothing in the automation can unlock a locked screen.
   - Settings → Apps → Manage apps → **GCash** → Battery saver **No restrictions** + **Autostart**
     on, or MIUI can kill GCash between the QR push and the payment confirm.

### Verifying a newly-swapped phone

The GCash coordinate fallbacks in `script.py` are stored in dp and scaled to the live device by
`get_screen_metrics()`, so a resolution change no longer silently breaks them — but confirm the
four mechanisms the pipeline actually depends on:
```bash
adb shell wm size && adb shell wm density        # feeds get_screen_metrics()
adb shell uiautomator dump /storage/emulated/0/window_dump.xml   # the screen-reading mechanism
adb shell "content query --uri content://sms/inbox --projection body --sort 'date DESC'" | head -2
adb shell pm list packages | grep gcash          # must be com.globe.gcash.android
```
If the SIM changed too, `USERNAME` in `.env` must be updated to the new number **and** the
CasinoPlus account re-registered to it — that one value is the web login, the number OTPs are read
from on this phone, and the source of `CALLBACK_PHONE`.

### Connecting
1. Plug the phone into the Mac with a USB cable (**must support data transfer**, not a charge-only cable)
2. On the phone, when prompted, set the USB mode to **File Transfer / MTP** (not "Charging only" - some phones default to charge-only and won't expose ADB until you switch this)
3. On the Mac:
   ```bash
   adb devices
   ```
4. The **first time**, a popup appears on the **phone itself**: "Allow USB debugging?" showing an RSA key fingerprint. Check "Always allow from this computer" and tap **Allow**.
5. Run `adb devices` again - it should now list the device with status `device`:
   ```
   List of devices attached
   ADY-LX9XXXX    device
   ```

### Troubleshooting
- **Shows `unauthorized` instead of `device`**: the phone's "Allow" prompt wasn't accepted (or timed out). Unplug, replug, and watch the phone screen for the prompt.
- **Shows nothing at all**: usually a charge-only cable, or the phone's USB mode isn't set to File Transfer/MTP. Try a different cable first - this is the most common cause.
- **Was working, stopped after a reboot**: run `adb kill-server && adb start-server`, then `adb devices` again.
- **Multiple devices connected and a command needs to target a specific one**: `adb -s <device_serial> shell ...` - get the serial from `adb devices`.

### Wireless ADB - two different methods, don't mix them up

**Method 1: `adb tcpip` (needs a working USB connection first)**
```bash
adb tcpip 5555                    # run once, while connected via USB and already authorized
adb connect <phone_ip_address>:5555
```
This is a dead end if USB is stuck on `unauthorized` - it needs USB already working to even run.

**Method 2: Wireless debugging pairing code (Android 11+, no USB ever needed)**
1. Phone: Developer Options → **Wireless debugging** → enable it, then tap into it
2. Tap **"Pair device with pairing code"** - shows a 6-digit code and an `IP:port`
3. On the Mac:
   ```bash
   adb pair <ip>:<pairing_port>      # enter the 6-digit code when prompted
   ```
4. Back on the phone's Wireless debugging screen, note the (different) connection `IP:port`, then:
   ```bash
   adb connect <ip>:<connect_port>
   ```
This is the one that actually got things unstuck when USB pairing wouldn't show a prompt at all. Not every phone/Android build has this option - if "Wireless debugging" isn't in Developer Options, only Method 1 is available.

The phone's IP is under Settings → About Phone → Status → IP Address. Redo pairing/connect if the phone reboots or changes networks - USB stays more reliable for unattended scheduled runs.

### Gotcha: don't leave both USB and wireless connected at once
```bash
adb devices
# List of devices attached
# 2ML0225210000074      device
# 10.16.248.229:5555    device
```
If `adb devices` shows two authorized devices like this, **every** `adb shell`/`adb push` command in `script.py` will fail with `error: more than one device/emulator`, since none of them specify `-s <serial>`. Disconnect one:
```bash
adb disconnect <ip>:5555
```

## 5. macOS permissions (required for launchd/scheduled runs)

These block silently rather than erroring clearly, so they're easy to miss.
For each: System Settings → Privacy & Security → the list below → click `+`,
then press `Cmd+Shift+G` in the file picker to type the path directly (these
are hidden system binaries, browsing to them normally won't work).

| Permission | Add | Why |
|---|---|---|
| **Full Disk Access** | `/bin/bash` | Only needed if this project lives inside `~/Desktop`, `~/Documents`, or `~/Downloads` - those are TCC-protected, and a `launchd`-spawned `bash` has no access to them by default even though your own Terminal does. Symptom without it: `shell-init: error retrieving current directory: ... Operation not permitted`. Simplest fix is actually to put the project elsewhere (e.g. `~/PC-automation`) and skip this grant entirely. |
| **Screen Recording** | `/opt/homebrew/bin/ffmpeg` | Without it, `ffmpeg -f avfoundation` hangs silently instead of failing - it never captures a frame, never writes the output file, but the process just sits there. Telltale sign: check `ps aux` for the ffmpeg process and look at its CPU time - ours showed **0.4 seconds of CPU used over 2+ hours** of "running", versus 30%+ CPU when actually recording. Careful diagnosing this one: a *piped* ffmpeg (`ffmpeg ... 2>&1 \| head -5`) stalls with the exact same low-CPU signature once `head` exits and closes the pipe, which has nothing to do with permissions - reproduce without any pipe before blaming TCC. Note also that `/opt/homebrew/bin/ffmpeg` is a symlink into a **version-numbered** Cellar path (`../Cellar/ffmpeg/9.0.1_1/bin/ffmpeg`) and the binary is ad-hoc signed with no bundle ID, so TCC keys the grant to that path plus the code hash: a later `brew upgrade ffmpeg` can void it and silently stop recordings. Re-check after upgrading ffmpeg. |
| **Accessibility** | `/usr/bin/osascript` and `/bin/bash` | Needed for PyAutoGUI's mouse/keyboard control during captcha solving. Symptom without it: `osascript is not allowed assistive access. (-1719)`. It is **no longer needed to position scrcpy**: `window_utils.py` now starts scrcpy itself with scrcpy's own `--window-x/y/width/height` flags, which require no permission at all. AppleScript is still used to move an *already-running* scrcpy (i.e. one you started by hand), and that path does need this grant - but a scheduled run has nobody to pre-start scrcpy, so it takes the self-launch path and needs nothing. |

Each of these has to be granted through the GUI - Apple deliberately blocks
scripting any of them (a script silently granting itself Full Disk Access or
Accessibility would defeat the entire point of asking first).

## 6. Verifying everything together

```bash
adb devices          # phone shows as "device"
ffmpeg -version       # exits without error
python3 -c "import playwright, seleniumbase, openpyxl, requests, pyautogui; print('OK')"
```

If all three succeed, you're ready to run `./run.sh` manually, and once that
works cleanly, load the scheduler (below).

## 7. Running every 2 hours (launchd, not cron)

macOS still ships `cron`, but don't use it here. A `cron` job runs outside your
GUI login session, so it cannot drive Chrome, capture the screen, or place
windows - the three things this pipeline is built on. `launchd` LaunchAgents run
*inside* your session, which is why this project ships one.

`setup.sh` writes the agent (it does not load it) to:

```
~/Library/LaunchAgents/com.pcweb.automation.plist
```

It runs `/bin/bash <project>/run.sh` on a `StartCalendarInterval` with twelve
entries - every even hour at :00 (00, 02, 04 ... 22) - and sends stdout/stderr to
`downloaded_files/launchd_stdout.log` / `launchd_stderr.log`.

```bash
launchctl load ~/Library/LaunchAgents/com.pcweb.automation.plist     # enable
launchctl list | grep pcweb                                         # "-  0  com.pcweb.automation" = loaded, idle
launchctl kickstart -k gui/$(id -u)/com.pcweb.automation            # fire one run NOW (a REAL run)
launchctl unload ~/Library/LaunchAgents/com.pcweb.automation.plist   # disable
```

Notes that actually bite:

- **The Mac must be awake and logged in.** A LaunchAgent doesn't exist until you
  log in, and a missed calendar slot fires once on wake, not once per slot missed.
- **No overlap protection is needed from you** - `run.sh`'s lock file already makes
  a scheduled run skip cleanly if a manual one is still going, and vice versa.
- **`launchd` gives the job a bare environment** (no Homebrew on `PATH`, no
  guaranteed working directory). `run.sh` compensates with its own `cd` and
  `export PATH=/opt/homebrew/bin:$PATH`; any new dependency on a login-shell
  variable has to be added there too, or it will work by hand and fail on schedule.
- **You don't need to pre-start scrcpy for scheduled runs** - `run.sh` starts it
  itself, already positioned. That was previously a manual pre-step, which a
  scheduled run had nobody to perform, so those runs recorded no phone at all.
- **Verify with a real run before trusting it.** `launchctl kickstart` above runs
  the full pipeline including a real deposit, withdrawal, and Lark post.
