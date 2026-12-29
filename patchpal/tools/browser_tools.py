"""Browser automation tools using Playwright.

Provides interactive browser capabilities for tasks requiring JavaScript execution,
form interaction, or visual rendering that web_fetch cannot handle.

Optional dependency: Install with `pip install patchpal[browser]` and run
`python -m playwright install chromium` to use these tools.
"""

import os
import re
from pathlib import Path
from typing import Optional

from patchpal.config import config

try:
    from playwright.sync_api import Page, sync_playwright

    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False
    Page = None

from patchpal.tools.common import _get_permission_manager, _operation_limiter

# The OS part of Chrome's user agent. Chrome freezes it per platform (user-agent
# reduction), so these are what a real Chrome on each one sends, whatever the OS version
# or CPU.
_UA_PLATFORMS = {
    "linux": "X11; Linux x86_64",
    "darwin": "Macintosh; Intel Mac OS X 10_15_7",
    "win32": "Windows NT 10.0; Win64; x64",
}


def _chromium_major_version(executable: str) -> Optional[int]:
    """Major version of a Chromium executable (`chrome --version`), or None."""
    import subprocess

    try:
        out = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, timeout=15
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"\b(\d+)\.\d+\.\d+\.\d+\b", out)
    return int(match.group(1)) if match else None


def _windowed_user_agent(chromium) -> Optional[str]:
    """The user agent Playwright's Chromium sends when it has a window, for headless runs.

    Headless Chromium sends "HeadlessChrome/<full version>"; with a window it sends
    "Chrome/<major>.0.0.0" with this OS. None (keep Chromium's own) if the version or the
    platform isn't known."""
    import sys

    platform = next((v for k, v in _UA_PLATFORMS.items() if sys.platform.startswith(k)), None)
    try:
        version = _chromium_major_version(chromium.executable_path)
    except Exception:
        version = None
    if not platform or not version:
        return None
    return (
        f"Mozilla/5.0 ({platform}) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{version}.0.0.0 Safari/537.36"
    )


def _dismiss_modals(page: Page):
    """Automatically dismiss common modal overlays that block interaction.

    Many sites (Zillow, real estate sites, news sites) show modals for:
    - Login prompts
    - Newsletter signups
    - Cookie notices
    - App download prompts
    - Location permissions

    This attempts to close them using common close button selectors.

    Args:
        page: Playwright page object
    """
    # Common selectors for modal close buttons
    # Ordered by specificity (most specific first)
    close_selectors = [
        # ARIA labels (most semantic)
        'button[aria-label*="close" i]',
        'button[aria-label*="dismiss" i]',
        '[role="button"][aria-label*="close" i]',
        # Common class names
        ".modal-close",
        ".close-button",
        ".dismiss-button",
        ".popup-close",
        '[class*="close"][class*="button"]',
        '[class*="Close"][class*="Button"]',
        # SVG/icon close buttons
        'button svg[class*="close"]',
        'button [class*="close-icon"]',
        # X buttons
        'button:has-text("×")',
        'button:has-text("✕")',
        '[aria-label="Close"]',
        # Generic buttons in modals/dialogs
        '[role="dialog"] button[class*="close"]',
        '.modal button[class*="close"]',
        # Data attributes
        '[data-testid*="close"]',
        '[data-testid*="dismiss"]',
    ]

    try:
        for selector in close_selectors:
            try:
                # Check if element exists and is visible
                element = page.locator(selector).first
                if element.is_visible(timeout=100):  # Quick check
                    element.click(timeout=500)
                    # Wait briefly for modal to close
                    page.wait_for_timeout(300)
                    # Try to close more modals (some sites have multiple)
                    continue
            except Exception:
                # Element doesn't exist or not clickable, try next selector
                continue
    except Exception:
        # Silently fail if modal dismissal has issues
        pass


# nest_asyncio patches asyncio globally to allow nested event loops, which the
# synchronous Playwright API needs. We apply it LAZILY (only when a browser tool
# is actually used) instead of at import time, because patching asyncio globally
# at import can interfere with prompt_toolkit's event loop in the interactive
# CLI and surface as intermittent "Unhandled exception in event loop" errors.
_NEST_ASYNCIO_APPLIED = False


def _ensure_nest_asyncio():
    """Apply nest_asyncio once, on first browser use. Safe to call repeatedly."""
    global _NEST_ASYNCIO_APPLIED
    if _NEST_ASYNCIO_APPLIED:
        return
    try:
        import nest_asyncio

        nest_asyncio.apply()
        _NEST_ASYNCIO_APPLIED = True
    except ImportError:
        # nest_asyncio not installed, may cause issues in async contexts
        pass
    except Exception:
        # Silently ignore if nest_asyncio fails to apply
        pass


