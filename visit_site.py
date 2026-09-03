from playwright.sync_api import sync_playwright
from window_utils import get_display_bounds, position_scrcpy_window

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

        # Quick final pause before closing
        page.wait_for_timeout(1500)
        browser.close()

if __name__ == "__main__":
    type_url_with_suggestions()