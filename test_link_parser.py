"""Unit tests for link_parser and bot functions."""
import asyncio
from types import SimpleNamespace

import pytest
from access import _cache, chat_member_allowed, is_user_allowed
from link_parser import (
    extract_url,
    is_domain_allowed,
    _load_allowed_domains,
    _parse_proxy,
    _httpx_proxy_url,
    _playwright_proxy,
    _browser_headless,
    _parse_ozon_html,
    _is_ozon_product_url,
)


def test_extract_url_basic():
    """Test extracting URL from plain text."""
    assert extract_url("https://example.com/page") == "https://example.com/page"
    assert extract_url("Check https://example.com/page now") == "https://example.com/page"


def test_extract_url_with_query():
    """Test extracting URL with query parameters."""
    url = "https://www.wildberries.ru/catalog/867653263/detail.aspx?targetUrl=MI"
    assert extract_url(f"Look at {url}") == url


def test_extract_url_ozon():
    """Test Ozon URL extraction."""
    url = "https://www.ozon.ru/product/svezhaya-nota-123456/"
    assert extract_url(f"See {url}") == url


def test_extract_url_yandex_market():
    """Test Yandex Market URL extraction."""
    url = "https://market.yandex.ru/card/test/12345?cpc=abc"
    assert extract_url(f"Link: {url}") == url


def test_extract_url_aliexpress():
    """Test AliExpress URL extraction."""
    url = "https://aliexpress.ru/item/1005013068124123.html?spm=abc"
    assert extract_url(f"Check {url}") == url


def test_extract_url_returns_none_for_no_url():
    """Test that None is returned when no URL found."""
    assert extract_url("Just some text without links") is None
    assert extract_url("") is None
    assert extract_url(None) is None


def test_load_allowed_domains():
    """Test loading allowed domains from JSON."""
    domains = _load_allowed_domains()
    assert "wildberries.ru" in domains
    assert "ozon.ru" in domains
    assert "market.yandex.ru" in domains
    assert "aliexpress.ru" in domains
    assert "ali.click" in domains


def test_is_domain_allowed():
    """Test domain allowance check."""
    assert is_domain_allowed("https://www.wildberries.ru/catalog/123") is True
    assert is_domain_allowed("https://ozon.ru/product/123") is True
    assert is_domain_allowed("https://market.yandex.ru/card/123") is True
    assert is_domain_allowed("https://aliexpress.ru/item/123") is True
    assert is_domain_allowed("https://ali.click/abc") is True
    assert is_domain_allowed("https://example.com/page") is False
    assert is_domain_allowed("https://google.com") is False


def test_is_domain_allowed_case_insensitive():
    """Test domain check is case insensitive."""
    assert is_domain_allowed("https://WWW.WILDBERRIES.RU/catalog/123") is True
    assert is_domain_allowed("https://Market.Yandex.Ru/card/123") is True


def test_parse_proxy_url():
    assert _parse_proxy("http://user:p%40ss@1.2.3.4:8080") == (
        "http://1.2.3.4:8080",
        "user",
        "p@ss",
    )


def test_parse_proxy_host_port_user_pass():
    assert _parse_proxy("1.2.3.4:8080:user:pass") == (
        "http://1.2.3.4:8080",
        "user",
        "pass",
    )


def test_httpx_proxy_url_normalized(monkeypatch):
    monkeypatch.setenv("MARKETPLACE_PROXY", "1.2.3.4:8080:user:p@ss")
    assert _httpx_proxy_url() == "http://user:p%40ss@1.2.3.4:8080"


def test_playwright_proxy_dict(monkeypatch):
    monkeypatch.setenv("MARKETPLACE_PROXY", "socks5://user:pass@host:1080")
    assert _playwright_proxy() == {
        "server": "socks5://host:1080",
        "username": "user",
        "password": "pass",
    }


