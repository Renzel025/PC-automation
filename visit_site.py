import os
import re
import time

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright
from window_utils import get_display_bounds, position_scrcpy_window
from results_store import merge_rows

load_dotenv()

# Spreadsheet row 8 - "Sign In | v4.1 | Need to check the current version".
# script.py deliberately no longer carries a default for this row, so this
# stage's verdict is what reaches the sheet - see results_store.py for why
# the write has to merge.
VERSION_ROW = 8
EXPECTED_VERSION = os.getenv("EXPECTED_SITE_VERSION", "v4.1")

# The footer reads "(c)2022-2026 CASINO PLUS ALL RIGHTS RESERVED    v4.1".
# Tolerates "v4.1", "V 4.1" and a future "v4.1.2".
VERSION_RE = re.compile(r"\bv\s*(\d+(?:\.\d+)+)", re.I)


def clear_accept_banner(page, wait_s=10):
    """PAGCOR notice / cookie Accept overlay.

    Polled rather than the single `click(timeout=1500)` the older scripts use:
    the banner can render a beat after load, and on slower machines a one-shot
    attempt misses it entirely. While it is up it sits over the footer, so the
    version check below would either fail to scroll or read the banner's text
    instead of the copyright line.

    Duplicated from change_password.py rather than shared - script.py can't be
    imported (its module level IS the whole test run) and there is no
    page-utils module in this repo yet."""
    deadline = time.time() + wait_s
    while time.time() < deadline:
        try:
            btn = page.locator("button:has-text('Accept')").first
            if btn.is_visible(timeout=500):
                btn.click(force=True)
                print("Accept banner cleared.")
                return True
        except Exception:
            pass
        page.wait_for_timeout(500)
    print("No Accept banner appeared.")
    return False


AT_BOTTOM_JS = "window.scrollY + window.innerHeight >= document.body.scrollHeight - 2"


def scroll_to_footer(page, max_steps=24, step_px=700, pause_ms=220):
    """Scroll to the bottom in visible steps, stopping once the bottom is
    actually reached.

    Stepped rather than one jump so the scroll is visible in the screen
    recording - but the step count must not be fixed. The first version fired
    a flat 14 x 1200px wheel events regardless of page height (~16,800px of
    scrolling); on any shorter page the surplus events all land with the page
    already at the bottom, which is the rapid stuttering visible in the
    recording. max_steps is now only a safety cap for a lazy-loading page that
    keeps growing, not the expected number of scrolls."""
    steps = 0
    for _ in range(max_steps):
        try:
            if page.evaluate(AT_BOTTOM_JS):
                break
            page.mouse.wheel(0, step_px)
        except Exception:
            break
        steps += 1
        page.wait_for_timeout(pause_ms)

    # Land exactly at the bottom even if wheel events were swallowed by an
    # overlay or a custom scroll container.
    try:
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    except Exception:
        pass
    print(f"Scrolled to the footer in {steps} step(s).")
    page.wait_for_timeout(1500)


def read_footer_text(page):
    """Scroll to the bottom and return the footer's text, plus which locator
    found it."""
    scroll_to_footer(page)

    candidates = (
        ("footer element", lambda: page.locator("footer").last),
        ("copyright text", lambda: page.get_by_text(re.compile(r"ALL RIGHTS RESERVED", re.I)).last),
        ("page body", lambda: page.locator("body")),
    )
    for how, build in candidates:
        try:
            loc = build()
            if loc.count() == 0:
                continue
            text = loc.inner_text(timeout=5000)
            if text and text.strip():
                return text, how
        except Exception:
            continue
    return "", "nothing"


def check_site_version(page):
    """Verify the footer version against EXPECTED_VERSION and report row 8.

    Deliberately never raises and never exits non-zero: this runs as the FIRST
    pipeline stage under `set -e`, so failing here would abort the whole run
    (deposit, withdrawal, live chat - none of which depend on the version) and
    report a single wrong version number as a total pipeline failure. A
    mismatch is recorded as a FAILED row instead, which still turns the Lark
    card red via results_store's escalate-only status."""
    text, how = read_footer_text(page)
    if not text.strip():
        print("[Version] Could not read any footer text - marking row 8 FAILED.")
        merge_rows({VERSION_ROW: "FAIL"}, error_details=["Site version: footer text unreadable"])
        return

    # Prefer the copyright line; the version sits on it, and matching there
    # avoids picking up an unrelated "v1.2" elsewhere on the page.
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    target = next((ln for ln in lines if "RIGHTS RESERVED" in ln.upper()), None)
    match = VERSION_RE.search(target) if target else None
    if not match:
        match = VERSION_RE.search(text)

    if not match:
        tail = " / ".join(lines[-6:])[:300]
        print(f"[Version] No version string found in the footer (via {how}).")
        print(f"[Version] Footer tail was: {tail!r}")
        merge_rows(
            {VERSION_ROW: "FAIL"},
            error_details=[f"Site version: no version found in footer (tail: {tail[:150]})"],
        )
        return

    found = f"v{match.group(1)}"
    expected = EXPECTED_VERSION if EXPECTED_VERSION.lower().startswith("v") else f"v{EXPECTED_VERSION}"
    if target:
        print(f"[Version] Footer line: {target!r}")
    if found.lower() == expected.lower():
        print(f"[Version] PASS - site reports {found}, matching the expected {expected} (via {how}).")
        merge_rows({VERSION_ROW: "PASS"})
    else:
        print(f"[Version] FAIL - site reports {found}, expected {expected} (via {how}).")
        merge_rows(
            {VERSION_ROW: "FAIL"},
            error_details=[f"Site version: found {found}, expected {expected}"],
        )