class _BrowserState:
    """Singleton browser instance for persistent session across tool calls.

    Similar to OpenWorker's approach - one browser window that stays open
    across multiple operations, allowing for interactive workflows like:
    1. Navigate to login page
    2. Fill credentials
    3. Click submit
    4. Navigate to data page
    5. Extract content
    """

    _playwright = None
    _browser = None
    _context = None
    _page: Optional[Page] = None
    _current_frame: Optional[Page] = None  # Current frame context (None = main page)

    @classmethod
    def get_page(cls) -> Page:
        """Get or create browser page.

        Returns:
            Playwright Page object (or Frame if frame is selected)

        Raises:
            ValueError: If Playwright not installed
            RuntimeError: If browser initialization fails
        """
        if not PLAYWRIGHT_AVAILABLE:
            raise ValueError(
                "Browser automation requires Playwright.\n"
                "Install with: pip install playwright && python -m playwright install chromium"
            )

        if cls._page is None:
            # Apply nest_asyncio lazily, only now that a browser tool is in use.
            _ensure_nest_asyncio()
            try:
                # Try to start playwright - this may fail with asyncio errors
                cls._playwright = sync_playwright().start()
            except RuntimeError as e:
                error_msg = str(e)
                if "asyncio.run() cannot be called from a running event loop" in error_msg:
                    # The current event loop is in a state that Playwright's sync
                    # API cannot use (typically because it is running and not
                    # patched for re-entrancy). Re-apply nest_asyncio to the
                    # *current* loop and retry. This recovers cleanly instead of
                    # requiring a full PatchPal restart.
                    try:
                        import nest_asyncio

                        nest_asyncio.apply()
                    except Exception:
                        pass
                    try:
                        cls._playwright = sync_playwright().start()
                    except RuntimeError:
                        # Still failing - provide helpful error
                        raise RuntimeError(
                            "Browser automation failed due to event loop conflict.\n"
                            "This is a known issue with Playwright in certain environments.\n"
                            "Workarounds:\n"
                            "1. Close the browser and restart PatchPal\n"
                            "2. Use web_fetch for static pages instead of browser tools\n"
                            "3. Try: pip install --upgrade nest-asyncio playwright"
                        ) from e
                raise

            # Resolve SSL policy consistently with web_fetch / web_search.
            #
            # IMPORTANT: Unlike `requests` (web_fetch/web_search), the Chromium
            # process launched by Playwright does NOT honor NODE_EXTRA_CA_CERTS,
            # SSL_CERT_FILE, or REQUESTS_CA_BUNDLE for *page navigation* TLS.
            # NODE_EXTRA_CA_CERTS only affects Node's own HTTPS (used when
            # downloading browser binaries), not the launched browser. Chromium
            # validates page certificates against the OS/NSS trust store instead.
            # (Verified empirically: pointing NODE_EXTRA_CA_CERTS at a server's
            # own cert still yields net::ERR_CERT_AUTHORITY_INVALID.)
            #
            # Therefore, to trust a corporate/self-signed CA in the browser you
            # must install it into the OS trust store out-of-band, e.g. on Linux:
            #   certutil -d sql:$HOME/.pki/nssdb -A -t "C,," -n corp-ca \
            #            -i /path/to/corporate-ca.pem
            #
            # The only knob we can meaningfully control here is whether to bypass
            # certificate validation entirely:
            #   - PATCHPAL_VERIFY_SSL=false            -> accept ANY cert
            #   - PATCHPAL_BROWSER_IGNORE_HTTPS_ERRORS=true -> accept ANY cert
            #   - otherwise                            -> validate against OS trust store
            ignore_https_errors = False
            try:
                from patchpal.tools.web_tools import resolve_ssl_verify

                verify, _ca_bundle = resolve_ssl_verify()
                if verify is False:
                    # User explicitly opted out of verification
                    ignore_https_errors = True
            except Exception:
                # If policy resolution fails for any reason, fall back to normal
                # verification rather than silently accepting bad certs.
                ignore_https_errors = False

            # Dedicated opt-out for the browser (corporate proxies whose CA is
            # not in the OS trust store). This is the browser equivalent of
            # requests' verify=False and does NOT affect web_fetch/web_search.
            if os.getenv("PATCHPAL_BROWSER_IGNORE_HTTPS_ERRORS", "").lower() in (
                "true",
                "1",
                "yes",
            ):
                ignore_https_errors = True

            # Use persistent context to maintain cookies, localStorage, and browsing
            # history between sessions. This makes automation less detectable and
            # allows authenticated sessions to persist.
            from pathlib import Path

            user_data_dir = Path.home() / ".patchpal" / "browser_profile"
            user_data_dir.mkdir(parents=True, exist_ok=True)

            # Visible by default so the user can watch; headless where there's no display
            # (servers, containers): PATCHPAL_BROWSER_HEADLESS=true
            headless = config.BROWSER_HEADLESS
            launch_options = dict(
                headless=headless,
                args=[
                    "--disable-blink-features=AutomationControlled",  # Anti-detection
                ],
                viewport={"width": 1280, "height": 900},
                ignore_https_errors=ignore_https_errors,
            )
            # With a window, Chromium's own user agent is accurate (this OS, this
            # version), so it's left alone. Headless Chromium says "HeadlessChrome",
            # which sites treat as a bot; send what the same browser sends with a window.
            if headless:
                user_agent = _windowed_user_agent(cls._playwright.chromium)
                if user_agent:
                    launch_options["user_agent"] = user_agent

            try:
                cls._context = cls._playwright.chromium.launch_persistent_context(
                    str(user_data_dir), **launch_options
                )
                # With persistent context, we get pages directly (no separate browser object)
                cls._browser = None
                cls._page = cls._context.pages[0] if cls._context.pages else cls._context.new_page()
            except Exception:
                # Cleanup on failure
                cls.close(silent=True)
                raise

        return cls._page

    @classmethod
    def get_context(cls) -> Page:
        """Get the current context (frame or page).

        Returns the current frame if one is selected, otherwise returns the main page.
        This is what browser tools should use for operations.

        Returns:
            Playwright Page or Frame object
        """
        if cls._current_frame is not None:
            return cls._current_frame
        return cls.get_page()

    @classmethod
    def set_frame(cls, frame: Optional[Page]) -> None:
        """Set the current frame context.

        Args:
            frame: Frame to switch to, or None to switch back to main page
        """
        cls._current_frame = frame

    @classmethod
    def is_open(cls) -> bool:
        """Check if browser is currently open."""
        return cls._page is not None

    @classmethod
    def close(cls, silent: bool = False):
        """Close browser and cleanup resources.

        Args:
            silent: If True, suppress all output (used during atexit cleanup)
        """
        # Suppress all stderr during close to prevent asyncio error messages
        import io
        import sys

        # Save stderr
        original_stderr = sys.stderr

        try:
            # Redirect stderr to suppress error messages during cleanup
            if silent:
                sys.stderr = io.StringIO()

            if cls._context:
                try:
                    cls._context.close()
                except Exception:
                    pass
            # No separate browser object with persistent context
            if cls._playwright:
                try:
                    cls._playwright.stop()
                except (Exception, RuntimeError):
                    # RuntimeError can happen during shutdown when event loop is closing
                    # Suppress all errors during cleanup, especially asyncio errors
                    pass

                # NOTE: Do NOT manipulate the asyncio event loop here (e.g.
                # asyncio.set_event_loop(asyncio.new_event_loop())). Doing so
                # replaces the loop that nest_asyncio patched at import time with
                # a fresh, unpatched loop. The next sync_playwright().start()
                # then fails with "asyncio.run() cannot be called from a running
                # event loop" on every subsequent call. Playwright's stop()
                # already cleans up its own loop.
                #
                # However, sync_playwright().start() DOES install its own event
                # loop as the thread's current loop while running. After stop(),
                # that loop is closed but may remain registered as the current
                # loop, which breaks the NEXT asyncio.run() call made by other
                # libraries (notably prompt_toolkit's session.prompt(), which is
                # how PatchPal reads the "You:" prompt). The symptom is a flood
                # of "asyncio.run() cannot be called from a running event loop".
                #
                # Fix: ensure the thread has a fresh, OPEN, nest_asyncio-patched
                # loop registered after Playwright tears down. We create a new
                # loop (the previous one is closed/unusable) and re-apply
                # nest_asyncio so re-entrant asyncio.run() works again.
                try:
                    import asyncio as _asyncio

                    _needs_new_loop = True
                    try:
                        _existing = _asyncio.get_event_loop()
                        if _existing is not None and not _existing.is_closed():
                            _needs_new_loop = False
                    except Exception:
                        _needs_new_loop = True

                    if _needs_new_loop:
                        _asyncio.set_event_loop(_asyncio.new_event_loop())

                    try:
                        import nest_asyncio as _nest

                        _nest.apply()
                    except Exception:
                        pass
                except Exception:
                    pass

            cls._page = None
            cls._context = None
            cls._browser = None
            cls._playwright = None
        finally:
            # Always restore stderr
            sys.stderr = original_stderr


