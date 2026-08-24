import os
import re
import subprocess
import time
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright
from seleniumbase import sb_cdp

load_dotenv()

USERNAME = os.getenv("USERNAME")
PASSWORD = os.getenv("PASSWORD")
GCASH_MPIN = os.getenv("GCASH_MPIN")

if not USERNAME or not PASSWORD:
    raise ValueError("Error: USERNAME or PASSWORD missing from .env file!")

# ==========================================
# ADB HELPERS
# ==========================================

def get_gcash_xml():
    subprocess.run(["adb", "shell", "uiautomator", "dump", "/storage/emulated/0/window_dump.xml"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    out = subprocess.run(["adb", "shell", "cat", "/storage/emulated/0/window_dump.xml"], capture_output=True, text=True)
    return out.stdout.lower()

def adb_click_text(target_text, exact=False, bottom_only=False):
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
                print(f"  [ADB] Tapping '{text_found}' at ({x}, {y})")
                subprocess.run(["adb", "shell", "input", "tap", str(x), str(y)])
                return True
        return False
    except Exception as e:
        print(f"  [ADB] Text click error: {e}")
        return False

def adb_click_pin_digit(digit):
    try:
        subprocess.run(["adb", "shell", "uiautomator", "dump", "/storage/emulated/0/window_dump.xml"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        out = subprocess.run(["adb", "shell", "cat", "/storage/emulated/0/window_dump.xml"], capture_output=True, text=True)
        matches = re.finditer(r'(?:text|content-desc)="([^"]*?)".*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', out.stdout)
        best_y, best_x = -1, -1
        for match in matches:
            if match.group(1).strip() == str(digit):
                y_center = (int(match.group(3)) + int(match.group(5))) // 2
                x_center = (int(match.group(2)) + int(match.group(4))) // 2
                if y_center > best_y:
                    best_y, best_x = y_center, x_center
        if best_x != -1 and best_y != -1:
            subprocess.run(["adb", "shell", "input", "tap", str(best_x), str(best_y)])
            return True
        return False
    except Exception:
        return False

def adb_dismiss_advisories():
    for target in ["Close", "Got it", "Dismiss", "OK", "Later", "X"]:
        if adb_click_text(target, exact=True) or adb_click_text(target, exact=False):
            time.sleep(2)
            return True
    return False

# ==========================================
# AUTOMATION EXECUTION
# ==========================================

sb = sb_cdp.Chrome()
sb.goto("https://www.casinoplus.com/home/?popup=login")
time.sleep(2)
endpoint_url = sb.get_endpoint_url()

try:
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(endpoint_url)
        page = browser.contexts[0].pages[0]

        try:
            page.locator("button:has-text('Accept')").click(force=True, timeout=1500)
        except Exception:
            pass

    print("Solving initial Cloudflare Captcha...")
    try:
        sb.solve_captcha()
    except Exception:
        sb.uc_gui_click_captcha()

    time.sleep(1)

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(endpoint_url)
        page = browser.contexts[0].pages[0]

        # Login
        page.wait_for_timeout(1000)
        try:
            page.locator("text=Password Login").first.click(force=True)
        except Exception:
            pass

        user_input = page.locator("input[placeholder*='Email'], input[placeholder*='09XX']").first
        user_input.click()
        user_input.press_sequentially(str(USERNAME), delay=40)

        pass_input = page.locator("input[type='password'], input[placeholder*='Password']").first
        pass_input.click()
        pass_input.press_sequentially(str(PASSWORD), delay=40)

        modal_submit_btn = page.locator("div[role='dialog'] button, form button").filter(has_text=r"/Login|Login\/Register/i").first
        if modal_submit_btn.count() == 0:
            modal_submit_btn = page.locator("button").filter(has_text="Login").last
        modal_submit_btn.click()
        print("Login submitted.")

        try:
            page.locator("button:has-text('Agree')").first.click(force=True, timeout=3000)
        except Exception:
            pass

        try:
            page.locator("img.ccms-popup-modal_ccms-popup__close-btn__Qdsg6").first.click(force=True, timeout=3000)
        except Exception:
            pass

        page.wait_for_timeout(2000)

        # Open Top Up Modal
        print("Opening Top Up modal...")
        top_up_btn = page.get_by_role("button", name="Top Up", exact=True).first
        top_up_btn.click(force=True)

        topup_modal = page.locator("div[role='dialog']").first
        topup_modal.wait_for(state="visible", timeout=10000)

        # Select 50 Amount
        amount_50_btn = topup_modal.locator("button:has-text('50'), button:has(p:text-is('50'))").first
        amount_50_btn.wait_for(state="visible", timeout=8000)
        amount_50_btn.click(force=True)
        print("Amount 50 selected.")

        # Select GCash
        gcash_option = topup_modal.locator("img[alt='GCash']").first
        gcash_option.wait_for(state="visible", timeout=8000)
        gcash_option.click(force=True)
        print("GCash payment option selected.")

        # Confirm Top Up
        confirm_btn = topup_modal.locator("button:has-text('Confirm')").last
        confirm_btn.click(force=True)

        # Capture In-Page Modal QR Code directly
        print("Waiting for QR Modal overlay...")
        qr_dialog = page.locator("div[role='dialog']:has-text('QRPH'), div[role='dialog']:has-text('Scan / Pay')").first
        qr_dialog.wait_for(state="visible", timeout=15000)

        # Screenshot the inner modal container
        qr_dialog.screenshot(path="top_up_qr.png")
        print("QR Code screenshot captured from modal and saved as 'top_up_qr.png'!")

        # Push Image to Phone Storage
        internal_camera = "/storage/emulated/0/DCIM/Camera/top_up_qr.png"
        subprocess.run(["adb", "shell", "mkdir", "-p", "/storage/emulated/0/DCIM/Camera"])
        subprocess.run(["adb", "push", "top_up_qr.png", internal_camera])
        subprocess.run(["adb", "shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", f"file://{internal_camera}"])
        time.sleep(2)

        # Mobile GCash Flow
        print("Launching GCash...")
        subprocess.run(["adb", "shell", "monkey", "-p", "com.globe.gcash.android", "-c", "android.intent.category.LAUNCHER", "1"])
        time.sleep(5)

        xml_data = get_gcash_xml()
        if "available balance" not in xml_data and "wallet" not in xml_data:
            if GCASH_MPIN:
                for digit in str(GCASH_MPIN):
                    if not adb_click_pin_digit(digit):
                        subprocess.run(["adb", "shell", "input", "keyevent", str(int(digit) + 7)])
                    time.sleep(0.4)
                time.sleep(6)

        adb_dismiss_advisories()

        # Trigger QR Scanner in GCash
        if not adb_click_text("QR", exact=True, bottom_only=True):
            subprocess.run(["adb", "shell", "input", "tap", "540", "2150"])
        time.sleep(3)

        if adb_click_text("Agree", exact=True):
            time.sleep(2)

        if adb_click_text("Upload"):
            time.sleep(3)
            if not adb_click_text("top_up_qr"):
                subprocess.run(["adb", "shell", "input", "tap", "350", "950"])
            
            time.sleep(4)
            if adb_click_text("Agree", exact=True):
                time.sleep(2)

            time.sleep(3)
            if adb_click_text("Verify you are human"):
                time.sleep(2)

            print("Confirming payment...")
            if not adb_click_text("PAY", exact=False):
                subprocess.run(["adb", "shell", "input", "tap", "540", "1850"])
            time.sleep(5)

        subprocess.run(["adb", "shell", "am", "force-stop", "com.globe.gcash.android"])

        # Click Done Top Up in Modal
        done_btn = qr_dialog.locator("button:has-text('Done Top Up')").first
        done_btn.click(force=True)
        print("Clicked 'Done Top Up'.")
        page.wait_for_timeout(2000)

        # Verification in Account History
        print("Verifying in Account History...")
        avatar = page.locator("header p:has-text('RENZEL'), header .MuiAvatar-root").first
        avatar.click(force=True)
        page.wait_for_timeout(1500)

        history_btn = page.locator("div[role='dialog'] button:has-text('Account History')").first
        history_btn.click(force=True)
        page.wait_for_timeout(2000)

        type_dropdown = page.locator("div[role='dialog']:visible div[role='combobox']:visible").first
        type_dropdown.click(force=True)
        page.wait_for_timeout(1000)

        page.locator("li[role='option']:has-text('Top Up')").first.click(force=True)
        page.wait_for_timeout(2000)

        page.screenshot(path="top_up_transaction_history.png")
        print("Verification complete. Screenshot saved!")

        browser.close()

finally:
    try:
        sb.quit()
    except Exception:
        pass