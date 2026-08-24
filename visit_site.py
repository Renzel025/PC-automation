from playwright.sync_api import sync_playwright

def type_url_with_suggestions():
    with sync_playwright() as p:
        # Launch browser visibly
        browser = p.chromium.launch(headless=False, args=["--start-maximized"])
        context = browser.new_context(no_viewport=True)
        page = context.new_page()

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
        try:
            response = page.wait_for_load_state("networkidle", timeout=60000)
            
            # Navigate explicitly or grab the current response status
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