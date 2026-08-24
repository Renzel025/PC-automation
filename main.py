import os
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright
from seleniumbase import sb_cdp
import time

# Load environment variables from .env file
load_dotenv()

# Credentials retrieved from environment variables
PHONE_NUMBER = os.getenv("USERNAME")

# Safety check to ensure phone number loaded correctly
if not PHONE_NUMBER:
    raise ValueError("Error: USERNAME (phone number) missing from environment variables or .env file!")

# Import our wireless/USB ADB helper
from otp_helper import fetch_otp
from window_utils import arrange_recording_layout

# Launch browser using SeleniumBase CDP (for Cloudflare handling)
sb = sb_cdp.Chrome()
arrange_recording_layout(sb)
sb.goto("https://www.casinoplus.com/home/?popup=login")
time.sleep(2)

endpoint_url = sb.get_endpoint_url()

try:
    # STEP A: Clear initial cookie / accept overlays using Playwright FIRST
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(endpoint_url)
        page = browser.contexts[0].pages[0]

        try:
            page.locator("button:has-text('Accept')").click(force=True, timeout=1500)
            print("1. Initial Accept banner cleared.")
        except Exception:
            print("1. No initial Accept banner found, skipping.")

    # STEP B: Solve Initial Cloudflare Captcha
    print("2. Solving initial Cloudflare Captcha...")
    try:
        sb.solve_captcha()
    except Exception:
        sb.uc_gui_click_captcha()

    print("Cloudflare Captcha passed!")
    time.sleep(1)

    # CONTINUOUS PLAYWRIGHT SESSION FOR ENTIRE AUTOMATION
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(endpoint_url)
        page = browser.contexts[0].pages[0]

        page.wait_for_timeout(1500)

        # STEP C: Fill Phone Number
        phone_input = page.locator("input[placeholder*='09XX']").first
        phone_input.wait_for(state="visible", timeout=8000)
        phone_input.click()
        phone_input.press_sequentially(str(PHONE_NUMBER), delay=40)
        print(f"3. Entered phone number: {PHONE_NUMBER}")

        # STEP D: Click "Get Code" Button
        get_code_btn = page.locator("button:has-text('Get Code')").first
        get_code_btn.wait_for(state="visible", timeout=5000)
        get_code_btn.click(force=True)
        print("4. Clicked 'Get Code' button. OTP requested!")

        # STEP E: Fetch OTP directly from your wireless Huawei phone via ADB
        print("5. Listening for incoming OTP via wireless ADB...")
        received_otp = fetch_otp(timeout=40)

        if received_otp:
            print(f"[SUCCESS] OTP Received: {received_otp}")

            # Inject OTP code into verification field
            otp_field = page.locator("input[placeholder*='Verify Code']").first
            otp_field.wait_for(state="visible", timeout=5000)
            otp_field.click()
            otp_field.press_sequentially(str(received_otp), delay=50)
            print("6. Injected OTP code into verification field.")

            # STEP F: Check the Terms & Conditions Checkbox
            try:
                checkbox = page.locator("input[type='checkbox']").first
                if not checkbox.is_checked():
                    checkbox.click(force=True)
                    print("7. Checked Terms and Conditions box.")
            except Exception:
                page.locator("text=I confirm that I am 21 years old").click(force=True)
                print("7. Checked T&C via text label.")

            # STEP G: Instantly click Login/Register the exact second OTP is typed
            modal_submit_btn = page.locator("div[role='dialog'] button, .el-dialog button, form button").filter(has_text=r"/Login|Login\/Register/i").first
            if modal_submit_btn.count() == 0:
                modal_submit_btn = page.locator("button").filter(has_text="Login").last

            modal_submit_btn.evaluate("node => node.click()")

            # STEP H: Lightning-fast terms acceptance
            try:
                page.locator("button:has-text('Agree'), [role='button']:has-text('Agree')").first.evaluate("node => node.click()", timeout=1000)
            except Exception:
                pass
                
        else:
            print("[ERROR] Failed to receive OTP within timeout period.")

        page.wait_for_timeout(1000)
        browser.close()

finally:
    try:
        sb.quit()
    except Exception:
        pass
    print("Browser execution finished.")