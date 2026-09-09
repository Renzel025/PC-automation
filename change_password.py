"""
change_password.py - final pipeline stage: verifies the Change Password
function end to end, then restores the original password.

Flow:
  1. Login with the current .env PASSWORD
  2. Profile modal -> Account Management -> Change Password tab
  3. Change the password to a temporary one
  4. Log out, then log back in with the temporary password  <- the real check
  5. Change the password back to the original .env PASSWORD
  6. Log out

Safety: this script MUST leave the account on the original password, or the
next run's login (script.py) fails. A candidate list tracks what the live
password could be at every point; on any error a rollback logs back in with
each candidate and restores the original. If even the rollback fails,
downloaded_files/password_state.json records the candidates so a human can
recover the account, and the script exits 1 so run.sh reports FAIL to Lark.
"""

import json
import os
import re
import sys
import time

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright
from seleniumbase import sb_cdp
from window_utils import arrange_recording_layout
from cloudflare_utils import solve_cloudflare

load_dotenv()

USERNAME = os.getenv("USERNAME")
PASSWORD = os.getenv("PASSWORD")

if not USERNAME or not PASSWORD:
    raise ValueError("Error: USERNAME or PASSWORD missing from environment variables or .env file!")

# Same length/charset as the real password so it can't trip a site-side
# password rule the real one doesn't. Reversal collides on palindromes,
# hence the suffix fallback. Overridable via CHANGE_PASSWORD_TEMP in .env.
TEMP_PASSWORD = os.getenv("CHANGE_PASSWORD_TEMP") or (
    PASSWORD[::-1] if PASSWORD[::-1] != PASSWORD else PASSWORD + "9"
)

LOGIN_URL = "https://www.casinoplus.com/home/?popup=login"
STATE_FILE = "downloaded_files/password_state.json"

# --ensure-only: skip the test entirely and just guarantee the account is on
# the .env password. run.sh's pre-flight uses this to repair a run that died
# mid-change, BEFORE script.py (which logs in by password) gets a chance to
# fail and abort the run under `set -e`.
ENSURE_ONLY = "--ensure-only" in sys.argv

# Spreadsheet row 10 - "Sign In | Password | Test the function if working or
# not (no error)" - see script.py's RESULTS_MAP and sheet_updater.py's
# standard_rows, which must both keep listing this row.
RESULT_ROW = 10
RESULTS_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "downloaded_files", "last_run_results.json"
)

# Same header locator script.py's step 10 uses to find the logged-in profile
# section - presence/absence of this is how login state is decided throughout.
AVATAR_SELECTOR = (
    "header p:has-text('RENZEL'), "
    "header .MuiAvatar-root, "
    "header img[alt*='VIP Card']"
)

# This app mixes MUI Dialog (role='dialog') with raw MUI Modal, which renders
# role='presentation' and NO role='dialog' anywhere inside. Confirmed live
# from a click-interception log naming
# `<div role="presentation" class="MuiModal-root">`. So a bare
# div[role='dialog'] scope silently matches nothing for those modals - which
# is why the logout-confirm dialog was never found. Scope through this
# instead of role='dialog' alone.
MODAL_SCOPES = (
    "div[role='dialog']:visible",
    "div[role='presentation'] .MuiPaper-root:visible",
    "div[class*='MuiModal-root']:visible",
    "div[class*='MuiDialog-root']:visible",
)

# Known-present control inside the profile modal, used both to navigate and
# as the modal's readiness signal. Same two-shape hedge script.py uses.
ACCOUNT_MGMT_SELECTOR = (
    "div[role='dialog'] button:has-text('Account Management'), "
    "div[role='dialog'] .MuiButton-root:has-text('Account Management'), "
    "div[role='presentation'] button:has-text('Account Management')"
)

