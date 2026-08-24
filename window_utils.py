import os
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

def position_browser_window(sb, index=None):
    """
    Moves/resizes a SeleniumBase CDP Chrome session (sb_cdp.Chrome()) to fully
    occupy the target display, so the browser always opens on the same screen
    no matter which script launched it.
    """
    x, y, width, height = get_display_bounds(index)
    sb.set_window_rect(x, y, width, height)
    print(f"[WindowUtils] Positioned browser window at ({x}, {y}) size {width}x{height}.")