# Register cleanup handler to close browser on exit (prevent asyncio errors on Ctrl-C)
# NOTE: Disabled because it may cause asyncio errors during cleanup
# The browser will be closed explicitly by browser_close() or when permission is denied
# def _cleanup_browser():
#     """Cleanup handler called at exit to ensure browser is closed."""
#     try:
#         _BrowserState.close(silent=True)
#     except Exception:
#         # Suppress all errors during exit cleanup
#         pass
#
#
# atexit.register(_cleanup_browser)


def _check_url_security(url: str) -> None:
    """Apply same security checks as web_fetch.

    Args:
        url: URL to validate

    Raises:
        ValueError: If URL fails security checks
    """
    from urllib.parse import urlparse

    from patchpal.tools.web_tools import _check_domain_allowed, _domain_limiter

    if not url.startswith(("http://", "https://")):
        raise ValueError("URL must start with http:// or https://")

    parsed = urlparse(url)
    if not parsed.hostname:
        raise ValueError(f"Invalid URL: cannot extract hostname from {url}")

    # Check domain restrictions (same as web_fetch)
    _check_domain_allowed(parsed.hostname)

    # Rate limiting (same as web_fetch)
    _domain_limiter.check_limit(parsed.hostname, config.WEB_RATE_LIMIT)