# Confirmed live in DevTools - the logout control is a plain MUI contained
# button whose entire text is the single word "Logout" (plus an empty
# MuiTouchRipple span):
#   <button class="MuiButtonBase-root MuiButton-root MuiButton-contained ...
#           css-13z742i" tabindex="0" type="button">Logout<span
#           class="MuiTouchRipple-root ..."></span></button>
# The css-* hash is emotion-generated and changes on rebuild, so match on the
# stable MuiButton-root class + text instead.
LOGOUT_SELECTOR = (
    "div[role='dialog']:visible button.MuiButton-root:text-is('Logout'), "
    "div[role='dialog']:visible button:has-text('Logout'), "
    "div[role='presentation'] button:text-is('Logout'), "
    "button.MuiButton-root:text-is('Logout')"
)

# Fallback for a future relabel. Matches Logout / Log out / Log-out / Sign
# out, any case. Note a literal :has-text('Log out') misses "Logout"
# outright - has-text is case-insensitive but does NOT ignore whitespace,
# which is precisely why the first version of this never clicked anything.
LOGOUT_TEXT_RE = re.compile(r"\b(log|sign)\s*-?\s*out\b", re.I)

# Clicking Logout raises a second dialog - confirmed live from the failure
# screenshot: "Are you sure to log out of the account?" with Cancel / Logout.
# Its confirm button is labelled "Logout" AGAIN, not Confirm/OK/Yes, so a
# generic confirm-button list matches nothing here and the dialog just sits
# open with the session still alive.
LOGOUT_CONFIRM_RE = re.compile(r"are you sure.*log\s*-?\s*out|log\s*-?\s*out of the account", re.I)


def log_error(context, exc):
    print(f"  [Debug] {context}: {type(exc).__name__}: {exc}")


def clear_accept_banner(page, wait_s=10):
    """PAGCOR notice / cookie Accept overlay. Polls instead of a one-shot
    1.5s try - on slower machines the modal renders after the old window
    closed and then blocked every later click (confirmed on the second PC)."""
    deadline = time.time() + wait_s
    while time.time() < deadline:
        try:
            btn = page.locator("button:has-text('Accept')").first
            if btn.is_visible(timeout=500):
                btn.click(force=True)
                print("  Accept banner cleared.")
                return True
        except Exception:
            pass
        page.wait_for_timeout(500)
    return False


def dismiss_popups(page, max_attempts=4):
    """Trimmed copy of script.py's dismiss_all_popups (script.py can't be
    imported - its module level IS the whole test run)."""
    for i in range(max_attempts):
        closed_any = False
        for sel in (
            "button:has-text('Got It')",
            "button:has-text('Agree')",
            "[role='button']:has-text('Got It')",
        ):
            try:
                btn = page.locator(sel).last
                if btn.is_visible(timeout=800):
                    btn.click(force=True)
                    closed_any = True
                    page.wait_for_timeout(800)
            except Exception:
                pass
        for sel in (
            "img[class*='close-btn']",
            "div[class*='ccms-popup'] img",
            "[aria-label='Close']",
            ".modal-close",
        ):
            try:
                btn = page.locator(sel).first
                if btn.is_visible(timeout=400):
                    btn.click(force=True)
                    closed_any = True
                    page.wait_for_timeout(800)
                    break
            except Exception:
                pass
        if not closed_any:
            break


def is_logged_in(page, timeout_ms=8000):
    try:
        page.locator(AVATAR_SELECTOR).first.wait_for(state="visible", timeout=timeout_ms)
        return True
    except Exception:
        return False


def reset_to_login_page(page, sb):
    """Hard reset to a clean login page. Reloading is the only reliable way to
    clear a stacked modal whose dismiss control we can't identify - and a MUI
    backdrop over the form makes every click underneath it time out rather
    than fail fast."""
    try:
        sb.goto(LOGIN_URL)
        time.sleep(3)
        clear_accept_banner(page, wait_s=8)
        dismiss_popups(page, max_attempts=2)
        return True
    except Exception as e:
        log_error("Resetting to the login page", e)
        return False


def login_modal_open(page, timeout_ms=2000):
    """Whether the login modal is up. Judged by the tab strip, NEVER by
    input[type='password']: the modal opens on the "Verification Code Login"
    (OTP) tab, which has no password field at all - only the phone/email and
    4-digit code inputs. Gating modal-presence on the password field is what
    made this hang, since that field cannot exist until the Password Login
    tab is clicked, which happens after this."""
    for sel in ("text=Password Login", "input[type='password']"):
        try:
            if page.locator(sel).first.is_visible(timeout=timeout_ms):
                return True
        except Exception:
            pass
    return False


