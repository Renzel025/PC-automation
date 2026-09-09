import os
import subprocess
import time

import Quartz

def get_display_bounds(index=None):
    """
    Returns (x, y, width, height) for a display, using the same index convention
    as RECORDING_SCREEN_INDEX elsewhere in this project: 0 = built-in display,
    1 = first external monitor, 2 = second external monitor, etc.
    Falls back to display 0 if the requested index isn't connected.
    """
    if index is None:
        index = int(os.getenv("RECORDING_SCREEN_INDEX", "0"))

    max_displays = 16
    err, display_ids, count = Quartz.CGGetActiveDisplayList(max_displays, None, None)
    if err != 0 or count == 0:
        raise RuntimeError(f"[WindowUtils] CGGetActiveDisplayList failed (err={err})")

    built_in = [d for d in display_ids if Quartz.CGDisplayIsBuiltin(d)]
    externals = [d for d in display_ids if not Quartz.CGDisplayIsBuiltin(d)]
    ordered = built_in + externals

    if index >= len(ordered):
        print(f"[WindowUtils] Display index {index} not connected ({len(ordered)} display(s) found); defaulting to display 0.")
        index = 0

    bounds = Quartz.CGDisplayBounds(ordered[index])
    return int(bounds.origin.x), int(bounds.origin.y), int(bounds.size.width), int(bounds.size.height)

def position_browser_window(sb, index=None, chrome_fraction=0.75):
    """
    Moves/resizes a SeleniumBase CDP Chrome session (sb_cdp.Chrome()) to occupy
    the LEFT portion of the target display (chrome_fraction of its width, full
    height), leaving room for scrcpy on the right - so recordings always show
    the same fixed layout no matter which script launched the browser.
    """
    x, y, width, height = get_display_bounds(index)
    chrome_width = int(width * chrome_fraction)
    sb.set_window_rect(x, y, chrome_width, height)
    print(f"[WindowUtils] Positioned browser window at ({x}, {y}) size {chrome_width}x{height}.")

def scrcpy_is_running(process_name="scrcpy"):
    """True if a scrcpy process is already up (started by hand, or by us earlier)."""
    return subprocess.run(["pgrep", "-x", process_name],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

def start_scrcpy_positioned(index=None, chrome_fraction=0.75, wait_seconds=8):
    """
    Launches scrcpy already sized and placed in the RIGHT portion of the target
    display, using scrcpy's own --window-x/y/width/height flags (scrcpy >= 1.16).

    This is the path that works unattended. Moving an EXISTING window can only be
    done through AppleScript's System Events, which needs macOS Accessibility
    (TCC) permission granted to whatever launched the run - and under launchd
    there is no granted parent app to inherit from, and no UI to answer a TCC
    prompt, so it fails every scheduled run with:
        System Events got an error: osascript is not allowed assistive access. (-1719)
    Telling scrcpy where to put its own window needs no permission at all, so a
    scheduled run gets the correct side-by-side layout with nothing to grant.

    Also closes a real gap: nothing in the pipeline used to start scrcpy, so an
    unattended run recorded a video with no phone in it - which defeats the point
    of recording. Returns True if scrcpy is running when this returns.
    """
    x, y, width, height = get_display_bounds(index)
    scrcpy_x = x + int(width * chrome_fraction)
    scrcpy_width = width - int(width * chrome_fraction)

    cmd = [
        "scrcpy", "--stay-awake", "--no-audio",
        f"--window-x={scrcpy_x}", f"--window-y={y}",
        f"--window-width={scrcpy_width}", f"--window-height={height}",
    ]
    try:
        # Detached and output-discarded: scrcpy runs for the whole pipeline, well past
        # this function, so it must not be tied to this call's lifetime or fill a pipe.
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except FileNotFoundError:
        print("[WindowUtils] Warning: scrcpy is not installed - the recording will have no "
              "phone in it. Install it with: brew install scrcpy")
        return False
    except Exception as e:
        print(f"[WindowUtils] Warning: could not start scrcpy: {type(e).__name__}: {e}")
        return False

    for _ in range(wait_seconds * 2):
        if scrcpy_is_running():
            print(f"[WindowUtils] Started scrcpy at ({scrcpy_x}, {y}) size {scrcpy_width}x{height}.")
            return True
        time.sleep(0.5)

    print("[WindowUtils] Warning: scrcpy did not come up within "
          f"{wait_seconds}s - the recording may have no phone in it.")
    return False

def position_scrcpy_window(index=None, chrome_fraction=0.75, process_name="scrcpy"):
    """
    Ensures scrcpy occupies the RIGHT portion of the target display, next to the
    browser. If scrcpy isn't running yet it's started already-positioned (no
    permissions needed - see start_scrcpy_positioned). If it IS already running,
    the only way to move it is AppleScript, which needs Accessibility permission.
    Either way this is cosmetic-but-important: it never breaks the automation.
    """
    if not scrcpy_is_running(process_name):
        return start_scrcpy_positioned(index=index, chrome_fraction=chrome_fraction)

    x, y, width, height = get_display_bounds(index)
    scrcpy_x = x + int(width * chrome_fraction)
    scrcpy_width = width - int(width * chrome_fraction)

    script = f'''
    tell application "System Events"
        tell process "{process_name}"
            set position of window 1 to {{{scrcpy_x}, {y}}}
            set size of window 1 to {{{scrcpy_width}, {height}}}
        end tell
    end tell
    '''
    try:
        result = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            print(f"[WindowUtils] Positioned scrcpy window at ({scrcpy_x}, {y}) size {scrcpy_width}x{height}.")
            return True

        stderr = result.stderr.strip()
        if "-1719" in stderr or "assistive access" in stderr:
            # Say what to do about it instead of just restating the error - and note the
            # way out that needs no permission, since that's what scheduled runs use.
            print("[WindowUtils] Warning: scrcpy is running but cannot be MOVED - this "
                  "process lacks macOS Accessibility permission (-1719). The window stays "
                  "wherever it is; the recording is still made. To fix: either grant "
                  "Accessibility to whatever launches run.sh (System Settings > Privacy & "
                  "Security > Accessibility), or just quit scrcpy and let the pipeline "
                  "start it itself - a self-launched scrcpy is positioned via its own "
                  "--window-x/y flags and needs no permission.")
        else:
            print(f"[WindowUtils] Warning: Could not position scrcpy window: {stderr}")
        return False
    except Exception as e:
        print(f"[WindowUtils] Warning: Could not position scrcpy window: {type(e).__name__}: {e}")
        return False

def arrange_recording_layout(sb, index=None, chrome_fraction=0.75):
    """
    Positions both the browser and scrcpy into a fixed, consistent side-by-side
    layout on the recorded display: browser on the left (chrome_fraction of the
    width), scrcpy on the right. Call this once right after launching the
    browser (sb_cdp.Chrome()), before navigating anywhere.
    """
    position_browser_window(sb, index=index, chrome_fraction=chrome_fraction)
    position_scrcpy_window(index=index, chrome_fraction=chrome_fraction)
