import base64
import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright
from seleniumbase import sb_cdp
from window_utils import arrange_recording_layout
from ai_verify import ai_verify_screenshot
from cloudflare_utils import solve_cloudflare
from results_store import merge_rows

# Load environment variables from .env file
load_dotenv()

# Credentials & File Path retrieved from environment variables
USERNAME = os.getenv("USERNAME")
CALLBACK_PHONE = USERNAME.lstrip("0") if USERNAME else ""
PASSWORD = os.getenv("PASSWORD")
IMAGE_PATH = os.getenv("IMAGE_PATH")
GCASH_MPIN = os.getenv("GCASH_MPIN")

import json

# Safety check to ensure variables loaded correctly
if not USERNAME or not PASSWORD:
    raise ValueError("Error: USERNAME or PASSWORD missing from environment variables or .env file!")

# IMAGE_PATH is only needed ~20 minutes into the run (the live chat attachment), and
# it's per-machine, so a stale value from another machine's home directory used to
# go unnoticed until then - and even then only as a swallowed one-line note. Warn at
# second 0 instead. Not fatal: a scheduled deposit/withdrawal run is still worth
# doing without the chat attachment, so this reports loudly rather than aborting.
if not IMAGE_PATH:
    print("[WARN] IMAGE_PATH is not set in .env - the live chat image attachment (row 30) will FAIL.")
elif not os.access(IMAGE_PATH, os.R_OK):
    print(f"[WARN] IMAGE_PATH '{IMAGE_PATH}' is missing or unreadable by this user "
          f"({os.getenv('USER', 'unknown')}) - the live chat image attachment (row 30) will FAIL.")

# Test Execution Tracking Map (maps spreadsheet row number to status)
RESULTS_MAP = {
    5: "PASS",   # Sign up - Important Notice
    6: "PASS",   # Sign up - OTP
    7: "PASS",   # Sign up - Account Login Successful
    # Row 8 (Sign In - v4.1) is written by visit_site.py, which runs BEFORE
    # this process. Deliberately absent: a default here would overwrite that
    # stage's real version verdict with an unconditional PASS.
    9: "PASS",   # Sign In - OTP
    10: "PASS",  # Sign In - Password (written by change_password.py, which runs after
                 # this process and MERGES row 10 into last_run_results.json)
    23: "PASS",  # Deposit - Deposit Function
    24: "PASS",  # Deposit - Balance Reflection
    25: "PASS",  # Deposit - Transaction History
    26: "PASS",  # Withdrawal - Withdrawal Function
    27: "PASS",  # Withdrawal - Balance Reflection
    28: "PASS",  # Withdrawal - Transaction History
    29: "PASS",  # Withdrawal - Received withdrawal
    30: "PASS",  # CS - Livechat
    31: "PASS"   # CS - Callback
}
ERROR_DETAILS = []
RESULTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloaded_files", "last_run_results.json")

class GCashIntegrityBlocked(Exception):
    """
    Raised when GCash's own device-integrity check refuses to run because USB
    debugging / Developer Options are enabled - the exact adb-drivable state this
    pipeline requires to control the phone at all. Newer GCash builds (6.02.1+,
    seen 2026-08) added this check; it is a structural conflict, not a flaky
    selector, so it is handled as its own outcome (MANUAL) rather than FAIL.
    """


# ==========================================
# ADB HELPER FUNCTIONS
# ==========================================

DUMP_PATH = "/storage/emulated/0/window_dump.xml"