def open_login_modal(page, sb):
    """Fresh loads open it via ?popup=login; after a logout we need the
    header Login/Register button instead, with a reload as last resort."""
    if login_modal_open(page):
        return
    for sel in (
        "header button:has-text('Login')",
        "button:has-text('Login/Register')",
        "text=Login/Register",
    ):
        try:
            btn = page.locator(sel).first
            if btn.is_visible(timeout=1500):
                btn.click(force=True)
                break
        except Exception:
            pass
    if login_modal_open(page, timeout_ms=5000):
        return
    print("  Login modal didn't open from the header button, reloading with ?popup=login...")
    sb.goto(LOGIN_URL)
    time.sleep(3)
    clear_accept_banner(page, wait_s=8)
    if not login_modal_open(page, timeout_ms=10000):
        raise RuntimeError("Login modal never opened - cannot reach the Password Login tab.")


def select_password_tab(page):
    """Must run BEFORE any input[type='password'] lookup - the modal defaults
    to the OTP tab and the password field does not exist until this click.
    Same step as script.py/withdraw.py's "3. Switched to Password Login tab",
    except the switch is verified here instead of warned-about-and-ignored:
    if the click silently missed, the fill below would fail with a far less
    obvious error."""
    tab = page.locator("text=Password Login").first
    tab.wait_for(state="visible", timeout=8000)
    tab.click(force=True)
    page.wait_for_timeout(800)
    try:
        page.locator("input[type='password']").first.wait_for(state="visible", timeout=8000)
    except Exception:
        # One retry - the tab is a plain div in this modal and the first
        # click occasionally doesn't register, same as the profile avatar.
        tab.click(force=True)
        page.wait_for_timeout(800)
        page.locator("input[type='password']").first.wait_for(state="visible", timeout=8000)
    print("  Switched to the Password Login tab.")


def login(page, sb, password):
    """Returns True when the header avatar confirms a logged-in session."""
    open_login_modal(page, sb)

    # The Turnstile widget is embedded inside this login modal, so it has to
    # be solved before every submit, not just on first page load. Solved
    # before the tab switch, matching the order script.py/withdraw.py use.
    solve_cloudflare(sb)

    select_password_tab(page)

    # force=True on every click here, matching the rest of this file and
    # script.py. Without it a leftover modal's backdrop "intercepts pointer
    # events" and the click burns the full 30s default timeout - confirmed
    # live on the retry after a rejected password, where Playwright named
    # MuiBackdrop-root/MuiModal-backdrop as the interceptor. fill() and
    # press_sequentially() focus via the DOM and are not hit-tested, so only
    # the clicks needed this.
    user_input = page.locator("input[placeholder*='Email'], input[placeholder*='09XX']").first
    user_input.click(force=True)
    user_input.fill("")
    user_input.press_sequentially(str(USERNAME), delay=40)

    pass_input = page.locator("input[type='password'], input[placeholder*='Password']").first
    pass_input.click(force=True)
    pass_input.fill("")
    pass_input.press_sequentially(str(password), delay=40)
    page.wait_for_timeout(300)

    page.locator("button").filter(has_text="Login").last.click(force=True, timeout=15000)
    page.wait_for_timeout(2500)
    dismiss_popups(page)
    return is_logged_in(page, timeout_ms=12000)


def profile_modal_ready(page, timeout_ms=4000):
    """Readiness is judged by a control known to live INSIDE the profile modal,
    not by div[role='dialog'] merely existing: this app keeps several dialogs
    in the DOM at once, so `.first` can match a hidden or unrelated one and
    report the modal open before it is - the same false-positive class as the
    old password-field check in open_login_modal."""
    for sel in (ACCOUNT_MGMT_SELECTOR,) + MODAL_SCOPES:
        try:
            if page.locator(sel).first.is_visible(timeout=timeout_ms):
                return True
        except Exception:
            pass
    return False


