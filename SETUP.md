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
1. Settings → About Phone → tap **Build Number** 7 times in a row (this unlocks Developer Options)
2. Settings → System → **Developer Options** → enable **USB debugging**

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

### Wireless ADB (optional, no cable needed once paired)
```bash
adb tcpip 5555                    # run once, while connected via USB
adb connect <phone_ip_address>:5555
```
The phone's IP is under Settings → About Phone → Status → IP Address. You'll need to redo `adb tcpip`/`adb connect` if the phone reboots or changes networks - USB stays more reliable for unattended scheduled runs.

## 5. Verifying everything together

```bash
adb devices          # phone shows as "device"
ffmpeg -version       # exits without error
python3 -c "import playwright, seleniumbase, openpyxl, requests, pyautogui; print('OK')"
```

If all three succeed, you're ready to run `./run.sh` manually, and once that
works cleanly, load the scheduler (see the main setup checklist for the
`launchctl load` step).