def browser_navigate(url: str, wait_until: str = "domcontentloaded") -> str:
    """Navigate browser to a URL.

    Opens a visible Chromium window if not already open. Browser stays open
    for subsequent browser_* operations, allowing interactive workflows.

    Security: Applies same domain filtering and rate limiting as web_fetch.

    Args:
        url: URL to visit (must start with http:// or https://)
        wait_until: When to consider navigation complete (domcontentloaded, load, or networkidle)

    Returns:
        Page title and URL confirmation

    Raises:
        ValueError: If URL invalid or security checks fail
    """
    _operation_limiter.check_limit(f"browser_navigate({url})")

    # Security checks (reuse web_fetch infrastructure)
    _check_url_security(url)

    # Permission check
    permission_manager = _get_permission_manager()
    if not permission_manager.request_permission(
        "browser_navigate",
        f"   ● Navigate browser to: {url}",
        pattern="browser",
    ):
        # User denied permission - close browser to prevent retry issues
        # This ensures a clean state for the next operation
        if _BrowserState.is_open():
            _BrowserState.close(silent=True)
        return "Operation cancelled by user."

    try:
        page = _BrowserState.get_page()
    except RuntimeError as e:
        # If browser initialization fails, make sure it's fully closed
        _BrowserState.close(silent=True)
        error_msg = str(e)
        if "asyncio.run() cannot be called from a running event loop" in error_msg:
            return (
                "✗ Browser automation error: Event loop conflict.\n"
                "Browser has been closed. Please restart PatchPal to use browser tools.\n"
                "Alternative: Use web_fetch for static pages instead."
            )
        raise

    try:
        # Navigate with timeout
        page.goto(url, wait_until=wait_until, timeout=30000)

        # Reset frame context when navigating to new page
        _BrowserState.set_frame(None)

        # Wait a moment for any modals to appear
        page.wait_for_timeout(1000)

        # Auto-dismiss any modal overlays
        _dismiss_modals(page)

        return f"✓ Navigated to: {page.title()}\nURL: {page.url}"
    except Exception as e:
        error_msg = str(e)
        # Check for specific errors that might need browser restart
        if "asyncio" in error_msg.lower() or "event loop" in error_msg.lower():
            _BrowserState.close(silent=True)
            return (
                "✗ Browser error occurred. Browser has been closed.\n"
                "You may need to restart PatchPal to use browser tools again."
            )
        # For other navigation errors, leave browser open
        return f"✗ Navigation failed: {error_msg}"


def browser_click(selector: str) -> str:
    """Click an element in the browser.

    Supports multiple selector types for flexibility:
    - CSS selector: "#submit-button", ".btn-primary", "button.login"
    - Text content: "text=Login", "text=Submit Form"
    - ARIA role: "role=button:Submit", "role=link:Home"

    Args:
        selector: Element selector (CSS, text=..., or role=...)

    Returns:
        Confirmation message with current URL

    Raises:
        ValueError: If browser not open or element not found
    """
    _operation_limiter.check_limit(f"browser_click({selector[:50]})")

    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first to open a page.")

    permission_manager = _get_permission_manager()
    if not permission_manager.request_permission(
        "browser_click",
        f"   ● Click element: {selector}",
        pattern="browser",
    ):
        return "Operation cancelled by user."

    page = _BrowserState.get_context()  # Use current frame context

    # Capture URL before click to detect navigation
    old_url = page.url

    # Handle different selector types (OpenWorker pattern)
    try:
        if selector.startswith("text="):
            page.get_by_text(selector[5:], exact=False).first.click(timeout=10000)
        elif selector.startswith("role="):
            role_name = selector[5:]
            if ":" in role_name:
                role, name = role_name.split(":", 1)
                page.get_by_role(role.strip(), name=name.strip()).first.click(timeout=10000)
            else:
                page.get_by_role(role_name.strip()).first.click(timeout=10000)
        else:
            # CSS selector
            page.locator(selector).first.click(timeout=10000)
    except Exception as e:
        return f"✗ Failed to click '{selector}': {e}\nTip: Use browser_get_text() to see available elements"

    # Check for modals that might appear after clicking
    try:
        page.wait_for_timeout(500)
        _dismiss_modals(page)
    except Exception:
        pass

    # Check if click caused navigation - apply rate limiting to prevent abuse
    # (e.g., rapidly clicking "Next Page" links to spider a site)
    new_url = page.url
    if old_url != new_url:
        try:
            from urllib.parse import urlparse

            from patchpal.tools.web_tools import _domain_limiter

            parsed = urlparse(new_url)
            if parsed.hostname:
                # Navigation occurred - apply same rate limiting as browser_navigate
                _domain_limiter.check_limit(parsed.hostname, config.WEB_RATE_LIMIT)
        except Exception:
            # Don't fail the click if rate limiting check has issues
            pass

    return f"✓ Clicked: {selector}\nCurrent URL: {page.url}"