def open_profile_modal(page):
    avatar = page.locator(AVATAR_SELECTOR).first
    avatar.wait_for(state="visible", timeout=8000)
    # Same re-click fallback script.py's step 10 needs when the first click
    # doesn't register.
    for attempt in (1, 2):
        avatar.click(force=True)
        page.wait_for_timeout(1500)
        if profile_modal_ready(page):
            return
        if attempt == 1:
            print("  Profile modal not detected, re-clicking the avatar...")
    raise RuntimeError("Profile modal never opened after two avatar clicks.")


def dump_dialog_controls(page, label="visible dialog"):
    """Print every clickable label in the visible dialog. Nothing in this repo
    has ever logged out of the WEB app (script.py's 'log out' handling is the
    phone-side inactivity popup), so the real markup/label of the logout
    control is unverified - when the lookup misses, this is what tells the
    next run what to actually match on."""
    try:
        scope = page.locator(", ".join(MODAL_SCOPES)).last
        texts = scope.locator("button, [role='button'], .MuiButton-root, li, a").all_inner_texts()
        labels = [t.strip().replace("\n", " / ") for t in texts if t.strip()]
        print(f"  [Debug] Controls in the {label}: {labels[:40]}")
    except Exception as e:
        log_error(f"Dumping controls in the {label}", e)


def click_logout(page):
    """Find and click the logout control.

    Tries the confirmed LOGOUT_SELECTOR first, then falls back to a regex
    sweep. The fallback exists because the original :has-text('Log out')
    silently matched nothing at all: has-text is case-insensitive but
    substring-LITERAL, so it never matched the real one-word "Logout" label.
    The sweep runs inside the dialog first, then page-wide (a relabelled
    control may sit in a dropdown or drawer rather than a role=dialog), and
    prefers clickable shapes before any text node."""
    # Scan for the first VISIBLE match instead of taking .first: the last
    # alternative in LOGOUT_SELECTOR is unscoped, so .first resolves to
    # whichever match comes first in DOM order - which may be a hidden one in
    # another drawer, making is_visible() false and skipping this whole path.
    # Confirmed live: the run that clicked logout successfully reported
    # "clickable match", i.e. it had fallen through to the sweep below.
    try:
        loc = page.locator(LOGOUT_SELECTOR)
        for i in range(loc.count()):
            item = loc.nth(i)
            try:
                if not item.is_visible(timeout=500):
                    continue
                item.scroll_into_view_if_needed(timeout=2000)
                item.click(force=True)
                print(f"  Clicked logout (confirmed selector, match {i + 1}).")
                return True
            except Exception as e:
                log_error(f"Logout confirmed-selector click {i + 1}", e)
    except Exception as e:
        log_error("Logout click via the confirmed selector", e)

    print("  Confirmed logout selector missed - falling back to a text sweep...")
    scopes = (
        ("profile dialog", lambda: page.locator(", ".join(MODAL_SCOPES)).last),
        ("page", lambda: page),
    )
    clickable = "button, [role='button'], .MuiButton-root, .MuiMenuItem-root, li, a"
    for scope_name, get_scope in scopes:
        for how, build in (
            ("clickable", lambda s: s.locator(clickable).filter(has_text=LOGOUT_TEXT_RE)),
            ("any text", lambda s: s.get_by_text(LOGOUT_TEXT_RE)),
        ):
            try:
                loc = build(get_scope())
                count = loc.count()
            except Exception as e:
                log_error(f"Building the {how} logout locator in the {scope_name}", e)
                continue

            # Smallest-first. has_text matches any element whose SUBTREE holds
            # the text, so a wrapper li/a enclosing the whole modal matches
            # too and would swallow the click; the real control is the
            # tightest box around the label.
            sized = []
            for i in range(count):
                item = loc.nth(i)
                try:
                    if not item.is_visible(timeout=500):
                        continue
                    box = item.bounding_box()
                    area = (box["width"] * box["height"]) if box else float("inf")
                    sized.append((area, i, item))
                except Exception:
                    continue
            sized.sort(key=lambda t: t[0])

            for area, i, item in sized:
                try:
                    item.scroll_into_view_if_needed(timeout=2000)
                    item.click(force=True)
                    print(
                        f"  Clicked logout ({how} match {i + 1}/{count} in the "
                        f"{scope_name}, {int(area)}px area)."
                    )
                    return True
                except Exception as e:
                    log_error(f"Logout {how} click {i + 1}/{count} in the {scope_name}", e)
    return False


