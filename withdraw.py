import os
import time
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright
from seleniumbase import sb_cdp

# Load environment variables
load_dotenv()

USERNAME = os.getenv("USERNAME")
PASSWORD = os.getenv("PASSWORD")

if not USERNAME or not PASSWORD:
    raise ValueError("Error: USERNAME or PASSWORD missing from environment variables or .env file!")

# Initialize Browser Session
sb = sb_cdp.Chrome()
sb.goto("https://www.casinoplus.com/home/?popup=login")
time.sleep(2)

endpoint_url = sb.get_endpoint_url()

try:
    # STEP 1: Clear initial banners & solve initial Captcha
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

        # STEP 2: Password Login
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

        # Dismiss post-login prompts
        try:
            agree_btn = page.locator("button:has-text('Agree'), [role='button']:has-text('Agree')")
            agree_btn.wait_for(state="attached", timeout=4000)
            agree_btn.first.click(force=True)
        except Exception:
            pass

        try:
            close_popup_btn = page.locator("img.ccms-popup-modal_ccms-popup__close-btn__Qdsg6").first
            if close_popup_btn.is_visible(timeout=3000):
                close_popup_btn.click(force=True)
        except Exception:
            pass

        page.wait_for_timeout(2000)

        # STEP 3: Close Transaction History Modal if already open
        print("5. Checking for open Transaction History modal...")
        try:
            history_close_btn = page.locator("div[role='dialog'] button:has(svg[data-testid='CloseIcon']), button.MuiIconButton-root:has(svg[data-testid='CloseIcon'])").first
            if history_close_btn.is_visible(timeout=2000):
                history_close_btn.click(force=True)
                print("Transaction History modal closed successfully.")
                page.wait_for_timeout(1000)
        except Exception:
            print("No open Transaction History modal detected.")

        # STEP 4: Click Header Withdraw Button
        print("6. Clicking header Withdraw button...")
        header_withdraw_btn = page.locator("#StyledBalanceBox button:has-text('Withdraw'), header button:has-text('Withdraw')").first
        header_withdraw_btn.wait_for(state="visible", timeout=8000)
        
        try:
            header_withdraw_btn.click(timeout=3000)
        except Exception:
            header_withdraw_btn.evaluate("el => el.click()")

        withdraw_modal = page.locator("div[role='dialog']:has-text('Withdraw')").first
        withdraw_modal.wait_for(state="visible", timeout=10000)
        print("Withdraw modal opened successfully!")

        page.wait_for_timeout(1000)

        # STEP 5: Click Max Button
        print("7. Selecting maximum available withdrawal amount...")
        max_btn = withdraw_modal.locator("button:has-text('Max')").first
        max_btn.wait_for(state="visible", timeout=8000)
        
        try:
            max_btn.click(timeout=3000)
        except Exception:
            max_btn.evaluate("el => el.click()")
            
        print("Max amount button clicked!")

        page.wait_for_timeout(1000)

        # STEP 6: Click Initial Confirm Button on amount modal
        print("8. Submitting initial withdrawal confirmation...")
        confirm_btn = withdraw_modal.locator("button:has-text('Confirm')").first
        confirm_btn.wait_for(state="visible", timeout=8000)
        
        try:
            confirm_btn.click(timeout=3000)
        except Exception:
            confirm_btn.evaluate("el => el.click()")
            
        print("Initial withdrawal request submitted!")

        # STEP 6.5: Click Second Confirm Button on "Payment in progress" modal
        print("8b. Waiting for 'Payment in progress' modal...")
        progress_modal = page.locator("div[role='dialog']:has-text('Total withdrawal amount')").first
        progress_modal.wait_for(state="visible", timeout=10000)

        progress_confirm_btn = progress_modal.locator("button:has-text('Confirm')").first
        progress_confirm_btn.wait_for(state="visible", timeout=8000)

        try:
            progress_confirm_btn.click(timeout=3000)
        except Exception:
            progress_confirm_btn.evaluate("el => el.click()")

        print("Second modal Confirm button clicked!")

        # STEP 7: Poll and refresh until status bar shows "Success"
        print("9. Polling for green 'Success' status (refreshing page periodically)...")
        success_found = False
        max_attempts = 25  # 25 attempts * 8 sec = ~3.3 minutes total

        for attempt in range(1, max_attempts + 1):
            success_label = page.locator("span[class*='withdrawal-status-header_successLabel'], span:has-text('Success')").first
            
            if success_label.is_visible():
                print(f"Status changed to SUCCESS on attempt {attempt}!")
                success_found = True
                break
            
            print(f"Attempt {attempt}/{max_attempts}: Status still processing. Refreshing page...")
            page.wait_for_timeout(8000)
            page.reload(wait_until="domcontentloaded")
            page.wait_for_timeout(2000)
            
            # Close popups if they re-appear after refresh
            try:
                close_popup_btn = page.locator("img.ccms-popup-modal_ccms-popup__close-btn__Qdsg6").first
                if close_popup_btn.is_visible(timeout=1500):
                    close_popup_btn.click(force=True)
            except Exception:
                pass

        if not success_found:
            raise TimeoutError("Timed out waiting for GCash status to reach Success.")

        # STEP 8: Click exact Success pill element
        print("10. Clicking Success pill to open Transaction details...")
        success_pill = page.locator("div[class*='withdrawal-status-header_pill'][data-state='active'], span[class*='withdrawal-status-header_successLabel']").first
        try:
            success_pill.click(timeout=3000)
        except Exception:
            success_pill.evaluate("el => el.click()")

        # STEP 9: Verify Transaction History modal opens
        print("11. Verifying Transaction History modal...")
        transaction_modal = page.locator("div[role='dialog']:has-text('Transaction')").first
        transaction_modal.wait_for(state="visible", timeout=10000)
        print("Transaction History modal displayed successfully!")

        page.wait_for_timeout(2000)
        page.screenshot(path="withdrawal_final_success.png")
        print("Final screenshot saved as 'withdrawal_final_success.png'.")

        browser.close()

    print("\n[SUCCESS] Withdrawal automation sequence complete!")

finally:
    try:
        sb.quit()
    except Exception:
        pass
    print("Execution finished!")