def test_playwright_proxy_absent(monkeypatch):
    monkeypatch.delenv("MARKETPLACE_PROXY", raising=False)
    assert _playwright_proxy() is None
    assert _httpx_proxy_url() is None


def test_browser_headless_env(monkeypatch):
    monkeypatch.delenv("PLAYWRIGHT_HEADLESS", raising=False)
    assert _browser_headless() is True
    monkeypatch.setenv("PLAYWRIGHT_HEADLESS", "false")
    assert _browser_headless() is False
    monkeypatch.setenv("PLAYWRIGHT_HEADLESS", "0")
    assert _browser_headless() is False


def test_parse_ozon_html_jsonld_and_price_state():
    html_content = """
    <html><body>
      <h1>Fallback heading</h1>
      <div id="state-webPrice-1-default-1"
           data-state='{"cardPrice":"3 520 ₽","price":"3 911 ₽","originalPrice":"16 388 ₽"}'></div>
      <script type="application/ld+json">
        {"@type":"Product","name":"Real Ozon Title",
         "image":["https://ir.ozone.ru/s3/multimedia-f/6686467215.jpg"],
         "offers":{"@type":"Offer","price":"3911"}}
      </script>
    </body></html>
    """
    result = _parse_ozon_html(html_content, "https://ozon.ru/t/test")
    assert result["title"] == "Real Ozon Title"
    assert result["price"] == "3520 (3911)"
    assert result["image"] == "https://ir.ozone.ru/s3/multimedia-f/6686467215.jpg"
    assert result["domain"] == "ozon.ru"


def test_parse_ozon_html_fallback_to_h1_and_og_image():
    html_content = """
    <html><head>
      <meta property="og:image" content="https://ir.ozone.ru/s3/multimedia-f/c600/6686467215.jpg">
      <meta property="og:title" content="OG title">
    </head><body>
      <h1>Heading title</h1>
    </body></html>
    """
    result = _parse_ozon_html(html_content, "https://ozon.ru/t/test")
    assert result["title"] == "Heading title"
    assert result["price"] is None
    assert result["image"] == "https://ir.ozone.ru/s3/multimedia-f/6686467215.jpg"


def test_parse_ozon_html_captcha_page_returns_none():
    assert _parse_ozon_html("<html><body>captcha</body></html>", "https://ozon.ru/t/test") is None


def test_is_ozon_product_url():
    assert _is_ozon_product_url("https://www.ozon.ru/product/foo-123/") is True
    assert _is_ozon_product_url("https://www.ozon.ru/product/123/?sh=abc") is True
    assert _is_ozon_product_url(
        "https://www.ozon.ru/search/?text=Холст&product_id=6114965509"
    ) is False
    assert _is_ozon_product_url("https://www.ozon.ru/category/holst/") is False


def test_chat_member_allowed_statuses():
    assert chat_member_allowed(SimpleNamespace(status="creator")) is True
    assert chat_member_allowed(SimpleNamespace(status="administrator")) is True
    assert chat_member_allowed(SimpleNamespace(status="member")) is True
    assert chat_member_allowed(SimpleNamespace(status="restricted", is_member=True)) is True
    assert chat_member_allowed(SimpleNamespace(status="restricted", is_member=False)) is False
    assert chat_member_allowed(SimpleNamespace(status="left")) is False
    assert chat_member_allowed(SimpleNamespace(status="kicked")) is False


def test_is_user_allowed_caches_result(monkeypatch):
    class FakeBot:
        def __init__(self):
            self.calls = 0

        async def get_chat_member(self, chat_id, user_id):
            self.calls += 1
            return SimpleNamespace(status="member")

    _cache.clear()
    monkeypatch.setenv("ACCESS_CACHE_TTL", "300")
    bot = FakeBot()
    assert asyncio.run(is_user_allowed(bot, -1001234567890, 42)) is True
    assert asyncio.run(is_user_allowed(bot, -1001234567890, 42)) is True
    assert bot.calls == 1
    _cache.clear()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