def change_password(page, old_pw, new_pw):
    """Profile -> Account Management -> Change Password tab -> fill -> Confirm.
    Raises when the site visibly rejects the change or the outcome stays
    ambiguous - the caller decides what that means for the candidate list."""
    page.keyboard.press("Escape")
    page.wait_for_timeout(500)
    open_profile_modal(page)

    acct_btn = page.locator(ACCOUNT_MGMT_SELECTOR).first
    acct_btn.wait_for(state="visible", timeout=8000)
    acct_btn.click(force=True)
    page.wait_for_timeout(2000)

    tab = page.locator(
        "div[role='dialog'] :text('Change Password'), "
        "div[role='presentation'] :text('Change Password')"
    ).first
    tab.wait_for(state="visible", timeout=8000)
    tab.click(force=True)

    # Stable MUI ids confirmed in DevTools: #oldPassword / #newPassword /
    # #confirmPassword, with an exact-text Confirm button next to a
    # 'Forgot Password' one (hence text-is, not has-text).
    old_input = page.locator("#oldPassword")
    old_input.wait_for(state="visible", timeout=8000)
    for locator, value in (
        (old_input, old_pw),
        (page.locator("#newPassword"), new_pw),
        (page.locator("#confirmPassword"), new_pw),
    ):
        locator.click()
        locator.fill("")
        locator.press_sequentially(str(value), delay=40)
        page.wait_for_timeout(200)

    # No force - Playwright then waits for the button to become enabled,
    # which it only does once all three fields validate.
    page.locator(
        "div[role='dialog'] button:text-is('Confirm'), "
        "div[role='presentation'] button:text-is('Confirm')"
    ).first.click(timeout=10000)

    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            err = page.locator("text=/incorrect|invalid|not match|wrong password|failed/i").first
            if err.is_visible(timeout=300):
                raise RuntimeError(f"Site rejected the password change: {err.inner_text()[:120]}")
        except RuntimeError:
            raise
        except Exception:
            pass
        try:
            if page.locator("text=/success/i").first.is_visible(timeout=300):
                print("  Password change confirmed by success message.")
                page.wait_for_timeout(1000)
                page.keyboard.press("Escape")
                return
        except Exception:
            pass
        try:
            if not page.locator("#oldPassword").is_visible(timeout=300):
                print("  Change Password form closed - treating as success.")
                return
        except Exception:
            return
        page.wait_for_timeout(500)
    raise RuntimeError("Password change outcome ambiguous: no success or error signal within 12s.")


def logout_confirm_showing(page):
    """Diagnostic only - is the 'Are you sure to log out of the account?'
    dialog still on screen? Used to explain a stuck logout, never to drive
    the click (matching that dialog's container is exactly what failed)."""
    for scope_sel in MODAL_SCOPES + ("body",):
        try:
            if page.locator(scope_sel).filter(has_text=LOGOUT_CONFIRM_RE).last.is_visible(timeout=500):
                return True
        except Exception:
            pass
    return False


