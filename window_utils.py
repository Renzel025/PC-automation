import os
import subprocess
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

def position_scrcpy_window(index=None, chrome_fraction=0.75, process_name="scrcpy"):
    """
    Moves/resizes the scrcpy window (a separate native app, not CDP-controlled)
    into the RIGHT portion of the target display, next to the browser. Requires
    scrcpy to already be running - if it isn't, this fails gracefully with a
    warning instead of breaking the automation over a cosmetic layout step.
    """
    x, y, width, height = get_display_bounds(index)
    scrcpy_x = x + int(width * chrome_fraction)
    scrcpy_width = width - int(width * chrome_fraction)

    script = f'''
    tell application "System Events"
        if not (exists process "{process_name}") then
            error "scrcpy is not running"
        end if
        tell process "{process_name}"
            set position of window 1 to {{{scrcpy_x}, {y}}}
            set size of window 1 to {{{scrcpy_width}, {height}}}
        end tell
    end tell
    '''
    try:
        result = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            print(f"[WindowUtils] Warning: Could not position scrcpy window (is it running?): {result.stderr.strip()}")
            return False
        print(f"[WindowUtils] Positioned scrcpy window at ({scrcpy_x}, {y}) size {scrcpy_width}x{height}.")
        return True
    except Exception as e:
        print(f"[WindowUtils] Warning: Could not position scrcpy window: {e}")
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