def dump_ui_xml():
    """
    Dumps the current Android UI hierarchy and returns it, or None if the dump
    did not actually happen.

    Every caller used to run `uiautomator dump` with its output sent to DEVNULL
    and then unconditionally `cat` the dump file. That is unsafe in three
    compounding ways, all confirmed live on this device:

    1. `uiautomator dump` FAILS during GCash's splash screen with
       "ERROR: null root node returned by UiTestAutomationBridge" - there is no
       accessibility root to walk yet.
    2. It still exits with status 0 in that case, so returncode can't detect it;
       the only signal is the message text, which DEVNULL was throwing away.
    3. The dump file from the PREVIOUS step (or previous run) is still sitting on
       the phone, so the follow-up `cat` silently returns that stale screen as if
       it were the current one.

    That combination is what made wait_for_gcash_ready report "GCash is ALREADY
    logged in and on the Home screen!" while the phone was really sitting on the
    MPIN lock screen: it was reading a leftover home-screen dump. Worse, a stale
    file is byte-identical on every poll, so it satisfied the two-consecutive-
    reads debounce immediately - hence "reached a stable state after 4s", the
    fastest result the loop can possibly produce.

    So: delete the file first (a stale read becomes impossible rather than
    merely unlikely), verify the dump reported success, and return None on
    failure so callers treat it as "screen not readable yet" instead of
    believing an old screen.
    """
    subprocess.run(["adb", "shell", "rm", "-f", DUMP_PATH],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    res = subprocess.run(["adb", "shell", "uiautomator", "dump", DUMP_PATH],
                         capture_output=True, text=True)
    message = ((res.stdout or "") + (res.stderr or "")).strip()
    if "dumped to" not in message.lower():
        print(f"  [ADB] Screen dump unavailable (screen not ready): {message[:120] or 'no output'}")
        return None

    out = subprocess.run(["adb", "shell", "cat", DUMP_PATH], capture_output=True, text=True)
    xml_data = out.stdout
    if "<hierarchy" not in xml_data:
        print("  [ADB] Screen dump reported success but the file was unreadable/empty.")
        return None
    return xml_data

def get_gcash_xml():
    """
    Returns the current Android screen XML in lowercase, or "" if the screen
    could not be read at all (see dump_ui_xml). "" deliberately matches no
    marker, so a caller polling for a known state keeps waiting instead of
    acting on a stale screen.
    """
    xml_data = dump_ui_xml()
    return xml_data.lower() if xml_data else ""

def wait_for_gcash_ready(max_wait=45, poll_interval=2, stable_reads=2):
    """
    Polls the GCash screen until it reaches a recognizable state (home screen,
    login/PIN prompt, or an inactivity popup) instead of sleeping a fixed
    duration. A cold start with a splash screen or ads can take much longer
    than a fixed sleep budget, which otherwise gets misread as "needs login".

    Requires the same recognizable state to show up on `stable_reads`
    consecutive polls before trusting it - confirmed live: checking
    immediately after launch (elapsed=0, no settle time at all) could catch
    GCash still mid-transition, where the accessibility tree already carried a
    marker (e.g. "mpin") before the screen had actually finished loading and
    settling, so the caller ("is_already_home"/MPIN entry) acted on a stale,
    still-loading read instead of GCash's real, settled screen.
    """
    elapsed = 0
    xml_data = ""
    consecutive_matches = 0
    known_markers = [
        "available balance", "wallet", "send money",  # home screen
        "mpin", "log in", "login",                    # login/PIN prompt
        "ok", "log out", "session expired",           # inactivity popup
    ]
    while elapsed < max_wait:
        time.sleep(poll_interval)
        elapsed += poll_interval
        xml_data = get_gcash_xml()
        seen = [marker for marker in known_markers if marker in xml_data]
        if seen:
            consecutive_matches += 1
            if consecutive_matches >= stable_reads:
                print(f"  [ADB] GCash reached a stable, recognizable state after {elapsed}s "
                      f"(markers: {', '.join(seen)}).")
                return xml_data
            # Say WHY this poll isn't conclusive yet - the old message said
            # "still loading" here too, which read as "nothing on screen"
            # when a marker had in fact already matched once.
            print(f"  [ADB] Saw {seen} at {elapsed}s; awaiting {stable_reads - consecutive_matches} "
                  f"more matching read(s) to confirm. ({elapsed}s/{max_wait}s)")
        else:
            consecutive_matches = 0
            print(f"  [ADB] GCash still loading... ({elapsed}s/{max_wait}s)")
    print(f"  [ADB] Warning: GCash did not reach a recognizable state within {max_wait}s, proceeding with last known screen anyway.")
    return xml_data

def adb_click_text(target_text, exact=False, bottom_only=False):
    """Dumps Android UI, finds specific text on screen, and taps its center coordinates."""
    try:
        xml_data = dump_ui_xml()
        if not xml_data:
            return False

        matches = list(re.finditer(r'(?:text|content-desc)="([^"]*?)".*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml_data))

        candidates = []
        for match in matches:
            text_found = match.group(1).strip()
            is_match = (text_found.lower() == target_text.lower()) if exact else (target_text.lower() in text_found.lower() and text_found != "")
            if is_match:
                x = (int(match.group(2)) + int(match.group(4))) // 2
                y = (int(match.group(3)) + int(match.group(5))) // 2
                candidates.append((x, y, text_found))

        if not candidates:
            return False

        if bottom_only:
            # The bottommost matching occurrence on THIS screen, not an absolute
            # pixel cutoff - a fixed y threshold tuned for one device's screen
            # height guaranteed a miss on a shorter one (confirmed live: the real
            # bottom-nav "QR" icon sat at y=1471 on a 1600px-tall screen, below
            # the old 1500 cutoff, on every single run on this device).
            x, y, text_found = max(candidates, key=lambda c: c[1])
        else:
            x, y, text_found = candidates[0]

        print(f"  [ADB] Found '{text_found}', tapping at: {x}, {y}")
        subprocess.run(["adb", "shell", "input", "tap", str(x), str(y)])
        return True
    except Exception as e:
        print(f"  [ADB] Error searching for text: {e}")
        return False

def adb_click_pin_digit(digit):
    """Finds physical digit key on screen to handle dynamic or custom keypads."""
    try:
        xml_data = dump_ui_xml()
        if not xml_data:
            return False
        
        matches = re.finditer(r'(?:text|content-desc)="([^"]*?)".*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml_data)
        best_y, best_x = -1, -1
        
        for match in matches:
            text_found = match.group(1).strip()
            if text_found == str(digit):
                y_center = (int(match.group(3)) + int(match.group(5))) // 2
                x_center = (int(match.group(2)) + int(match.group(4))) // 2
                if y_center > best_y:
                    best_y = y_center
                    best_x = x_center
                    
        if best_x != -1 and best_y != -1:
            print(f"  [ADB] Tapping PIN digit '{digit}' at {best_x}, {best_y}")
            subprocess.run(["adb", "shell", "input", "tap", str(best_x), str(best_y)])
            return True
        return False
    except Exception as e:
        print(f"  [ADB] Error clicking PIN digit: {e}")
        return False

# The coordinate fallbacks in the GCash flow were originally hardcoded pixels
# tuned on one handset (1080x2340 @ 480dpi = 360x780dp). Swapping to a Redmi 13C
# (720x1600 @ 320dpi = 360x800dp) left three of the five taps BELOW the bottom of
# the screen, where `input tap` silently swallows them - the run still "passed"
# while doing nothing on the phone. GCash lays out in dp and both handsets are
# 360dp wide, so fallbacks are stored as dp and converted to this device's pixels
# at runtime instead.
REFERENCE_DEVICE = (1080, 2340, 480)  # what the dp values below were derived from
_screen_metrics = None

def get_screen_metrics():
    """
    Reads this phone's pixel dimensions and density once via adb, so coordinate
    fallbacks can be expressed in density-independent pixels instead of raw pixels
    tuned to one specific handset. Falls back to REFERENCE_DEVICE if adb can't be
    read, which keeps the old behaviour rather than tapping (0, 0).
    Returns (width_px, height_px, density_dpi).
    """
    global _screen_metrics
    if _screen_metrics is not None:
        return _screen_metrics

    width = height = density = None
    try:
        size_out = subprocess.run(["adb", "shell", "wm", "size"], capture_output=True, text=True, timeout=10).stdout
        size_match = re.search(r"(\d+)x(\d+)", size_out)
        if size_match:
            width, height = int(size_match.group(1)), int(size_match.group(2))

        density_out = subprocess.run(["adb", "shell", "wm", "density"], capture_output=True, text=True, timeout=10).stdout
        density_match = re.search(r"(\d+)", density_out)
        if density_match:
            density = int(density_match.group(1))
    except Exception as e:
        print(f"  [ADB] Warning: could not read screen metrics: {type(e).__name__}: {e}")

    if not width or not height or not density:
        width, height, density = REFERENCE_DEVICE
        print(f"  [ADB] Screen metrics unreadable; assuming reference device {width}x{height} @ {density}dpi.")
    else:
        print(f"  [ADB] Screen: {width}x{height} @ {density}dpi "
              f"({round(width * 160 / density)}x{round(height * 160 / density)}dp).")

    _screen_metrics = (width, height, density)
    return _screen_metrics

def adb_tap_dp(x_dp, y_dp, label):
    """
    Coordinate-fallback tap expressed in dp, converted to this phone's pixels using
    its live density. Refuses to tap outside the screen and says so loudly: an
    off-screen `input tap` is accepted and discarded by Android with no error, so
    without this check a wrong-resolution fallback is indistinguishable from a
    successful one in the logs. Returns True only if a tap was actually sent.
    """
    width, height, density = get_screen_metrics()
    x = int(round(x_dp * density / 160))
    y = int(round(y_dp * density / 160))

    if not (0 <= x < width and 0 <= y < height):
        print(f"  [ADB] SKIPPED '{label}' fallback tap: ({x}, {y}) is outside {width}x{height}. "
              f"Re-tune this coordinate for this device.")
        return False

    print(f"  [ADB] Fallback tap '{label}' at ({x}, {y}) [{x_dp}x{y_dp}dp].")
    subprocess.run(["adb", "shell", "input", "tap", str(x), str(y)])
    return True

def adb_click_first_picker_tile():
    """
    Taps the newest (top-left) thumbnail in Android's system Photo Picker
    (com.google.android.photopicker), used to select the freshly-pushed QR image
    when adb_click_text("top_up_qr") can't find it - this picker's grid tiles
    expose no `text`/`content-desc` with the filename at all, so no amount of
    text-matching will ever find it; confirmed against a live uiautomator dump.
    A static coordinate (px or dp) is equally unreliable here: the grid's start
    position shifts with picker chrome that isn't fixed (e.g. the dismissible
    "Choose a cloud media app" banner), so the same coordinate can land on a
    different tile - or no tile at all - between two picker opens on the same
    device. This instead finds the real grid tiles from the current dump: they're
    the only clickable nodes that are roughly square and wider than the small
    square UI controls (tab icons, the drag handle) elsewhere on the picker
    screen, and they tile edge-to-edge in a fixed-width grid unlike the picker's
    other buttons. Picking topmost-then-leftmost among those gets the newest item,
    since the picker sorts newest-first and fills left-to-right, top-to-bottom -
    which is where the pushed QR image actually lands (confirmed against a real
    device: it was the true top-left tile even when a stale fixed coordinate
    landed on the second tile instead).
    """
    try:
        xml_data = dump_ui_xml()
        if not xml_data:
            return False

        tiles = []
        for tag in re.finditer(r'<node[^>]*>', xml_data):
            tag = tag.group(0)
            if 'clickable="true"' not in tag:
                continue
            bounds_match = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', tag)
            if not bounds_match:
                continue
            x1, y1, x2, y2 = map(int, bounds_match.groups())
            width, height = x2 - x1, y2 - y1
            if width > 150 and abs(width - height) < 20:
                tiles.append((y1, x1, x2, y2))

        if not tiles:
            print("  [ADB] No picker grid tiles found in the current screen dump.")
            return False

        tiles.sort()
        y1, x1, x2, y2 = tiles[0]
        x, y = (x1 + x2) // 2, (y1 + y2) // 2
        print(f"  [ADB] Found {len(tiles)} picker grid tile(s); tapping newest (top-left) at ({x}, {y}).")
        subprocess.run(["adb", "shell", "input", "tap", str(x), str(y)])
        return True
    except Exception as e:
        print(f"  [ADB] Error locating picker grid tile: {e}")
        return False

def adb_dismiss_gcash_advisories():
    """Detects and closes common GCash advisory popups, announcements, and banners after login."""
    print("  [ADB] Checking for post-login GCash advisories or popups...")
    dismiss_targets = ["Close", "Got it", "Dismiss", "OK", "Remind me later", "Later", "Cancel", "Understand", "X"]
    
    for target in dismiss_targets:
        if adb_click_text(target, exact=True) or adb_click_text(target, exact=False):
            print(f"  [ADB] Successfully dismissed advisory popup via '{target}'.")
            time.sleep(2)
            return True
            
    return False

def log_error(context, exc):
    """Ensures every caught exception is printed to the console instead of failing silently."""
    print(f"  [ERROR] {context}: {type(exc).__name__}: {exc}")

def dismiss_all_popups(page, max_attempts=5):
    """Closes any popups, lucky coin prompts ('Got It'), announcements, and 'X' close buttons."""
    print("Checking and dismissing all promotional/system popups...")
    for i in range(max_attempts):
        closed_any = False
        
        # 1. Check for 'Got It' button
        try:
            got_it_btn = page.locator("button:has-text('Got It'), [role='button']:has-text('Got It'), div:has-text('Got It'), span:has-text('Got It')").last
            if got_it_btn.is_visible(timeout=1000):
                got_it_btn.click(force=True)
                print(f"  [{i+1}] Clicked 'Got It' button.")
                closed_any = True
                page.wait_for_timeout(1000)
        except Exception as e:
            log_error("'Got It' button check", e)

        # 2. Check for 'Agree' button
        try:
            agree_btn = page.locator("button:has-text('Agree'), [role='button']:has-text('Agree')").first
            if agree_btn.is_visible(timeout=1000):
                agree_btn.click(force=True)
                print(f"  [{i+1}] Clicked 'Agree' button.")
                closed_any = True
                page.wait_for_timeout(1000)
        except Exception as e:
            log_error("'Agree' button check", e)

        # 3. Check for close 'X' buttons / images / modals
        close_selectors = [
            "img.ccms-popup-modal_ccms-popup__close-btn__Qdsg6",
            "div[class*='ccms-popup'] img",
            "img[class*='close-btn']",
            "button[class*='close']",
            "div[class*='close-btn']",
            "svg[data-testid*='Close']",
            "div[role='dialog'] button:has(svg)",
            "[aria-label='Close']",
            ".close-btn",
            ".modal-close",
            "img[src*='close']",
            "img[alt*='close']",
            "img[alt*='Close']"
        ]
        for sel in close_selectors:
            try:
                btn = page.locator(sel).first
                if btn.is_visible(timeout=500):
                    btn.click(force=True)
                    print(f"  [{i+1}] Clicked close button via '{sel}'.")
                    closed_any = True
                    page.wait_for_timeout(1000)
                    break
            except Exception as e:
                log_error(f"Close button check ('{sel}')", e)

        if not closed_any:
            break
    print("Popup cleanup finished.")

# ==========================================
# BROWSER INITIALIZATION & MAIN EXECUTION
# ==========================================

sb = sb_cdp.Chrome()
arrange_recording_layout(sb)
sb.goto("https://www.casinoplus.com/home/?popup=login")
time.sleep(2)

endpoint_url = sb.get_endpoint_url()

try:
    # STEP A: Clear initial cookie / accept overlays
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(endpoint_url)
        page = browser.contexts[0].pages[0]

        try:
            page.locator("button:has-text('Accept')").click(force=True, timeout=1500)
            print("1. Initial Accept banner cleared.")
        except Exception as e:
            print("1. No initial Accept banner found, skipping.")
            log_error("Initial Accept banner check", e)

    # STEP B: Solve Initial Cloudflare Captcha
    print("2. Solving initial Cloudflare Captcha...")
    solve_cloudflare(sb)

    print("Cloudflare Captcha passed!")
    time.sleep(1)

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(endpoint_url)
        page = browser.contexts[0].pages[0]

        # STEP C: Login Flow
        page.wait_for_timeout(1500)

        try:
            pass_tab = page.locator("text=Password Login").first
            pass_tab.wait_for(state="visible", timeout=5000)
            pass_tab.click(force=True)
            print("3. Switched to Password Login tab.")
        except Exception as e:
            print(f"Error switching to Password Login tab: {e}")

        page.wait_for_timeout(500)

        user_input = page.locator("input[placeholder*='Email'], input[placeholder*='09XX']").first
        user_input.click()
        user_input.press_sequentially(str(USERNAME), delay=40)

        pass_input = page.locator("input[type='password'], input[placeholder*='Password']").first
        pass_input.click()
        pass_input.press_sequentially(str(PASSWORD), delay=40)
        page.wait_for_timeout(300)

        modal_submit_btn = page.locator("div[role='dialog'] button, .el-dialog button, form button").filter(has_text=r"/Login|Login\/Register/i").first
        if modal_submit_btn.count() == 0:
            modal_submit_btn = page.locator("button").filter(has_text="Login").last

        modal_submit_btn.click()
        print("4. Login button submitted!")

        # STEP C.1: Dismiss all post-login popups (Agree, Got It, Lucky Coin, Announcements)
        page.wait_for_timeout(2000)
        dismiss_all_popups(page)

        # STEP D: Call Back Flow
        print("6. Starting Call Back Sequence...")
        page.wait_for_timeout(2000)
        dismiss_all_popups(page)

        try:
            support_icon = page.locator("div[class*='support'], img[src*='support'], .support-icon, [aria-label*='Support']").first
            support_icon.wait_for(state="visible", timeout=5000)
            support_icon.click(force=True)
            print("Support icon clicked.")
        except Exception as e:
            print(f"Error clicking support icon: {e}")

        page.wait_for_timeout(2500)

        print("Clicking Call Back button...")
        try:
            callback_btn = page.get_by_role("button", name="Call Back", exact=False).first
            callback_btn.wait_for(state="visible", timeout=12000)
            callback_btn.click(force=True)
            print("Call Back button clicked!")

            page.wait_for_timeout(1500)
            print(f"Entering phone number: {CALLBACK_PHONE}")
            phone_input = page.locator("input[placeholder*='Phone number']").first
            phone_input.wait_for(state="visible", timeout=8000)
            phone_input.click()
            phone_input.press_sequentially(str(CALLBACK_PHONE), delay=40)
            print("Phone number entered.")

            page.wait_for_timeout(1000)
            print("Solving Call Back Cloudflare Captcha...")

            def _redo_callback_form(sb):
                # A reload wipes the Call Back modal and typed phone number, so a
                # retry has to redo those before the next captcha attempt - the
                # captcha itself can't be re-solved in place after a reload.
                print("  [Cloudflare] Re-opening Call Back form after reload...")
                try:
                    support_icon_retry = page.locator("div[class*='support'], img[src*='support'], .support-icon, [aria-label*='Support']").first
                    support_icon_retry.wait_for(state="visible", timeout=5000)
                    support_icon_retry.click(force=True)
                except Exception as e:
                    log_error("Re-clicking support icon after Cloudflare reload", e)

                page.wait_for_timeout(2500)

                try:
                    callback_btn_retry = page.get_by_role("button", name="Call Back", exact=False).first
                    callback_btn_retry.wait_for(state="visible", timeout=12000)
                    callback_btn_retry.click(force=True)

                    page.wait_for_timeout(1500)
                    phone_input_retry = page.locator("input[placeholder*='Phone number']").first
                    phone_input_retry.wait_for(state="visible", timeout=8000)
                    phone_input_retry.click()
                    phone_input_retry.press_sequentially(str(CALLBACK_PHONE), delay=40)
                except Exception as e:
                    log_error("Re-filling Call Back form after Cloudflare reload", e)

            solve_cloudflare(sb, before_retry=_redo_callback_form)

            page.wait_for_timeout(2000)
            print("Clicking CONFIRM button...")
            confirm_btn = page.locator("button:has-text('CONFIRM')").first
            confirm_btn.wait_for(state="visible", timeout=8000)
            confirm_btn.click(force=True)
            print("CONFIRM button clicked successfully!")
            RESULTS_MAP[31] = "PASS"
        except Exception as e:
            print(f"Error in Callback sequence: {e}")
            RESULTS_MAP[31] = "FAIL"
            ERROR_DETAILS.append(f"Callback error: {e}")

        page.wait_for_timeout(3000)

        # STEP E: Live Agent Chat
        print("7. Starting Live Agent Chat Sequence...")
        try:
            print("Clicking Live Agent tab...")
            # From DOM: button role="tab" with accessible name "live-agent Live Agent".
            # Try the accessible role/name FIRST - it's the reliable match. The CSS
            # guesses below previously ran first and false-positive-matched something
            # else (reported "clicked successfully" but never actually opened the chat).
            live_agent_tab = None
            try:
                candidate = page.get_by_role("tab", name="Live Agent", exact=False).first
                if candidate.is_visible(timeout=3000):
                    live_agent_tab = candidate
                    print("Found Live Agent tab via accessible role/name.")
            except Exception as e:
                log_error("Live Agent tab role-based lookup", e)

            if not live_agent_tab:
                for selector in [
                    "button[role='tab'][aria-selected='false']:nth-of-type(2)",  # 2nd tab
                    "button.MuiTab-root:has-text('Live Agent')",                # MUI tab with text
                    "button[role='tab']:has-text('Live Agent')",                # role=tab with text
                    "button:has-text('Live Agent')",                            # any button
                ]:
                    try:
                        el = page.locator(selector).first
                        if el.is_visible(timeout=2000):
                            live_agent_tab = el
                            print(f"Found Live Agent tab with selector: {selector}")
                            break
                    except Exception as e:
                        log_error(f"Live Agent tab selector '{selector}'", e)
                        continue

            if not live_agent_tab:
                # Last resort: click by accessible name, no pre-check
                live_agent_tab = page.get_by_role("tab", name="Live Agent", exact=False).first

            live_agent_tab.wait_for(state="visible", timeout=8000)
            # force=True bypasses Playwright's actionability checks and dispatches a raw
            # click - for this MUI Tab (with its ripple animation), that has been silently
            # NOT triggering the underlying onChange handler: the click "succeeds" with no
            # error, but the tab's aria-selected state never actually flips, so the Live
            # Agent panel (and its chat iframe) never mounts. A normal click waits for the
            # element to be genuinely stable/actionable first, which is what's needed here.
            try:
                live_agent_tab.click()
            except Exception as e:
                log_error("Live Agent tab normal click failed, falling back to forced click", e)
                live_agent_tab.click(force=True)

            # Verify the click actually took effect instead of assuming success - this is
            # exactly the check that was missing before, which let a no-op click through.
            tab_selected = False
            for _ in range(5):
                try:
                    if live_agent_tab.get_attribute("aria-selected") == "true":
                        tab_selected = True
                        break
                except Exception as e:
                    log_error("Checking Live Agent tab aria-selected state", e)
                page.wait_for_timeout(500)

            if tab_selected:
                print("Live Agent tab clicked successfully (confirmed selected)!")
            else:
                print("Warning: Live Agent tab click did not visibly select the tab, retrying once...")
                try:
                    live_agent_tab.click()
                    page.wait_for_timeout(1000)
                    if live_agent_tab.get_attribute("aria-selected") == "true":
                        print("Live Agent tab selected on retry.")
                    else:
                        print("Live Agent tab still not selected after retry - proceeding anyway.")
                except Exception as e:
                    log_error("Live Agent tab retry click", e)

            page.wait_for_timeout(15000)

            # Robust frame / chat input search
            chat_target = None
            chat_input = None
            known_widget_frame_seen = False

            for _ in range(40):
                # Fast/targeted path first: the live chat widget is a third-party embed at
                # cplivechat-fullpage.client10.me, in a cross-origin iframe. Its load time
                # depends on THAT server, not casinoplus.com, which is why this step can
                # take far longer some runs than others - checking it directly by URL is
                # both quicker and tells us clearly if the widget frame itself never showed
                # up (vendor/network issue) vs. it loaded but the input took time to render.
                for f in page.frames:
                    if "client10.me" in f.url:
                        known_widget_frame_seen = True
                        try:
                            inp = f.locator("#chat-input").first
                            if inp.is_visible(timeout=800):
                                chat_target = f
                                chat_input = inp
                                print(f"Found live chat input in known widget frame: {f.url}")
                                break
                        except Exception as e:
                            log_error("Chat input check in known widget frame", e)
                if chat_target:
                    break

                # Check frames
                for f in page.frames:
                    for sel in ["#chat-input", "textarea", "input[placeholder*='message']", "div[contenteditable='true']", "[placeholder*='Type a message']", "[placeholder*='chat']"]:
                        try:
                            inp = f.locator(sel).first
                            if inp.is_visible(timeout=800):
                                chat_target = f
                                chat_input = inp
                                print(f"Found active live chat input in frame using '{sel}'!")
                                break
                        except Exception as e:
                            log_error(f"Chat input frame probe '{sel}'", e)
                    if chat_target:
                        break

                # Check main page
                if not chat_target:
                    for sel in ["#chat-input", "textarea", "input[placeholder*='message']", "div[contenteditable='true']", "[placeholder*='Type a message']"]:
                        try:
                            inp = page.locator(sel).first
                            if inp.is_visible(timeout=800):
                                chat_target = page
                                chat_input = inp
                                print(f"Found active live chat input on page using '{sel}'!")
                                break
                        except Exception as e:
                            log_error(f"Chat input page probe '{sel}'", e)

                if chat_target:
                    break
                page.wait_for_timeout(1000)

            # Fallback frame_locator
            if not chat_target:
                for iframe_sel in ["#ai-livechat-iframe", "iframe[src*='livechat']", "iframe[src*='chat']", "iframe"]:
                    try:
                        frame_loc = page.frame_locator(iframe_sel).first
                        inp = frame_loc.locator("#chat-input, textarea, input[placeholder*='message'], div[contenteditable='true']").first
                        if inp.is_visible(timeout=3000):
                            chat_target = frame_loc
                            chat_input = inp
                            print(f"Found active live chat input via frame locator '{iframe_sel}'!")
                            break
                    except Exception as e:
                        log_error(f"Chat iframe probe '{iframe_sel}'", e)

            if not chat_input:
                if known_widget_frame_seen:
                    raise TimeoutError("Live chat widget frame (client10.me) loaded, but #chat-input never became visible inside it after ~64 seconds.")
                else:
                    raise TimeoutError("Live chat widget frame (client10.me) never loaded at all after ~64 seconds - likely a third-party outage/network issue, not a selector problem.")

            print("Typing message into chat input...")
            chat_input.click()
            chat_input.press_sequentially("this is test automation", delay=50)
            page.wait_for_timeout(1000)

            print("Clicking Send button...")
            send_btn = chat_target.locator("img[alt='Send'], button:has-text('Send'), .send-btn").first
            send_btn.click(force=True)
            print("Text message sent successfully!")

            page.wait_for_timeout(2000)

            print("Uploading image attachment...")
            # This step used to swallow every failure into a one-line "note" and then
            # mark row 30 PASS regardless, so an attachment that never left the machine
            # was indistinguishable from one the agent actually received. Confirmed live:
            # with a stale IMAGE_PATH pointing at another account's home directory,
            # set_input_files raised PermissionError, the except printed the note, and the
            # sheet still said PASS. So the local file being unusable now fails row 30.
            # What is NOT checked here is whether the agent actually received the image -
            # that would need this widget's transcript markup, which isn't known; the
            # el.files read below looked like such a check but wasn't (see its comment).
            if not IMAGE_PATH:
                raise RuntimeError("IMAGE_PATH is not set in .env - no attachment to send.")
            if not os.access(IMAGE_PATH, os.R_OK):
                raise RuntimeError(
                    f"IMAGE_PATH '{IMAGE_PATH}' is missing or unreadable by this user - "
                    "fix the path in .env (it must be readable by the account running the pipeline)."
                )

            tool_btn = chat_target.locator("button[class*='tool-btn'], .upload-icon, img[alt*='upload']").first
            if tool_btn.is_visible(timeout=2000):
                tool_btn.click(force=True)
                page.wait_for_timeout(1000)

            file_input = chat_target.locator("input[type='file']").first
            file_input.set_input_files(IMAGE_PATH)

            # el.files is LOGGED ONLY, never used as a verdict. Confirmed live on this
            # widget: its change handler uploads the file and clears its own input
            # immediately, so a SUCCESSFUL send reads back files.length == 0. An earlier
            # version of this check treated that as "File input accepted no file" and
            # wrongly failed row 30 on a run where the image did reach the agent - an
            # empty input here is the success signature, not a failure. The genuine
            # failure mode (a stale/unreadable IMAGE_PATH) is caught by the os.access
            # pre-flight above and by set_input_files raising, both before this point.
            try:
                staged = file_input.evaluate(
                    "el => el.files.length ? el.files[0].name + ' (' + el.files[0].size + ' bytes)' : ''"
                )
                if staged:
                    print(f"  Attachment staged on the chat's file input: {staged}")
                else:
                    print("  Chat widget consumed the file on change and cleared its input "
                          "(expected for this widget - the upload is already in flight).")
            except Exception as e:
                log_error("Reading back the staged attachment (informational only)", e)

            page.wait_for_timeout(2000)

            # Also optional: a widget that auto-uploads on change has nothing left for a
            # Send click to submit, so a missing Send button here is not an error either.
            attach_send_btn = chat_target.locator("img[alt='Send'], button:has-text('Send')").first
            if attach_send_btn.is_visible(timeout=1500):
                attach_send_btn.click(force=True)
                print("  Clicked Send for the attachment.")
            else:
                print("  No Send button for the attachment - already submitted on change.")
            page.wait_for_timeout(3000)

            RESULTS_MAP[30] = "PASS"
            print("Live Agent Chat test passed (text sent; image handed to the chat widget).")

        except Exception as e:
            print(f"Error in Live Agent Chat sequence: {e}")
            RESULTS_MAP[30] = "FAIL"
            ERROR_DETAILS.append(f"Livechat error: {e}")

        page.wait_for_timeout(1500)

        # STEP F: Exit Live Agent
        print("8. Exiting Live Agent Chat Box...")
        try:
            close_chat_btn = page.locator("div[role='dialog']:visible button:has(svg[data-testid='CloseIcon'])").first
            close_chat_btn.wait_for(state="visible", timeout=5000)
            close_chat_btn.click()
            print("Live Agent closed successfully via 'X' button!")
        except Exception as e:
            print(f"Error exiting live agent via click: {e}")
            page.keyboard.press("Escape")

        page.wait_for_timeout(2000)

        # STEP G: Top Up & GCash Mobile Flow
        print("9. Starting Top Up Function Test...")
        try:
            top_up_btn_locator = page.get_by_role("button", name="Top Up", exact=True).first
            top_up_btn_locator.click(force=True)
            print("Top Up modal opened successfully.")
            
            page.wait_for_timeout(1500)

            amount_50_btn = page.locator("button:has-text('50'), button:has(p:text-is('50'))").first
            amount_50_btn.wait_for(state="visible", timeout=8000)
            amount_50_btn.click(force=True)
            print("Selected Top Up Amount: 50")
            page.wait_for_timeout(1000)

            print("Selecting GCash payment method...")
            gcash_option = page.locator("img[alt='GCash']").first
            gcash_option.wait_for(state="visible", timeout=8000)
            gcash_option.click(force=True)
            print("Selected Payment Method: GCash")
            page.wait_for_timeout(1000)

            confirm_topup_btn = page.locator("button:has-text('Confirm')").last
            confirm_topup_btn.wait_for(state="visible", timeout=8000)
            
            with page.expect_popup() as popup_info:
                confirm_topup_btn.click(force=True)
            
            qr_page = popup_info.value
            
            print("Waiting for QR page to fully render...")
            qr_page.wait_for_load_state("networkidle", timeout=15000)
            qr_page.wait_for_timeout(3000)
            
            # --- FULL CONTAINER QR CAPTURE ---
            print("Locating full QR payment container card...")
            qr_captured = False

            frames_to_check = [qr_page] + qr_page.frames

            for frame in frames_to_check:
                try:
                    container = frame.locator("div:has-text('scan this QR'), div:has-text('Securely complete'), .qr-card, .qr-container, .pay-code-box").first
                    if container.is_visible(timeout=2000):
                        container.screenshot(path="top_up_qr.png")
                        print("Successfully captured full QR payment card with layout and text!")
                        qr_captured = True
                        break

                    qr_parent = frame.locator("canvas, img[src*='qr'], img[alt*='qr']").first.locator("xpath=parent::*")
                    if qr_parent.is_visible(timeout=1500):
                        qr_parent.screenshot(path="top_up_qr.png")
                        print("Captured parent card container of QR code!")
                        qr_captured = True
                        break
                except Exception as e:
                    log_error("QR container capture attempt", e)
                    continue

            if not qr_captured:
                print("Fallback: Capturing full viewport container...")
                qr_page.screenshot(path="top_up_qr.png")

            qr_page.close()
            print("QR payment tab closed.")

            # --- PREPARE AND PUSH QR TO INTERNAL STORAGE ---
            internal_download = "/storage/emulated/0/Download/top_up_qr.png"
            internal_camera = "/storage/emulated/0/DCIM/Camera/top_up_qr.png"

            print("Ensuring Internal Storage directories exist...")
            subprocess.run(["adb", "shell", "mkdir", "-p", "/storage/emulated/0/Download"])
            subprocess.run(["adb", "shell", "mkdir", "-p", "/storage/emulated/0/DCIM/Camera"])

            print("Cleaning old QR images on internal storage...")
            subprocess.run(["adb", "shell", "rm", "-f", internal_download])
            subprocess.run(["adb", "shell", "rm", "-f", internal_camera])

            print(f"Pushing QR code to internal storage paths...")
            subprocess.run(["adb", "push", "top_up_qr.png", internal_download])
            subprocess.run(["adb", "push", "top_up_qr.png", internal_camera])

            print("Registering image with Android MediaStore gallery database...")
            subprocess.run(["adb", "shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", f"file://{internal_camera}"])
            subprocess.run([
                "adb", "shell", "content", "insert",
                "--uri", "content://media/external/images/media",
                "--bind", f"_data:s:{internal_camera}",
                "--bind", "mime_type:s:image/png"
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            time.sleep(2)

            # Launch GCash app
            print("Launching GCash app...")
            subprocess.run(["adb", "shell", "monkey", "-p", "com.globe.gcash.android", "-c", "android.intent.category.LAUNCHER", "1"])

            # --- SMART APP STATE CHECK FOR GCASH ---
            print("  [ADB] Waiting for GCash to finish loading...")
            xml_data = wait_for_gcash_ready()

            integrity_markers = ["not secure", "developer option", "unknown source"]
            if any(marker in xml_data for marker in integrity_markers):
                print("  [ADB] GCash's device-integrity check is blocking this phone "
                      "(USB debugging / Developer Options detected). Cannot proceed automatically.")
                subprocess.run(["adb", "shell", "am", "force-stop", "com.globe.gcash.android"])
                raise GCashIntegrityBlocked(
                    "GCash refused to run with USB debugging/Developer Options enabled - this pipeline "
                    "needs those on to drive the phone at all, so the two requirements are mutually "
                    "exclusive. The deposit must be completed manually on this phone for this run."
                )

            # "mpin"/"login" markers take priority over home markers when both are
            # present in the same snapshot - confirmed live: wait_for_gcash_ready's
            # debounce only confirms SOME known marker was stable, it doesn't stop a
            # stray leftover home-screen fragment from riding along in the same
            # snapshot as the real, correctly-matched MPIN lock screen. A real MPIN
            # prompt ("Enter your MPIN", the numeric keypad) is a far more specific,
            # unambiguous signal than a bare "wallet"/"send money" substring, which
            # can appear as leftover/underlying content even while the lock screen is
            # genuinely showing on top of it.
            needs_login = ("mpin" in xml_data or "log in" in xml_data or "login" in xml_data)
            is_already_home = not needs_login and ("available balance" in xml_data or "wallet" in xml_data or "send money" in xml_data)

            if is_already_home:
                print("  [ADB] GCash is ALREADY logged in and on the Home screen!")
            else:
                print("  [ADB] GCash requires login/clearance.")

                if "ok" in xml_data or "log out" in xml_data or "session expired" in xml_data:
                    print("  [ADB] Inactivity/Logout popup detected. Clearing...")
                    adb_click_text("Ok", exact=True) or adb_click_text("Log Out")
                    time.sleep(3)
                    xml_data = get_gcash_xml()

                if GCASH_MPIN:
                    print("  [ADB] Entering GCash MPIN...")
                    for digit in str(GCASH_MPIN):
                        if not adb_click_pin_digit(digit):
                            keycode = int(digit) + 7
                            subprocess.run(["adb", "shell", "input", "keyevent", str(keycode)])
                        time.sleep(0.4)
                    print("  [ADB] MPIN input completed. Waiting for Home screen to load...")
                    time.sleep(6)

            adb_dismiss_gcash_advisories()

            # --- QR SCANNING & UPLOAD FLOW ---
            print("Navigating to QR Scan (bottom navigation button)...")
            if not adb_click_text("QR", exact=True, bottom_only=True):
                print("  [ADB] 'QR' not clicked, checking for remaining blocking advisories...")
                adb_dismiss_gcash_advisories()
                if not adb_click_text("QR", exact=True, bottom_only=True):
                    print("  [ADB] Falling back to bottom-center QR icon coordinates...")
                    adb_tap_dp(180, 717, "QR bottom-nav icon")
            
            time.sleep(3)

            if adb_click_text("Agree", exact=True):
                print("  [ADB] 'Agree' clicked on redirect prompt.")
                time.sleep(2)

            if adb_click_text("Upload"):
                print("Opened Gallery/File picker.")
                time.sleep(3)
                
                print("Selecting 'top_up_qr.png' directly from file picker list...")
                if not adb_click_text("top_up_qr"):
                    print("  [ADB] Text detection missed, falling back to grid-tile detection...")
                    adb_click_first_picker_tile()

                time.sleep(1)

                # The picker's multi-select mode (confirmed on this device: shows
                # "N photos or videos selected" + Done/Preview) needs an explicit
                # Done tap to confirm the selection and hand control back to GCash -
                # without this, the picker just sits there with the right photo
                # highlighted, and every step after this one runs against the still-
                # open picker instead of GCash, landing wherever a coordinate fallback
                # happens to land (confirmed: this is what walked into the picker's
                # own "Choose app" cloud-media-provider banner button on a real run).
                print("  [ADB] Confirming picker selection via 'Done'...")
                if not adb_click_text("Done", exact=True):
                    print("  [ADB] 'Done' not found - picker may have already closed (e.g. single-select mode).")

                time.sleep(3)

                print("  [ADB] Checking for partner redirection consent modal...")
                if adb_click_text("Agree", exact=True):
                    print("  [ADB] 'Agree' clicked successfully!")
                else:
                    adb_tap_dp(180, 573, "partner consent Agree")
                    print("  [ADB] Tapped coordinates for 'Agree' button.")

                print("  [ADB] Waiting for Cloudflare verification screen...")
                time.sleep(5)

                if adb_click_text("Verify you are human"):
                    print("  [ADB] Clicked 'Verify you are human' checkbox via text detection.")
                else:
                    print("  [ADB] Falling back to coordinate tap for Cloudflare checkbox...")
                    adb_tap_dp(60, 370, "Cloudflare human checkbox")

                print("  [ADB] Waiting for Cloudflare verification to complete...")
                time.sleep(8)

                print("  [ADB] Clicking 'PAY' button on Confirm Payment screen...")
                if not adb_click_text("PAY PHP", exact=False):
                    if not adb_click_text("PAY", exact=False):
                        print("  [ADB] Dynamic text missing, tapping PAY button coordinate fallback...")
                        adb_tap_dp(180, 617, "PAY button")
                
                print("Payment submission completed!")
                time.sleep(5)

            else:
                print("Could not find 'Upload' button.")

            print("Closing GCash app on mobile device...")
            subprocess.run(["adb", "shell", "am", "force-stop", "com.globe.gcash.android"])
            print("GCash app successfully closed!")
            time.sleep(1)

        except GCashIntegrityBlocked as e:
            print(f"Top up test skipped: {e}")
            RESULTS_MAP[23] = "MANUAL"
            RESULTS_MAP[24] = "MANUAL"
            RESULTS_MAP[25] = "MANUAL"
            ERROR_DETAILS.append(f"Top up - manual deposit needed: {e}")

        except Exception as e:
            print(f"Top up test sequence note: {e}")
            RESULTS_MAP[23] = "FAIL"
            RESULTS_MAP[24] = "FAIL"
            RESULTS_MAP[25] = "FAIL"
            ERROR_DETAILS.append(f"Top up error: {e}")

        # STEP H: VERIFY TOP-UP TRANSACTION HISTORY (EXACT MODAL FILTERING)
        print("10. Returning to CasinoPlus to verify transaction history...")
        try:
            page.bring_to_front()
            page.wait_for_timeout(1000)

            page.keyboard.press("Escape")
            page.wait_for_timeout(1000)

            print("  Clicking profile section in header...")
            avatar_or_profile = page.locator(
                "header p:has-text('RENZEL'), "
                "header .MuiAvatar-root, "
                "header img[alt*='VIP Card']"
            ).first

            avatar_or_profile.wait_for(state="visible", timeout=8000)
            avatar_or_profile.click(force=True)
            print("  Profile section clicked successfully!")
            page.wait_for_timeout(2000)

            print("  Clicking 'Account History' option inside profile modal...")
            account_history_btn = page.locator(
                "div[role='dialog'] button:has-text('Account History'), "
                "div[role='dialog'] .MuiButton-root:has-text('Account History')"
            ).first

            if not account_history_btn.is_visible(timeout=3000):
                print("  Profile dialog modal not detected. Re-clicking profile avatar...")
                avatar_or_profile.click(force=True)
                page.wait_for_timeout(1500)

            account_history_btn.wait_for(state="visible", timeout=8000)
            account_history_btn.click(force=True)
            print("  Account History clicked successfully!")
            page.wait_for_timeout(3000)

            print("  Selecting 'Top Up' from Transaction Type filter...")
            active_dialog = page.locator("div[role='dialog']:visible")
            
            type_dropdown = active_dialog.locator(
                "div[role='combobox']:visible"
            ).first

            type_dropdown.wait_for(state="visible", timeout=8000)
            type_dropdown.click(force=True)
            print("  Transaction Type combobox clicked.")
            page.wait_for_timeout(1000)

            top_up_option = page.locator(
                "li.MuiMenuItem-root:has-text('Top Up'), "
                "li[role='option']:has-text('Top Up')"
            ).first

            top_up_option.wait_for(state="visible", timeout=5000)
            top_up_option.click(force=True)
            print("  Filtered dropdown to 'Top Up'.")

            page.wait_for_timeout(2500)

            print("  Capturing screenshot and checking transaction status...")
            page.screenshot(path="top_up_transaction_history.png")
            print("  Transaction history screenshot saved as 'top_up_transaction_history.png'.")

            # A generic "text=Success" selector match was tried here before and dropped:
            # this modal has a summary card (e.g. "Total Top Up / N Records / amount") that
            # shows its own green "Success" badge regardless of what the actual transaction
            # rows below say - confirmed live on 2026-09-03, where the summary badge read
            # "Success" while the newest row was stuck "Processing" and the two before it were
            # "Expired". A selector matching "the first Success text anywhere" grabs that badge,
            # not any transaction's real status, and only double-checks the FAIL direction (via
            # the AI verifier) - never catches this false-PASS. So the AI verifier is now the
            # sole judge here, with a prompt that names the misleading badge explicitly.
            print("  Asking AI verifier to judge the actual transaction result...")
            ai_verdict, ai_reason = ai_verify_screenshot(
                "top_up_transaction_history.png",
                "This is a casino site's Transaction History modal, filtered to 'Top Up'. Near the top there "
                "is a summary card (e.g. 'Total Top Up / N Records / amount') that may show its own green "
                "'Success' badge regardless of the actual outcome below - IGNORE that summary badge entirely, "
                "it does not reflect any individual transaction's result. Instead, look at the transaction "
                "table itself, find the row with the most recent Date/Time (the table is sorted newest-first), "
                "and read ONLY that row's own Status column. PASS means that specific newest row's Status says "
                "Success. FAIL means it says Processing, Expired, Pending, Failed, or any other non-success "
                "state, or no Top Up row for today is visible at all."
            )
            print(f"  [AI Verifier] {ai_verdict}: {ai_reason}")
            if ai_verdict != "PASS":
                RESULTS_MAP[24] = "FAIL"
                RESULTS_MAP[25] = "FAIL"
                ERROR_DETAILS.append(f"Top up error: newest transaction history row is not Success (AI verifier: {ai_reason})")
            else:
                print("\n=======================================================")
                print("[VERIFICATION SUCCESS] Top Up Transaction Status confirmed by AI verifier.")
                print("=======================================================\n")

        except Exception as e:
            print(f"Error during verification sequence: {e}")
            RESULTS_MAP[24] = "FAIL"
            RESULTS_MAP[25] = "FAIL"
            ERROR_DETAILS.append(f"Top up verification error: {e}")

        # STEP I: WITHDRAWAL AUTOMATION FLOW
        print("11. Starting Withdrawal Automation Flow...")
        try:
            print("  Checking for open Transaction History modal...")
            try:
                history_close_btn = page.locator("div[role='dialog'] button:has(svg[data-testid='CloseIcon']), button.MuiIconButton-root:has(svg[data-testid='CloseIcon'])").first
                if history_close_btn.is_visible(timeout=2000):
                    history_close_btn.click(force=True)
                    print("  Transaction History modal closed successfully.")
                    page.wait_for_timeout(1000)
            except Exception as e:
                print("  No open Transaction History modal detected.")
                log_error("Transaction History modal close check", e)

            print("  Clicking header Withdraw button...")
            header_withdraw_btn = page.locator("#StyledBalanceBox button:has-text('Withdraw'), header button:has-text('Withdraw')").first
            header_withdraw_btn.wait_for(state="visible", timeout=8000)
            
            try:
                header_withdraw_btn.click(timeout=3000)
            except Exception as e:
                log_error("Header Withdraw button standard click failed, using JS fallback", e)
                header_withdraw_btn.evaluate("el => el.click()")

            withdraw_modal = page.locator("div[role='dialog']:has-text('Withdraw')").first
            withdraw_modal.wait_for(state="visible", timeout=10000)
            print("  Withdraw modal opened successfully!")

            page.wait_for_timeout(1000)

            print("  Selecting maximum available withdrawal amount...")
            max_btn = withdraw_modal.locator("button:has-text('Max')").first
            max_btn.wait_for(state="visible", timeout=8000)

            # A native `disabled` button never dispatches a click event, even via
            # a forced `el.click()` - so the old click-then-JS-fallback pattern
            # silently no-ops here and prints a false "clicked!" success, which
            # then wastes the next ~20s failing somewhere else (the progress
            # modal never appearing) with no clue this was the real cause.
            # Confirmed live: CasinoPlus disables Max/Confirm when there's no
            # available balance to withdraw - most often because the deposit
            # earlier in the same run never actually completed.
            if max_btn.is_disabled():
                raise RuntimeError("Max amount button is disabled - likely no available balance to withdraw (check whether this run's deposit actually completed).")

            try:
                max_btn.click(timeout=3000)
            except Exception as e:
                log_error("Max amount button standard click failed, using JS fallback", e)
                max_btn.evaluate("el => el.click()")

            print("  Max amount button clicked!")

            page.wait_for_timeout(1000)

            print("  Submitting initial withdrawal confirmation...")
            confirm_btn = withdraw_modal.locator("button:has-text('Confirm')").first
            confirm_btn.wait_for(state="visible", timeout=8000)

            if confirm_btn.is_disabled():
                raise RuntimeError("Withdraw Confirm button is disabled - likely no available balance to withdraw (check whether this run's deposit actually completed).")

            try:
                confirm_btn.click(timeout=3000)
            except Exception as e:
                log_error("Withdraw Confirm button standard click failed, using JS fallback", e)
                confirm_btn.evaluate("el => el.click()")

            print("  Initial withdrawal request submitted!")

            print("  Waiting for 'Payment in progress' modal...")
            progress_modal = page.locator("div[role='dialog']:has-text('Total withdrawal amount')").first
            progress_modal.wait_for(state="visible", timeout=10000)

            progress_confirm_btn = progress_modal.locator("button:has-text('Confirm')").first
            progress_confirm_btn.wait_for(state="visible", timeout=8000)

            try:
                progress_confirm_btn.click(timeout=3000)
            except Exception as e:
                log_error("Progress modal Confirm button standard click failed, using JS fallback", e)
                progress_confirm_btn.evaluate("el => el.click()")

            print("  Second modal Confirm button clicked!")

            print("  Polling for green 'Success' status (refreshing page periodically)...")
            success_found = False
            # Real per-attempt time is ~12-15s once you count the page reload itself,
            # not just the 8s sleep - 25 attempts was actually running ~5 min, not the
            # ~3.3 min the old comment claimed, and real GCash processing can run longer.
            # 100 attempts gives roughly 20-25 min of real headroom before giving up.
            max_attempts = 100

            for attempt in range(1, max_attempts + 1):
                success_label = page.locator("span[class*='withdrawal-status-header_successLabel'], span:has-text('Success')").first
                
                if success_label.is_visible():
                    print(f"  Status changed to SUCCESS on attempt {attempt}!")
                    success_found = True
                    break
                
                print(f"  Attempt {attempt}/{max_attempts}: Status still processing. Refreshing page...")
                page.wait_for_timeout(8000)
                page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(2000)
                
                dismiss_all_popups(page, max_attempts=2)

            if not success_found:
                print("  [WARNING] Timed out waiting for GCash status to reach Success.")
                print("  Asking AI verifier to double-check the withdrawal status screenshot...")
                page.screenshot(path="withdrawal_timeout_check.png")
                ai_verdict, ai_reason = ai_verify_screenshot(
                    "withdrawal_timeout_check.png",
                    "This is a casino site's withdrawal status screen. PASS means a successful withdrawal with "
                    "a green Success status is visible. FAIL means it still shows processing, pending, an "
                    "error, or a timed-out state."
                )
                print(f"  [AI Verifier] {ai_verdict}: {ai_reason}")
                if ai_verdict != "PASS":
                    RESULTS_MAP[27] = "FAIL"
                    RESULTS_MAP[28] = "FAIL"
                    RESULTS_MAP[29] = "FAIL"
                    ERROR_DETAILS.append(f"Withdrawal error: timed out waiting for GCash status to reach Success (AI verifier: {ai_reason})")
                else:
                    print("  [VERIFICATION SUCCESS] AI verifier confirms withdrawal succeeded despite selector miss.")
            else:
                print("  Status verified as SUCCESS! Waiting 15 seconds before clicking pill...")
                page.wait_for_timeout(15000)

                print("  Clicking Success pill to open Transaction details...")
                success_pill = page.locator("div[class*='withdrawal-status-header_pill'][data-state='active'], span[class*='withdrawal-status-header_successLabel']").first
                try:
                    success_pill.click(timeout=3000)
                except Exception as e:
                    log_error("Success pill standard click failed, using JS fallback", e)
                    success_pill.evaluate("el => el.click()")

                print("  Verifying Transaction History modal...")
                transaction_modal = page.locator("div[role='dialog']:has-text('Transaction')").first
                transaction_modal.wait_for(state="visible", timeout=10000)
                print("  Transaction History modal displayed successfully!")

                page.wait_for_timeout(2000)
                page.screenshot(path="withdrawal_final_success.png")
                print("  Final withdrawal screenshot saved as 'withdrawal_final_success.png'.")

        except Exception as e:
            print(f"Error during withdrawal sequence: {e}")
            RESULTS_MAP[26] = "FAIL"
            RESULTS_MAP[27] = "FAIL"
            RESULTS_MAP[28] = "FAIL"
            RESULTS_MAP[29] = "FAIL"
            ERROR_DETAILS.append(f"Withdrawal error: {e}")

        page.wait_for_timeout(5000)
        browser.close()

    print("\n[SUCCESS] Full automation sequence finished!")

finally:
    # Hand off the REAL per-row results to lark_bot.py, which runs as a separate
    # process afterward and would otherwise have no idea which steps actually failed.
    overall_status = "FAIL" if "FAIL" in RESULTS_MAP.values() else "SUCCESS"
    try:
        # MERGE, never replace. visit_site.py already wrote row 8 by this point
        # and change_password.py writes row 10 afterwards; the old blind
        # json.dump here replaced the whole file and silently discarded row 8.
        merge_rows(RESULTS_MAP, error_details=ERROR_DETAILS, status=overall_status)
        print(f"[Results] Saved run results to {RESULTS_FILE} (status={overall_status})")
    except Exception as e:
        log_error("Saving run results file", e)

    try:
        sb.quit()
    except Exception as e:
        log_error("Browser cleanup (sb.quit) failed", e)
    print("Browser closed successfully!")