def wait_logged_out(page, timeout_s=8):
    """Poll for the header avatar to disappear - the header takes a moment to
    swap it back to a Login/Register button."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not is_logged_in(page, timeout_ms=1000):
            return True
        page.wait_for_timeout(500)
    return False


def logout(page):
    page.keyboard.press("Escape")
    page.wait_for_timeout(500)
    dismiss_popups(page, max_attempts=2)
    if not is_logged_in(page, timeout_ms=3000):
        print("  Already logged out.")
        return
    open_profile_modal(page)

    # Click Logout, check, click again. Logging out takes TWO clicks on the
    # same label: the first opens "Are you sure to log out of the account?"
    # whose confirm button is ALSO "Logout" (next to a Cancel). Driving that
    # second click by matching the dialog's container/text was tried and
    # failed live - the dialog was never matched, so it stayed open and its
    # backdrop then swallowed every later click, which is what made the
    # rollback fail too ("Profile modal never opened"). Re-using click_logout
    # needs no assumption about the confirm dialog's markup, and it filters by
    # LOGOUT_TEXT_RE so it can never hit Cancel.
    for attempt in (1, 2, 3):
        if not click_logout(page):
            if attempt == 1:
                # Log what IS on screen before failing, so the real label is
                # known next run instead of guessing at another selector blind.
                dump_dialog_controls(page, label="profile modal")
                raise RuntimeError(
                    "Could not find the logout control in the profile modal - see the "
                    "[Debug] control dump above for its real label."
                )
            break
        if wait_logged_out(page, timeout_s=6):
            print(f"  Logged out (after {attempt} Logout click(s)).")
            return
        print(f"  Still logged in after Logout click {attempt} - looking for a confirm button...")

    if logout_confirm_showing(page):
        dump_dialog_controls(page, label="logout confirmation dialog")
        raise RuntimeError(
            "The 'Are you sure to log out' dialog is still open after 3 Logout clicks - "
            "its confirm button was never hit; see the [Debug] control dump above."
        )
    dump_dialog_controls(page, label="screen after the logout clicks")
    raise RuntimeError("Logout clicks did not end the session - avatar still visible.")


def ensure_original_password(page, sb, candidates):
    """Best-effort recovery: whatever state the flow died in, try to leave
    the account on the original PASSWORD. candidates is ordered
    most-likely-live-first."""
    # Reload FIRST. The flow may have died with a modal open, and a modal
    # backdrop swallows every click underneath it - confirmed live: a stuck
    # logout-confirm dialog made all three rollback attempts fail with
    # "Profile modal never opened" / "Login modal never opened", so the
    # rollback never even reached a password field. A reload is the only
    # reliable way to clear an overlay whose dismiss control we couldn't find.
    try:
        sb.goto(LOGIN_URL)
        time.sleep(3)
        clear_accept_banner(page, wait_s=8)
        dismiss_popups(page, max_attempts=2)
        print("  Reloaded the page to clear any stuck modal before rolling back.")
    except Exception as e:
        log_error("Reloading before rollback", e)

    if is_logged_in(page, timeout_ms=3000):
        for cand in candidates:
            if cand == PASSWORD:
                continue
            try:
                change_password(page, cand, PASSWORD)
                return True
            except Exception as e:
                log_error(f"Rollback change with candidate old-password", e)
        try:
            logout(page)
        except Exception as e:
            log_error("Rollback logout", e)
    for cand in candidates:
        try:
            if login(page, sb, cand):
                if cand == PASSWORD:
                    return True  # live password already the original
                change_password(page, cand, PASSWORD)
                return True
        except Exception as e:
            log_error("Rollback login attempt", e)
    return False


def record_result(row_status, error=None):
    """MERGE this stage's row into script.py's results file rather than
    overwriting it. Ordering matters: script.py writes the file, this stage
    runs next, then lark_bot.py (from run.sh's cleanup trap) reads it and
    DELETES it - so a plain dump here would wipe every other row's real
    result. Absent file (script.py died before its finally block, or a
    standalone run) is fine: sheet_updater fills unlisted rows from the
    overall status."""
    try:
        run_data = {}
        if os.path.exists(RESULTS_FILE):
            with open(RESULTS_FILE, "r") as f:
                run_data = json.load(f)

        results_map = run_data.get("results_map", {})
        results_map[str(RESULT_ROW)] = row_status
        run_data["results_map"] = results_map

        if error:
            details = run_data.get("error_details", [])
            details.append(f"Change Password: {error}")
            run_data["error_details"] = details

        # Recompute rather than trusting the stored value - lark_bot only ever
        # escalates to FAIL, so this must not silently downgrade script.py's.
        if "FAIL" in results_map.values() or run_data.get("status") == "FAIL":
            run_data["status"] = "FAIL"
        else:
            run_data.setdefault("status", "SUCCESS")

        parent = os.path.dirname(RESULTS_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(RESULTS_FILE, "w") as f:
            json.dump(run_data, f, indent=2)
        print(f"[Results] Row {RESULT_ROW} = {row_status} (merged into {RESULTS_FILE})")
    except Exception as e:
        log_error("Merging Change Password result into the results file", e)


def write_password_marker(candidates, error=None, note=None):
    """Write-ahead marker for "this account's password may not be the .env one".

    Written BEFORE the password is touched and removed only once the original
    is restored AND verified, so it is set for the entire window in which the
    account could be on the temporary password - including if this process is
    hard-killed, which no amount of error handling would catch. run.sh's
    pre-flight triggers on this file's mere existence.

    This deliberately does NOT depend on the success/error detection in
    change_password(): that was observed reporting a change that had not
    happened AND a correct password as rejected, so anything gated on it is
    unreliable in both directions. Presence-of-marker is a fact; "the site
    said success" is an inference."""
    parent = os.path.dirname(STATE_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = {
        "account": USERNAME,
        "possible_live_passwords": candidates,
        "expected_in_env": PASSWORD,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": note
        or (
            "Set while the password is being changed; removed once the original is"
            " restored and verified. If this file exists, run"
            " `python3 change_password.py --ensure-only` (run.sh does this"
            " automatically on its next run)."
        ),
    }
    if error:
        payload["error"] = str(error)
    with open(STATE_FILE, "w") as f:
        json.dump(payload, f, indent=2)


def clear_password_marker():
    if os.path.exists(STATE_FILE):
        os.remove(STATE_FILE)


def set_candidates(new_candidates, note=None):
    """Update the candidate list and persist it in the same breath - the two
    must never drift apart, since the marker is what a later run recovers from."""
    write_password_marker(new_candidates, note=note)
    return new_candidates


def record_unknown_state(candidates, error):
    write_password_marker(candidates, error=error)


def ensure_only_flow(page, sb):
    """--ensure-only: no test, no password change beyond putting the account
    back on the .env password. Used by run.sh's pre-flight, which runs BEFORE
    script.py precisely because script.py logs in by password and would
    otherwise fail first, aborting the run before the recovery at the end of
    the pipeline could ever run."""
    print("[Ensure-only] Checking whether the account is on the .env password...")
    if login(page, sb, PASSWORD):
        print("[Ensure-only] Already on the .env password - nothing to repair.")
        try:
            logout(page)
        except Exception as e:
            log_error("Ensure-only logout (non-fatal)", e)
        clear_password_marker()
        return

    print("[Ensure-only] .env password rejected - trying the temporary password...")
    reset_to_login_page(page, sb)
    if not login(page, sb, TEMP_PASSWORD):
        raise RuntimeError(
            "Neither the .env password nor the temporary one works - this needs a manual"
            " fix; leaving the marker file in place."
        )

    print("[Ensure-only] Account was on the temporary password. Restoring...")
    change_password(page, TEMP_PASSWORD, PASSWORD)

    # Verify by actually logging in with it rather than trusting the success
    # toast - clearing the marker while still broken is the one outcome that
    # must not happen, since it would strand the account silently.
    logout(page)
    if not login(page, sb, PASSWORD):
        raise RuntimeError(
            "Restored the password but the .env value still will not log in - leaving the"
            " marker file in place for the next run."
        )
    print("[Ensure-only] Verified: the .env password works again.")
    try:
        logout(page)
    except Exception as e:
        log_error("Ensure-only final logout (non-fatal)", e)
    clear_password_marker()


sb = sb_cdp.Chrome()
arrange_recording_layout(sb)
sb.goto(LOGIN_URL)
time.sleep(2)
endpoint_url = sb.get_endpoint_url()

exit_code = 0
try:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(endpoint_url)
        page = browser.contexts[0].pages[0]

        # Ordered most-likely-live-first; every password mutation updates it
        # BEFORE the risky call so an exception mid-change still knows what
        # the live password might be.
        candidates = [PASSWORD]
        try:
            clear_accept_banner(page, wait_s=10)

            if ENSURE_ONLY:
                ensure_only_flow(page, sb)
                print("\n[SUCCESS] Account is on the original .env password.")
                raise SystemExit(0)

            print("1. Logging in with the current password...")
            if not login(page, sb, PASSWORD):
                # A previous run that died between "changed to temp" and
                # "restored" leaves the account on TEMP_PASSWORD - exactly
                # what password_state.json records. Without this recovery the
                # account is stranded: nothing else in the pipeline ever tries
                # the temp password, the abort below happens while
                # candidates == [PASSWORD] so no rollback is attempted either,
                # and every later run's login fails. Confirmed live once.
                print(
                    "   .env password rejected - trying the temporary password, in case a"
                    " previous run died mid-change..."
                )
                # Full reload before the retry. A rejected login leaves an
                # error modal stacked over the form whose backdrop intercepts
                # pointer events - confirmed live, it burned the retry's full
                # 30s click timeout. force=True on the clicks handles it too,
                # but a clean page is the reliable reset.
                reset_to_login_page(page, sb)
                if not login(page, sb, TEMP_PASSWORD):
                    raise RuntimeError(
                        "Initial login failed with BOTH the .env password and the temporary one"
                        " - aborting before touching the password."
                    )
                print("   Recovered: the account had been left on the temporary password.")
                candidates = set_candidates([TEMP_PASSWORD, PASSWORD])
                change_password(page, TEMP_PASSWORD, PASSWORD)
                candidates = set_candidates([PASSWORD])
                print("   Restored the original .env password; continuing with the test.")

            print("2. Changing password to the temporary one...")
            # Marker goes down BEFORE the change, not after: if this process
            # dies (or is killed) between here and the restore, the marker is
            # what tells the next run to repair the account.
            candidates = set_candidates([TEMP_PASSWORD, PASSWORD])
            change_password(page, PASSWORD, TEMP_PASSWORD)
            candidates = set_candidates([TEMP_PASSWORD])

            print("3. Logging out...")
            logout(page)

            print("4. Logging back in with the NEW password (the actual check)...")
            if not login(page, sb, TEMP_PASSWORD):
                raise RuntimeError(
                    "Login with the newly-changed password FAILED - Change Password function is broken."
                )
            print("   [VERIFIED] New password accepted - Change Password works.")

            print("5. Restoring the original password...")
            candidates = set_candidates([PASSWORD, TEMP_PASSWORD])
            change_password(page, TEMP_PASSWORD, PASSWORD)
            candidates = set_candidates([PASSWORD])

            print("6. Final logout...")
            try:
                logout(page)
            except Exception as e:
                log_error("Final logout (non-fatal)", e)

            clear_password_marker()
            record_result("PASS")
            print("\n[SUCCESS] Change Password flow verified and original password restored.")

        except Exception as e:
            exit_code = 1
            print(f"\n[FAILURE] Change password test failed: {e}")
            record_result("FAIL", error=str(e)[:200])
            try:
                page.screenshot(path="change_password_failure.png")
                print("Saved change_password_failure.png for debugging.")
            except Exception:
                pass

            if candidates != [PASSWORD]:
                print("Attempting rollback to the original password...")
                try:
                    if ensure_original_password(page, sb, candidates):
                        print("[ROLLBACK OK] Account restored to the original .env password.")
                        clear_password_marker()
                    else:
                        raise RuntimeError("every rollback candidate failed")
                except Exception as rb_err:
                    record_unknown_state(candidates, rb_err)
                    print("=" * 60)
                    print("[CRITICAL] Could NOT restore the original password!")
                    print(f"  The live password is one of: {candidates}")
                    print(f"  Details written to {STATE_FILE}.")
                    print("  Fix the account password manually (or update .env) before")
                    print("  the next run, or every following login will fail.")
                    print("=" * 60)

        browser.close()
finally:
    try:
        sb.quit()
    except Exception as e:
        log_error("Browser cleanup (sb.quit) failed", e)
    print("Browser closed successfully!")

sys.exit(exit_code)