def browser_fill(selector: str, text: str, clear: bool = True) -> str:
    """Fill a form field with text.

    Supports multiple selector types:
    - CSS selector: "#username", "input[name='email']"
    - Placeholder text: "placeholder=Enter email"
    - Label text: "label=Username"

    Args:
        selector: Field selector (CSS, placeholder=..., or label=...)
        text: Text to enter into the field
        clear: Whether to clear existing content first (default: True)

    Returns:
        Confirmation message

    Raises:
        ValueError: If browser not open or field not found
    """
    _operation_limiter.check_limit(f"browser_fill({selector[:50]})")

    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first to open a page.")

    permission_manager = _get_permission_manager()
    # Show truncated text in permission prompt
    text_display = text if len(text) <= 100 else text[:97] + "..."
    if not permission_manager.request_permission(
        "browser_fill",
        f"   ● Fill '{selector}' with: {text_display}",
        pattern="browser",
    ):
        return "Operation cancelled by user."

    page = _BrowserState.get_context()  # Use current frame context

    try:
        if selector.startswith("placeholder="):
            locator = page.get_by_placeholder(selector[12:]).first
        elif selector.startswith("label="):
            locator = page.get_by_label(selector[6:]).first
        else:
            # CSS selector
            locator = page.locator(selector).first

        if clear:
            locator.fill(text, timeout=10000)
        else:
            # Type without clearing (append)
            locator.type(text, timeout=10000)
    except Exception as e:
        return f"✗ Failed to fill '{selector}': {e}\nTip: Use browser_get_text() to see available form fields"

    return f"✓ Filled '{selector}'\nCurrent URL: {page.url}"


def browser_screenshot(path: str = "", full_page: bool = False) -> str:
    """Take a screenshot of the current browser page.

    By default only the visible window is captured, so the image stays readable.
    To see more of a long page, call browser_scroll() and take another screenshot.

    Note: Screenshots are always taken of the main page, not individual frames.
    If you've switched to a frame, the screenshot will still capture the main page.

    Args:
        path: Where to save screenshot. If empty, saves to /tmp/patchpal_screenshot.png
        full_page: Capture the entire scrollable page instead of just the visible window.
            Very tall pages are scaled down when read, which can make text unreadable.

    Returns:
        Path to saved screenshot file

    Raises:
        ValueError: If browser not open
    """
    _operation_limiter.check_limit("browser_screenshot")

    # Some models send booleans as strings
    if isinstance(full_page, str):
        full_page = full_page.strip().lower() in ("true", "1", "yes")

    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first to open a page.")

    # Always use main page for screenshots (frames don't have screenshot method)
    page = _BrowserState.get_page()

    # Default path if not specified
    if not path:
        path = "/tmp/patchpal_screenshot.png"

    save_path = Path(path).expanduser().resolve()
    save_path.parent.mkdir(parents=True, exist_ok=True)

    page.screenshot(path=str(save_path), full_page=bool(full_page))

    scope = "full page" if full_page else "visible window"
    return f"✓ Screenshot saved ({scope}): {save_path}\nURL: {page.url}\nTitle: {page.title()}"


def browser_get_text(max_chars: int = 20000) -> str:
    """Get all visible text from the current browser page.

    Extracts rendered text content after JavaScript execution, unlike web_fetch
    which only gets static HTML. Useful for single-page applications and
    dynamically loaded content.

    Note: This extracts only visible text, not HTML structure. To see HTML with
    element IDs/names for form interaction, use browser_get_html() instead.

    Args:
        max_chars: Maximum characters to return (default: 20000)

    Returns:
        Page text content with title and URL

    Raises:
        ValueError: If browser not open
    """
    _operation_limiter.check_limit("browser_get_text")

    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first to open a page.")

    page = _BrowserState.get_context()  # Use current frame context

    # Extract text from body
    text = page.locator("body").inner_text(timeout=5000)

    # Clean up excessive newlines
    text = re.sub(r"\n{3,}", "\n\n", text)

    # Truncate if too long
    truncated = False
    if len(text) > max_chars:
        text = text[:max_chars]
        truncated = True

    # Track URLs found in page (integrate with web_fetch's URL tracking)
    if not config.ALLOW_DYNAMIC_URLS:
        try:
            from patchpal.tools.web_tools import _url_tracker

            _url_tracker.add_urls_from_text(text)
        except Exception:
            pass  # Graceful degradation if web_tools not available

    result = f"Title: {page.title()}\nURL: {page.url}\n\n{text}"

    if truncated:
        result += f"\n\n[... text truncated at {max_chars} characters ...]"

    return result


