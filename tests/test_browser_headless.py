"""Tests for PATCHPAL_BROWSER_HEADLESS and the browser's user agent, using a fake Playwright."""

import sys
from pathlib import Path

import pytest

from patchpal.tools import browser_tools


@pytest.fixture
def launched(monkeypatch, tmp_path):
    """Start the browser with a fake Playwright; returns the launch kwargs."""
    calls = {}

    class FakeChromium:
        executable_path = "/opt/chromium/chrome"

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


WINDOWED_LINUX_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/161.0.0.0 Safari/537.36"
)


def test_windowed_browser_keeps_its_own_user_agent(launched, monkeypatch):
    """With a window, Chromium's user agent is already accurate: no override."""
    monkeypatch.delenv("PATCHPAL_BROWSER_HEADLESS", raising=False)
    monkeypatch.setattr(browser_tools, "_chromium_major_version", lambda exe: 161)
    assert "user_agent" not in launched()


def test_headless_sends_the_windowed_user_agent(launched, monkeypatch):
    """Headless Chromium would say "HeadlessChrome/<version>"; send what the same browser
    sends with a window (this OS, its real version), not a fixed one."""
    monkeypatch.setenv("PATCHPAL_BROWSER_HEADLESS", "true")
    monkeypatch.setattr(sys, "platform", "linux")
    seen = []
    monkeypatch.setattr(
        browser_tools, "_chromium_major_version", lambda exe: seen.append(exe) or 161
    )
    assert launched()["user_agent"] == WINDOWED_LINUX_UA
    assert seen == ["/opt/chromium/chrome"]


def test_headless_without_a_version_keeps_chromiums_user_agent(launched, monkeypatch):
    monkeypatch.setenv("PATCHPAL_BROWSER_HEADLESS", "true")
    monkeypatch.setattr(browser_tools, "_chromium_major_version", lambda exe: None)
    assert "user_agent" not in launched()


@pytest.mark.parametrize(
    "platform, expected",
    [
        ("linux", "X11; Linux x86_64"),
        ("darwin", "Macintosh; Intel Mac OS X 10_15_7"),
        ("win32", "Windows NT 10.0; Win64; x64"),
    ],
)
def test_windowed_user_agent_per_platform(monkeypatch, platform, expected):
    class Chromium:
        executable_path = "chrome"

    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(browser_tools, "_chromium_major_version", lambda exe: 120)
    assert browser_tools._windowed_user_agent(Chromium()) == (
        f"Mozilla/5.0 ({expected}) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )


@pytest.mark.parametrize(
    "output, major",
    [
        ("Google Chrome for Testing 161.0.8219.4\n", 161),
        ("Chromium 120.0.6099.28 snap\n", 120),
        ("", None),
    ],
)
def test_chromium_major_version(monkeypatch, output, major):
    import subprocess

    class Result:
        stdout = output

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: Result())
    assert browser_tools._chromium_major_version("chrome") == major


def test_chromium_major_version_missing_executable():
    assert browser_tools._chromium_major_version("/nonexistent/chrome") is None
