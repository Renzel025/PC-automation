import os
import time
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright
from seleniumbase import sb_cdp

# Load environment variables
load_dotenv()

USERNAME = os.getenv("USERNAME")
PASSWORD = os.getenv("PASSWORD")
IMAGE_PATH = os.getenv("IMAGE_PATH")
CALLBACK_PHONE = USERNAME.lstrip("0") if USERNAME else ""

if not USERNAME or not PASSWORD or not IMAGE_PATH:
    raise ValueError("Error: Missing USERNAME, PASSWORD, or IMAGE_PATH in environment variables!")

# Initialize Browser Session
sb = sb_cdp.Chrome()
sb.goto("https://www.casinoplus.com/home/?popup=login")
time.sleep(2)

endpoint_url = sb.get_endpoint_url()

try:
    # STEP 1: Clear Banners & Captcha
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(endpoint_url)
        page = browser.contexts[0].pages[0]

        try:
            page.locator("button:has-text('Accept')").click(force=True, timeout=1500)
            print("1. Initial Accept banner cleared.")
        except Exception:
            pass

    print("2. Solving Cloudflare Captcha...")
    try:
        sb.solve_captcha()
    except Exception:
        sb.uc_gui_click_captcha()

    time.sleep(1)

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(endpoint_url)
        page = browser.contexts[0].pages[0]

        # STEP 2: Login Flow
        page.wait_for_timeout(1500)
        try:
            pass_tab = page.locator("text=Password Login").first
            pass_tab.wait_for(state="visible", timeout=5000)
            pass_tab.click(force=True)
            print("3. Switched to Password Login tab.")
        except Exception as e:
            print(f"Tab switch notice: {e}")

        user_input = page.locator("input[placeholder*='Email'], input[placeholder*='09XX']").first
        user_input.click()
        user_input.press_sequentially(str(USERNAME), delay=40)

        pass_input = page.locator("input[type='password'], input[placeholder*='Password']").first
        pass_input.click()
        pass_input.press_sequentially(str(PASSWORD), delay=40)

        modal_submit_btn = page.locator("div[role='dialog'] button, .el-dialog button, form button").filter(has_text=r"/Login|Login\/Register/i").first
        if modal_submit_btn.count() == 0:
            modal_submit_btn = page.locator("button").filter(has_text="Login").last

        modal_submit_btn.click()
        print("4. Login button submitted!")

        def dismiss_all_popups(page_obj, max_attempts=5):
            for i in range(max_attempts):
                closed = False
                try:
                    got_it = page_obj.locator("button:has-text('Got It'), [role='button']:has-text('Got It'), div:has-text('Got It')").last
                    if got_it.is_visible(timeout=1000):
                        got_it.click(force=True)
                        closed = True
                        page_obj.wait_for_timeout(1000)
                except Exception:
                    pass
                try:
                    agree = page_obj.locator("button:has-text('Agree'), [role='button']:has-text('Agree')").first
                    if agree.is_visible(timeout=1000):
                        agree.click(force=True)
                        closed = True
                        page_obj.wait_for_timeout(1000)
                except Exception:
                    pass
                for sel in ["img.ccms-popup-modal_ccms-popup__close-btn__Qdsg6", "img[class*='close-btn']", "button[class*='close']", "svg[data-testid*='Close']", ".close-btn", "img[alt*='Close']", "img[alt*='close']"]:
                    try:
                        btn = page_obj.locator(sel).first
                        if btn.is_visible(timeout=500):
                            btn.click(force=True)
                            closed = True
                            page_obj.wait_for_timeout(1000)
                            break
                    except Exception:
                        pass
                if not closed:
                    break

        page.wait_for_timeout(2000)
        dismiss_all_popups(page)

        # STEP 3: Call Back Request
        print("5. Starting Call Back Sequence...")
        try:
            support_icon = page.locator("div[class*='support'], img[src*='support'], .support-icon, [aria-label*='Support']").first
            support_icon.wait_for(state="visible", timeout=5000)
            support_icon.click(force=True)
            print("Support icon clicked.")
        except Exception as e:
            print(f"Error clicking support icon: {e}")

        page.wait_for_timeout(2500)

        callback_btn = page.get_by_role("button", name="Call Back", exact=False).first
        try:
            callback_btn.wait_for(state="visible", timeout=12000)
            callback_btn.click(force=True)
            print("Call Back button clicked!")
        except Exception as e:
            page.get_by_text("Call Back", exact=False).first.click(force=True)

        page.wait_for_timeout(1500)

        phone_input = page.locator("input[placeholder*='Phone number']").first
        phone_input.wait_for(state="visible", timeout=8000)
        phone_input.click()
        phone_input.press_sequentially(str(CALLBACK_PHONE), delay=40)
        print("Phone number entered.")

        page.wait_for_timeout(1000)

        print("Solving Call Back Captcha...")
        try:
            sb.solve_captcha()
        except Exception:
            try:
                sb.uc_gui_click_captcha()
            except Exception:
                pass

        page.wait_for_timeout(2000)

        confirm_btn = page.locator("button:has-text('CONFIRM')").first
        confirm_btn.wait_for(state="visible", timeout=8000)
        confirm_btn.click(force=True)
        print("Call Back request confirmed!")

        page.wait_for_timeout(3000)

        # STEP 4: Live Agent Chat Sequence
        print("6. Starting Live Agent Chat Sequence...")
        try:
            # Robust Live Agent tab detection (2nd tab in Support-7x24 dialog)
            live_agent_tab = None
            for selector in [
                "button[role='tab'][aria-selected='false']:nth-of-type(2)",
                "button.MuiTab-root:has-text('Live Agent')",
                "button[role='tab']:has-text('Live Agent')",
                "button:has-text('Live Agent')",
            ]:
                try:
                    el = page.locator(selector).first
                    if el.is_visible(timeout=2000):
                        live_agent_tab = el
                        print(f"Found Live Agent tab with selector: {selector}")
                        break
                except Exception:
                    continue

            if not live_agent_tab:
                live_agent_tab = page.get_by_role("tab", name="Live Agent").first

            live_agent_tab.wait_for(state="visible", timeout=8000)
            live_agent_tab.click(force=True)
            print("Live Agent tab clicked.")
            page.wait_for_timeout(4000)

            # Frame Detection Logic
            chat_frame = None
            for frame in page.frames:
                try:
                    if frame.locator("#chat-input, textarea, input[placeholder*='message'], div[contenteditable='true']").first.is_visible(timeout=1000):
                        chat_frame = frame
                        print("Found active live chat frame!")
                        break
                except Exception:
                    continue

            if not chat_frame:
                print("Falling back to default generic iframe locator...")
                chat_frame = page.frame_locator("iframe").first

            chat_input = chat_frame.locator("#chat-input, textarea, input[placeholder*='message'], div[contenteditable='true']").first
            chat_input.wait_for(state="visible", timeout=15000)
            chat_input.click()
            chat_input.press_sequentially("this is test automation", delay=50)
            page.wait_for_timeout(1000)

            send_btn = chat_frame.locator("img[alt='Send'], button:has-text('Send'), .send-btn").first
            send_btn.click(force=True)
            print("Text message sent successfully!")

            page.wait_for_timeout(2000)

            tool_btn = chat_frame.locator("button[class*='tool-btn'], .upload-icon, img[alt*='upload']").first
            if tool_btn.is_visible(timeout=3000):
                tool_btn.click(force=True)
                page.wait_for_timeout(1000)

            file_input = chat_frame.locator("input[type='file']").first
            file_input.set_input_files(IMAGE_PATH)
            print("Image attached successfully!")

            page.wait_for_timeout(2000)

            try:
                attach_send_btn = chat_frame.locator("img[alt='Send']").first
                if attach_send_btn.is_visible():
                    attach_send_btn.click(force=True)
            except Exception:
                pass

        except Exception as e:
            print(f"Error in chat sequence: {e}")

        page.wait_for_timeout(1500)

        # STEP 5: Exit Live Agent
        print("7. Exiting Live Agent Chat Box...")
        try:
            close_chat_btn = page.locator("div[role='dialog']:visible button:has(svg[data-testid='CloseIcon'])").first
            close_chat_btn.wait_for(state="visible", timeout=5000)
            close_chat_btn.click()
            print("Live Agent closed successfully via 'X' button!")
        except Exception:
            page.keyboard.press("Escape")

        page.wait_for_timeout(3000)
        browser.close()

    print("\n[SUCCESS] Call back and Live chat test completed!")

finally:
    try:
        sb.quit()
    except Exception:
        pass