def type_url_with_suggestions():
    # --start-maximized just maximizes on whatever display Chrome defaults to,
    # which is exactly why this used to open on the wrong monitor - explicit
    # position/size args pin it to the same target display as main.py/script.py.
    x, y, width, height = get_display_bounds()
    chrome_width = int(width * 0.75)

    with sync_playwright() as p:
        # Launch browser visibly
        browser = p.chromium.launch(
            headless=False,
            args=[f"--window-position={x},{y}", f"--window-size={chrome_width},{height}"]
        )
        context = browser.new_context(no_viewport=True)
        page = context.new_page()
        position_scrcpy_window()

        target_url = "https://www.casinofortunegate.com"
        
        # 1. Open Google (or blank page with a search bar) so the address bar is clean
        page.goto("https://www.google.com")
        page.wait_for_timeout(1000)

        # 2. Focus the browser address bar (Ctrl+L or Alt+D)
        print("Focusing address bar...")
        page.keyboard.press("Control+L" if page.evaluate("navigator.platform.includes('Mac')") else "Alt+D")
        page.wait_for_timeout(500)

        # 3. Type the URL slowly (character by character) to show the dropdown suggestions
        print(f"Typing URL to show suggestions: {target_url}")
        page.keyboard.type(target_url, delay=80)
        
        # Pause for a second so you can see the autocomplete dropdown list
        print("Displaying autocomplete suggestion box...")
        page.wait_for_timeout(1500)

        # 4. Press Enter to load the page
        print("Pressing Enter to load...")
        page.keyboard.press("Enter")

        # 5. Wait for network load and verify HTTP 200
        # The typed-and-Enter step above can occasionally get submitted as a
        # Google search instead of a direct navigation, landing on Google's own
        # "unusual traffic" bot-check page (confirmed live: the address bar
        # showed google.com/search?q=https://www.casinofortunegate...). That
        # page keeps background requests alive, so it never reaches network-
        # idle - which used to throw here and skip the direct re-navigation
        # below entirely, leaving the browser stuck on Google's block page as
        # the final state. Giving the networkidle wait its own try/except keeps
        # that from swallowing the recovery: the explicit page.goto(target_url)
        # below always runs regardless, which is what actually clears it - it's
        # Google's own interstitial, not the target site, so navigating
        # straight to the target again bypasses it entirely.
        try:
            page.wait_for_load_state("networkidle", timeout=60000)
        except Exception as e:
            print(f"Networkidle wait note: {e}")

        try:
            current_response = page.goto(target_url, wait_until="domcontentloaded")
            if "google.com/sorry" in page.url:
                print("Still on Google's bot-check page - refreshing once more...")
                current_response = page.goto(target_url, wait_until="domcontentloaded")

            if current_response and current_response.status == 200:
                print("HTTP 200 OK confirmed! Closing browser now...")
            else:
                status = current_response.status if current_response else "Unknown"
                print(f"Loaded with status: {status}. Closing browser now...")
        except Exception as e:
            print(f"Navigation complete with note: {e}")

        # Scroll to the footer and check the version before closing. Wrapped
        # so a failure here can't take down the warm-up stage (and with it the
        # whole run) - check_site_version already handles its own outcomes.
        try:
            # Clear the banner BEFORE scrolling - it overlays the footer.
            clear_accept_banner(page)
            print("Scrolling to the footer to check the site version...")
            check_site_version(page)
        except Exception as e:
            print(f"[Version] Version check errored, marking row {VERSION_ROW} FAILED: {e}")
            try:
                merge_rows({VERSION_ROW: "FAIL"}, error_details=[f"Site version check errored: {e}"])
            except Exception as inner:
                print(f"[Version] Could not even record the failure: {inner}")

        # Quick final pause before closing
        page.wait_for_timeout(1500)
        browser.close()

if __name__ == "__main__":
    type_url_with_suggestions()