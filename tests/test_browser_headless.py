"""Tests for PATCHPAL_BROWSER_HEADLESS, using a fake Playwright."""

from pathlib import Path

import pytest

from patchpal.tools import browser_tools


@pytest.fixture
def launched(monkeypatch, tmp_path):
    """Start the browser with a fake Playwright; returns the launch kwargs."""
    calls = {}

    class FakeChromium:
        def launch_persistent_context(self, user_data_dir, **kwargs):
            calls.update(kwargs, user_data_dir=user_data_dir)

            class Context:
                pages = ["page"]

            return Context()

    class FakePlaywright:
        chromium = FakeChromium()

        def stop(self):
            pass

    class FakeStarter:
        def start(self):
            return FakePlaywright()

    monkeypatch.setattr(browser_tools, "PLAYWRIGHT_AVAILABLE", True)
    monkeypatch.setattr(browser_tools, "sync_playwright", lambda: FakeStarter(), raising=False)
    monkeypatch.setattr(browser_tools, "_ensure_nest_asyncio", lambda: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    state = browser_tools._BrowserState
    for attr in ("_page", "_context", "_browser", "_playwright"):
        monkeypatch.setattr(state, attr, None, raising=False)

    def launch():
        state.get_page()
        return calls

    yield launch
    for attr in ("_page", "_context", "_browser", "_playwright"):
        setattr(state, attr, None)


def test_browser_is_visible_by_default(launched, monkeypatch):
    monkeypatch.delenv("PATCHPAL_BROWSER_HEADLESS", raising=False)
    assert launched()["headless"] is False


@pytest.mark.parametrize("value", ["true", "1", "yes"])
def test_browser_headless(launched, monkeypatch, value):
    monkeypatch.setenv("PATCHPAL_BROWSER_HEADLESS", value)
    assert launched()["headless"] is True
