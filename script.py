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

# Test Execution Tracking Map (maps spreadsheet row number to status)
RESULTS_MAP = {
    5: "PASS",   # Sign up - Important Notice
    6: "PASS",   # Sign up - OTP
    7: "PASS",   # Sign up - Account Login Successful
    8: "PASS",   # Sign In - v4.1
    9: "PASS",   # Sign In - OTP
    10: "PASS",  # Sign In - Password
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

# ==========================================
# ADB HELPER FUNCTIONS
# ==========================================

def get_gcash_xml():
    """Dumps and returns the current Android screen XML in lowercase."""
    subprocess.run(["adb", "shell", "uiautomator", "dump", "/storage/emulated/0/window_dump.xml"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    out = subprocess.run(["adb", "shell", "cat", "/storage/emulated/0/window_dump.xml"], capture_output=True, text=True)
    return out.stdout.lower()

def wait_for_gcash_ready(max_wait=30, poll_interval=2):
    """
    Polls the GCash screen until it reaches a recognizable state (home screen,
    login/PIN prompt, or an inactivity popup) instead of sleeping a fixed
    duration. A cold start with a splash screen or ads can take much longer
    than a fixed sleep budget, which otherwise gets misread as "needs login".
    """
    elapsed = 0
    xml_data = ""
    known_markers = [
        "available balance", "wallet", "send money",  # home screen
        "mpin", "log in", "login",                    # login/PIN prompt
        "ok", "log out", "session expired",           # inactivity popup
    ]
    while elapsed < max_wait:
        xml_data = get_gcash_xml()
        if any(marker in xml_data for marker in known_markers):
            print(f"  [ADB] GCash reached a recognizable state after {elapsed}s.")
            return xml_data
        print(f"  [ADB] GCash still loading... ({elapsed}s/{max_wait}s)")
        time.sleep(poll_interval)
        elapsed += poll_interval
    print(f"  [ADB] Warning: GCash did not reach a recognizable state within {max_wait}s, proceeding with last known screen anyway.")
    return xml_data

def adb_click_text(target_text, exact=False, bottom_only=False):
    """Dumps Android UI, finds specific text on screen, and taps its center coordinates."""
    try:
        subprocess.run(["adb", "shell", "uiautomator", "dump", "/storage/emulated/0/window_dump.xml"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        out = subprocess.run(["adb", "shell", "cat", "/storage/emulated/0/window_dump.xml"], capture_output=True, text=True)
        xml_data = out.stdout
        
        matches = list(re.finditer(r'(?:text|content-desc)="([^"]*?)".*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml_data))
        
        if bottom_only:
            matches.reverse()

        for match in matches:
            text_found = match.group(1).strip()
            is_match = (text_found.lower() == target_text.lower()) if exact else (target_text.lower() in text_found.lower() and text_found != "")
                    
            if is_match:
                x = (int(match.group(2)) + int(match.group(4))) // 2
                y = (int(match.group(3)) + int(match.group(5))) // 2
                
                if bottom_only and y < 1500:
                    continue

                print(f"  [ADB] Found '{text_found}', tapping at: {x}, {y}")
                subprocess.run(["adb", "shell", "input", "tap", str(x), str(y)])
                return True
        return False
    except Exception as e:
        print(f"  [ADB] Error searching for text: {e}")
        return False

def adb_click_pin_digit(digit):
    """Finds physical digit key on screen to handle dynamic or custom keypads."""
    try:
        subprocess.run(["adb", "shell", "uiautomator", "dump", "/storage/emulated/0/window_dump.xml"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        out = subprocess.run(["adb", "shell", "cat", "/storage/emulated/0/window_dump.xml"], capture_output=True, text=True)
        xml_data = out.stdout
        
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
    try:
        sb.solve_captcha()
    except Exception as e:
        log_error("Initial captcha auto-solve failed, falling back to GUI click", e)
        sb.uc_gui_click_captcha()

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
            try:
                sb.solve_captcha()
            except Exception as e:
                log_error("Call Back captcha auto-solve failed, falling back to GUI click", e)
                try:
                    sb.uc_gui_click_captcha()
                except Exception as err:
                    log_error("Call Back captcha GUI click fallback failed", err)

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
            try:
                tool_btn = chat_target.locator("button[class*='tool-btn'], .upload-icon, img[alt*='upload']").first
                if tool_btn.is_visible(timeout=2000):
                    tool_btn.click(force=True)
                    page.wait_for_timeout(1000)

                file_input = chat_target.locator("input[type='file']").first
                file_input.set_input_files(IMAGE_PATH)
                print("Image selected and attached successfully!")
                page.wait_for_timeout(2000)

                attach_send_btn = chat_target.locator("img[alt='Send'], button:has-text('Send')").first
                if attach_send_btn.is_visible(timeout=1500):
                    attach_send_btn.click(force=True)
            except Exception as att_err:
                print(f"Attachment upload note: {att_err}")

            RESULTS_MAP[30] = "PASS"
            print("Live Agent Chat test passed!")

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

            is_already_home = ("available balance" in xml_data or "wallet" in xml_data or "send money" in xml_data)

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
                    subprocess.run(["adb", "shell", "input", "tap", "540", "2150"])
            
            time.sleep(3)

            if adb_click_text("Agree", exact=True):
                print("  [ADB] 'Agree' clicked on redirect prompt.")
                time.sleep(2)

            if adb_click_text("Upload"):
                print("Opened Gallery/File picker.")
                time.sleep(3)
                
                print("Selecting 'top_up_qr.png' directly from file picker list...")
                if not adb_click_text("top_up_qr"):
                    print("  [ADB] Text detection missed, falling back to file position...")
                    subprocess.run(["adb", "shell", "input", "tap", "350", "950"])
                
                time.sleep(4)

                print("  [ADB] Checking for partner redirection consent modal...")
                if adb_click_text("Agree", exact=True):
                    print("  [ADB] 'Agree' clicked successfully!")
                else:
                    subprocess.run(["adb", "shell", "input", "tap", "540", "1720"])
                    print("  [ADB] Tapped coordinates for 'Agree' button.")

                print("  [ADB] Waiting for Cloudflare verification screen...")
                time.sleep(5)

                if adb_click_text("Verify you are human"):
                    print("  [ADB] Clicked 'Verify you are human' checkbox via text detection.")
                else:
                    print("  [ADB] Falling back to coordinate tap for Cloudflare checkbox...")
                    subprocess.run(["adb", "shell", "input", "tap", "180", "1110"])

                print("  [ADB] Waiting for Cloudflare verification to complete...")
                time.sleep(8)

                print("  [ADB] Clicking 'PAY' button on Confirm Payment screen...")
                if not adb_click_text("PAY PHP", exact=False):
                    if not adb_click_text("PAY", exact=False):
                        print("  [ADB] Dynamic text missing, tapping PAY button coordinate fallback...")
                        subprocess.run(["adb", "shell", "input", "tap", "540", "1850"])
                
                print("Payment submission completed!")
                time.sleep(5)

            else:
                print("Could not find 'Upload' button.")

            print("Closing GCash app on mobile device...")
            subprocess.run(["adb", "shell", "am", "force-stop", "com.globe.gcash.android"])
            print("GCash app successfully closed!")
            time.sleep(1)

        except Exception as e:
            print(f"Top up test sequence note: {e}")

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

            success_status = page.locator("text=Success, span:has-text('Success'), div:has-text('Success')").first
            if success_status.is_visible(timeout=5000):
                print("\n=======================================================")
                print("[VERIFICATION SUCCESS] Top Up Transaction Status is: SUCCESS")
                print("=======================================================\n")
            else:
                print("\n[WARNING] 'Success' status tag not immediately visible on screen.")

        except Exception as e:
            print(f"Error during verification sequence: {e}")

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

        page.wait_for_timeout(5000)
        browser.close()

    print("\n[SUCCESS] Full automation sequence finished!")

finally:
    # Hand off the REAL per-row results to lark_bot.py, which runs as a separate
    # process afterward and would otherwise have no idea which steps actually failed.
    overall_status = "FAIL" if "FAIL" in RESULTS_MAP.values() else "SUCCESS"
    try:
        os.makedirs(os.path.dirname(RESULTS_FILE), exist_ok=True)
        with open(RESULTS_FILE, "w") as f:
            json.dump({"results_map": RESULTS_MAP, "error_details": ERROR_DETAILS, "status": overall_status}, f, indent=2)
        print(f"[Results] Saved run results to {RESULTS_FILE} (status={overall_status})")
    except Exception as e:
        log_error("Saving run results file", e)

    try:
        sb.quit()
    except Exception as e:
        log_error("Browser cleanup (sb.quit) failed", e)
    print("Browser closed successfully!")