def browser_get_html(max_chars: int = 50000) -> str:
    """Get the HTML source code from the current browser page or frame.

    Extracts the raw HTML, which is useful for finding element IDs, names, and
    attributes needed for form interaction. Unlike browser_get_text(), this shows
    the actual HTML structure with <input>, <select>, and other form elements.

    Particularly useful for sites with complex forms or framesets where you need
    to identify specific field names or IDs.

    Args:
        max_chars: Maximum characters to return (default: 50000)

    Returns:
        HTML source code with title and URL

    Raises:
        ValueError: If browser not open
    """
    _operation_limiter.check_limit("browser_get_html")

    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first to open a page.")

    page = _BrowserState.get_context()  # Use current frame context

    # Get HTML content
    try:
        html = page.content()
    except Exception as e:
        return f"✗ Failed to get HTML: {e}"

    # Truncate if too long
    truncated = False
    if len(html) > max_chars:
        html = html[:max_chars]
        truncated = True

    result = f"Title: {page.title()}\nURL: {page.url}\n\nHTML Content:\n{html}"

    if truncated:
        result += f"\n\n[... HTML truncated at {max_chars} characters ...]"

    return result


def browser_scroll(direction: str = "down", amount: int = 0, selector: str = "") -> str:
    """Scroll the browser page to load lazy-loaded content or navigate long pages.

    Useful for infinite scroll sites (Twitter, Reddit, Unsplash), long articles,
    or revealing content that loads dynamically as you scroll.

    Args:
        direction: Scroll direction - "down", "up", "bottom", "top"
        amount: Pixels to scroll (0 = scroll by viewport height). Ignored for "bottom"/"top".
        selector: Optional CSS selector to scroll to a specific element

    Returns:
        Confirmation message with scroll position

    Raises:
        ValueError: If browser not open or invalid direction

    Examples:
        browser_scroll(direction="down")  # Scroll down one viewport
        browser_scroll(direction="down", amount=500)  # Scroll down 500px
        browser_scroll(direction="bottom")  # Scroll to bottom of page
        browser_scroll(selector="#footer")  # Scroll to specific element
    """
    _operation_limiter.check_limit("browser_scroll")

    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first to open a page.")

    page = _BrowserState.get_context()  # Use current frame context

    # Validate direction
    valid_directions = ["down", "up", "bottom", "top"]
    if direction not in valid_directions:
        return f"✗ Invalid direction '{direction}'. Use: {', '.join(valid_directions)}"

    try:
        if selector:
            # Scroll to specific element
            page.locator(selector).first.scroll_into_view_if_needed(timeout=5000)
            return f"✓ Scrolled to element: {selector}\nCurrent URL: {page.url}"

        if direction == "bottom":
            # Scroll to absolute bottom
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        elif direction == "top":
            # Scroll to absolute top
            page.evaluate("window.scrollTo(0, 0)")
        else:
            # Relative scroll (down/up)
            if amount == 0:
                # Default: scroll by viewport height
                viewport_height = page.evaluate("window.innerHeight")
                amount = viewport_height

            if direction == "down":
                page.evaluate(f"window.scrollBy(0, {amount})")
            elif direction == "up":
                page.evaluate(f"window.scrollBy(0, -{amount})")

        # Wait a moment for lazy content to load
        page.wait_for_timeout(1000)

        # Get new scroll position
        scroll_y_after = page.evaluate("window.pageYOffset")
        scroll_height = page.evaluate("document.body.scrollHeight")

        return (
            f"✓ Scrolled {direction}"
            + (f" {amount}px" if amount > 0 and direction in ["down", "up"] else "")
            + f"\nScroll position: {int(scroll_y_after)}px (page height: {int(scroll_height)}px)"
            + f"\nCurrent URL: {page.url}"
        )

    except Exception as e:
        return f"✗ Failed to scroll: {e}"


