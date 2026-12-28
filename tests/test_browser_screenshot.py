"""Tests for browser_screenshot (visible window vs full page), using a mocked page."""

from unittest.mock import MagicMock

import pytest

from patchpal.tools import browser_tools


@pytest.fixture
def mock_page(monkeypatch):
    page = MagicMock()
    page.url = "https://example.com"
    page.title.return_value = "Example"
    monkeypatch.setattr(browser_tools._BrowserState, "is_open", classmethod(lambda cls: True))
    monkeypatch.setattr(browser_tools._BrowserState, "get_page", classmethod(lambda cls: page))
    return page


def test_screenshot_defaults_to_visible_window(mock_page, tmp_path):
    out = tmp_path / "shot.png"
    result = browser_tools.browser_screenshot(str(out))

    mock_page.screenshot.assert_called_once_with(path=str(out.resolve()), full_page=False)
    assert "visible window" in result


@pytest.mark.parametrize("value", [True, "true", "True", "1", "yes"])
def test_screenshot_full_page(mock_page, tmp_path, value):
    out = tmp_path / "shot.png"
    result = browser_tools.browser_screenshot(str(out), full_page=value)

    mock_page.screenshot.assert_called_once_with(path=str(out.resolve()), full_page=True)
    assert "full page" in result


@pytest.mark.parametrize("value", [False, "false", "0", "no", ""])
def test_screenshot_full_page_false_strings(mock_page, tmp_path, value):
    out = tmp_path / "shot.png"
    browser_tools.browser_screenshot(str(out), full_page=value)

    mock_page.screenshot.assert_called_once_with(path=str(out.resolve()), full_page=False)


def test_screenshot_schema_has_full_page():
    from patchpal.tools.definitions import TOOLS

    schema = next(t for t in TOOLS if t["function"]["name"] == "browser_screenshot")
    prop = schema["function"]["parameters"]["properties"]["full_page"]
    assert prop["type"] == "boolean"
