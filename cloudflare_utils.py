import re
import time


def _cloudflare_cleared(sb):
    """
    Returns True once CasinoPlus's Cloudflare Turnstile widget is actually
    solved. The widget's own markup (`cf-turnstile-`, `challenges.cloudflare.com`)
    stays embedded in the page permanently - solved or not - since it's a widget
    on the login page itself, not a full-page "Just a moment..." interstitial.
    So SeleniumBase's own presence-check (_on_a_cf_turnstile_page) can never
    distinguish solved from unsolved here and reports "still blocked" forever.
    The real signal is the widget's hidden `cf-turnstile-response` input: no
    `value` attribute at all before solving, a long token once Cloudflare
    accepts the click (confirmed by inspecting the live page source directly).
    """
    src = sb.get_page_source()
    match = re.search(r'name="cf-turnstile-response"[^>]*value="([^"]*)"', src)
    if match and match.group(1):
        return True
    # No widget on the page at all - nothing to solve, so nothing is blocking.
    if not sb._on_a_cf_turnstile_page(source=src):
        return True
    return False


def solve_cloudflare(sb, max_retries=3, retry_wait=3, before_retry=None):
    """
    Solves a Cloudflare Turnstile challenge and verifies it actually cleared.
    sb.solve_captcha() always returns None, even when it silently misses the
    widget (a bad click coordinate never raises) - so the caller can't tell a
    real pass from a silent miss without checking the page itself.

    before_retry(sb), if given, runs once after each reload and before the next
    solve attempt - used to redo page state (re-opening a modal, re-entering a
    form field) that the reload wiped out. Must be safe to call once per retry.

    Raises TimeoutError if the challenge is still present after max_retries
    attempts, so callers can treat that the same as any other hard failure.
    """
    for attempt in range(1, max_retries + 1):
        try:
            sb.solve_captcha()
        except Exception:
            try:
                sb.uc_gui_click_captcha()
            except Exception:
                pass

        time.sleep(1)
        if _cloudflare_cleared(sb):
            return

        print(f"  [Cloudflare] Still blocked after attempt {attempt}/{max_retries}.")
        if attempt < max_retries:
            print("  [Cloudflare] Reloading and retrying...")
            sb.reload()
            time.sleep(retry_wait)
            if before_retry:
                before_retry(sb)

    raise TimeoutError(f"Cloudflare challenge still present after {max_retries} attempts.")