def browser_execute_script(script: str) -> str:
    """Execute JavaScript code in the current browser page and return the result.

    Allows direct DOM manipulation, querying elements, counting items, or executing
    complex interactions that aren't possible with standard browser tools. The script
    runs in the page context and can access all page variables and functions.

    Useful for:
    - Counting elements (e.g., images on Unsplash)
    - Complex form interactions
    - Triggering custom JavaScript events
    - Extracting structured data from the page
    - Session keep-alive for timeout-sensitive sites

    Args:
        script: JavaScript code to execute (must return a serializable value)

    Returns:
        String representation of the script's return value

    Raises:
        ValueError: If browser not open or script execution fails

    Examples:
        # Count images
        browser_execute_script("document.querySelectorAll('img').length")

        # Get page title
        browser_execute_script("document.title")

        # Fill form directly
        browser_execute_script("document.querySelector('#email').value = 'test@example.com'")

        # Get all link URLs
        browser_execute_script("Array.from(document.querySelectorAll('a')).map(a => a.href)")
    """
    _operation_limiter.check_limit("browser_execute_script")

    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first to open a page.")

    permission_manager = _get_permission_manager()
    # Truncate long scripts for display
    script_display = script if len(script) <= 200 else script[:197] + "..."
    if not permission_manager.request_permission(
        "browser_execute_script",
        f"   ● Execute JavaScript:\n      {script_display}",
        pattern="browser",
    ):
        return "Operation cancelled by user."

    page = _BrowserState.get_context()  # Use current frame context

    try:
        result = page.evaluate(script)

        # Convert result to string representation
        if result is None:
            return "✓ Script executed (returned: null)"
        elif isinstance(result, (str, int, float, bool)):
            return f"✓ Script result: {result}"
        elif isinstance(result, (list, dict)):
            import json

            result_str = json.dumps(result, indent=2)
            # Truncate very long results
            if len(result_str) > 5000:
                result_str = (
                    result_str[:5000] + f"\n... [truncated, total length: {len(result_str)}]"
                )
            return f"✓ Script result:\n{result_str}"
        else:
            return f"✓ Script result: {str(result)}"

    except Exception as e:
        return f"✗ Script execution failed: {e}\nTip: Make sure the script returns a serializable value (string, number, array, object)"


def browser_press_key(key: str, selector: str = "") -> str:
    """Press a keyboard key, optionally on a specific element.

    Useful for submitting forms (Enter), dismissing modals (Escape), navigating
    dropdowns (ArrowDown/ArrowUp), or triggering keyboard shortcuts.

    Args:
        key: Key to press - common keys include:
             - Enter (submit forms)
             - Escape (close modals/dialogs)
             - Tab (navigate fields)
             - Backspace, Delete
             - ArrowUp, ArrowDown, ArrowLeft, ArrowRight
             - Space
             - For modifiers: Control+a, Shift+Tab, etc.
        selector: Optional CSS selector to focus element before pressing key.
                 If omitted, presses key on currently focused element or page.

    Returns:
        Confirmation message

    Raises:
        ValueError: If browser not open or element not found

    Examples:
        browser_press_key("Enter", "input[name='search']")  # Submit search form
        browser_press_key("Escape")  # Close modal dialog
        browser_press_key("ArrowDown", "select[name='country']")  # Navigate dropdown
    """
    _operation_limiter.check_limit(f"browser_press_key({key})")

    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first to open a page.")

    page = _BrowserState.get_context()  # Use current frame context

    try:
        # If selector provided, focus that element first
        if selector:
            locator = page.locator(selector).first
            locator.focus(timeout=5000)
            # Press key on the focused element
            locator.press(key, timeout=5000)
            return f"✓ Pressed '{key}' on '{selector}'\nCurrent URL: {page.url}"
        else:
            # Press key on page (currently focused element or page itself)
            page.keyboard.press(key)
            return f"✓ Pressed '{key}'\nCurrent URL: {page.url}"
    except Exception as e:
        return f"✗ Failed to press key '{key}': {e}\nTip: Common keys are Enter, Escape, Tab, ArrowDown, etc."


def browser_wait(milliseconds: int = 1000, selector: str = "") -> str:
    """Wait for a duration or for an element to appear.

    Useful for waiting for dynamic content to load or animations to complete.

    Args:
        milliseconds: How long to wait (default: 1000ms, max: 30000ms)
        selector: Optional CSS selector to wait for. If provided, waits for element to appear.

    Returns:
        Confirmation message

    Raises:
        ValueError: If browser not open or timeout exceeded
    """
    _operation_limiter.check_limit("browser_wait")

    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first to open a page.")

    page = _BrowserState.get_context()  # Use current frame context

    # Cap wait time at 30 seconds
    wait_ms = max(100, min(int(milliseconds), 30000))

    try:
        if selector:
            # Wait for element to appear
            page.locator(selector).first.wait_for(timeout=wait_ms, state="visible")
            return f"✓ Element appeared: {selector}\nCurrent URL: {page.url}"
        else:
            # Simple duration wait
            page.wait_for_timeout(wait_ms)
            return f"✓ Waited {wait_ms}ms\nCurrent URL: {page.url}"
    except Exception as e:
        return f"✗ Wait timeout: {e}"


def browser_close() -> str:
    """Close the browser and cleanup resources.

    Closes the browser window and releases all associated resources.
    Safe to call even if browser is already closed.

    Returns:
        Confirmation message
    """
    if not _BrowserState.is_open():
        return "Browser already closed"

    _BrowserState.close()
    return "✓ Browser closed"


def browser_dismiss_modals() -> str:
    """Manually dismiss modal overlays blocking interaction.

    Many sites show modal popups (login prompts, newsletter signups, cookie notices,
    app download prompts) that block clicks and form interactions. This tool attempts
    to close them automatically.

    browser_navigate() and browser_click() already try to auto-dismiss modals, but
    use this tool if you still see modals blocking your actions.

    Returns:
        Confirmation message

    Raises:
        ValueError: If browser not open
    """
    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first.")

    page = _BrowserState.get_context()
    _dismiss_modals(page)
    return "✓ Attempted to dismiss modals. Check browser window to verify."


def browser_list_frames() -> str:
    """List all frames/iframes in the current page.

    Many older government and enterprise sites use framesets or iframes to organize
    content. This tool lists all available frames with their names, URLs, and indices,
    which you can use with browser_switch_frame() to interact with content inside frames.

    Returns:
        Formatted list of frames with indices, names, and URLs

    Raises:
        ValueError: If browser not open
    """
    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first.")

    page = _BrowserState.get_page()  # Always use main page to list frames
    frames = page.frames

    if len(frames) <= 1:
        return "✓ No frames found. Page uses standard layout (not framesets/iframes)."

    result = f"✓ Found {len(frames)} frame(s):\n\n"
    for i, frame in enumerate(frames):
        name = frame.name or "(unnamed)"
        url = frame.url or "(no URL)"
        is_main = " [MAIN]" if i == 0 else ""
        result += f"  [{i}] {name}{is_main}\n      URL: {url}\n\n"

    result += (
        "To interact with content in a frame, use:\n"
        "  browser_switch_frame(index) - switch by index number\n"
        "  browser_switch_frame(name='framename') - switch by frame name\n"
        "  browser_switch_frame() - return to main page"
    )

    return result


def browser_switch_frame(index: Optional[int] = None, name: Optional[str] = None) -> str:
    """Switch to a frame/iframe for interaction.

    Many sites (especially older government/enterprise sites) use framesets or iframes.
    Normal browser_click(), browser_fill(), etc. only work in the current frame context.
    Use this tool to switch to a specific frame before interacting with its content.

    After switching, all subsequent browser operations will target that frame until you
    switch back to the main page or to another frame.

    Args:
        index: Frame index from browser_list_frames() (0 is main page)
        name: Frame name attribute (alternative to index)

    Returns:
        Confirmation message with frame details

    Raises:
        ValueError: If browser not open, or both/neither index and name specified

    Examples:
        browser_switch_frame(index=1)  # Switch to first frame
        browser_switch_frame(name='content')  # Switch to frame named 'content'
        browser_switch_frame()  # Return to main page (index=0)
    """
    _operation_limiter.check_limit("browser_switch_frame")

    if not _BrowserState.is_open():
        raise ValueError("Browser not open. Use browser_navigate(url) first.")

    # Handle parameter validation
    if index is not None and name is not None:
        raise ValueError("Specify either 'index' or 'name', not both.")

    page = _BrowserState.get_page()  # Always work from main page
    frames = page.frames

    # Default to main page if no arguments
    if index is None and name is None:
        index = 0

    try:
        if name is not None:
            # Find frame by name
            target_frame = None
            for i, frame in enumerate(frames):
                if frame.name == name:
                    target_frame = frame
                    index = i
                    break
            if target_frame is None:
                available = [f.name or "(unnamed)" for f in frames]
                return f"✗ Frame '{name}' not found. Available frames: {', '.join(available)}"
        else:
            # Use index
            if index < 0 or index >= len(frames):
                return f"✗ Invalid frame index {index}. Valid range: 0-{len(frames) - 1}\nUse browser_list_frames() to see available frames."
            target_frame = frames[index]

        # Switch context
        if index == 0:
            # Main page
            _BrowserState.set_frame(None)
            return f"✓ Switched to main page\nURL: {page.url}"
        else:
            # Frame
            _BrowserState.set_frame(target_frame)
            frame_name = target_frame.name or "(unnamed)"
            frame_url = target_frame.url or "(no URL)"
            return f"✓ Switched to frame [{index}] {frame_name}\nFrame URL: {frame_url}\n\nYou can now use browser_click(), browser_fill(), etc. to interact with this frame."

    except Exception as e:
        return f"✗ Failed to switch frame: {e}"


# Public API - functions available to agent
__all__ = [
    "browser_navigate",
    "browser_click",
    "browser_fill",
    "browser_screenshot",
    "browser_get_text",
    "browser_get_html",
    "browser_scroll",
    "browser_execute_script",
    "browser_wait",
    "browser_dismiss_modals",
    "browser_list_frames",
    "browser_switch_frame",
    "browser_close",
    "PLAYWRIGHT_AVAILABLE",
]
