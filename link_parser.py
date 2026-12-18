# -*- coding: utf-8 -*-
"""Загрузка страницы по ссылке и извлечение метаданных (название, описание, картинка)."""

import html
import json
import logging
import os
import re
import socket
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlparse, urlsplit

import aiofiles
import httpx
from bs4 import BeautifulSoup

log = logging.getLogger("link_parser")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "Accept-Encoding": "gzip, deflate, br",
    "Cache-Control": "max-age=0",
    "Sec-Ch-Ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

# Ozon-specific headers (needs cookies for product pages)
OZON_HEADERS = {
    **HEADERS,
    "Referer": "https://www.ozon.ru/",
    "Origin": "https://www.ozon.ru/",
}

# WB API
WB_API_URL = "https://card.wb.ru/cards/v2/detail"
WB_API_URL_ALT = "https://catalog.wb.ru/cards/v2/detail"
WB_API_URL_MOBILE = "https://mobile.wb.ru/api/v2/detail"
WB_API_PARAMS = {
    "appType": "1",
    "curr": "rub",
    "dest": "-1257786",
    "spp": "30",
    "hide_dtype": "10",
    "ab_testing": "false",
    "lang": "ru",
}

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

# --- Deployment helpers (proxy / browser / platform) ---

def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_proxy(raw: str | None) -> tuple[str, str | None, str | None] | None:
    """Normalize a proxy env value to (server_url, username, password).

    Supports `scheme://user:pass@host:port` and the common
    `host:port:user:pass` form used by many proxy providers.
    """
    if not raw or not raw.strip():
        return None
    raw = raw.strip()
    if "://" not in raw:
        parts = raw.split(":")
        if len(parts) == 4:
            host, port, user, password = parts
            return f"http://{host}:{port}", user, password
        if len(parts) == 2:
            return f"http://{raw}", None, None
        return None

    parsed = urlsplit(raw)
    if not parsed.scheme or not parsed.hostname:
        return None
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    username = unquote(parsed.username) if parsed.username else None
    password = unquote(parsed.password) if parsed.password else None
    return f"{parsed.scheme}://{netloc}", username, password


def _httpx_proxy_url() -> str | None:
    """Proxy URL for marketplace HTTP requests (never used for Telegram)."""
    raw = os.environ.get("MARKETPLACE_PROXY")
    parsed = _parse_proxy(raw)
    if parsed is None:
        if raw and raw.strip():
            log.warning("MARKETPLACE_PROXY is not a valid proxy URL")
        return None
    server, username, password = parsed
    if not username:
        return server
    scheme, rest = server.split("://", 1)
    auth = quote(username, safe="")
    if password:
        auth += ":" + quote(password, safe="")
    return f"{scheme}://{auth}@{rest}"


def _playwright_proxy() -> dict | None:
    raw = os.environ.get("MARKETPLACE_PROXY")
    parsed = _parse_proxy(raw)
    if parsed is None:
        if raw and raw.strip():
            log.warning("MARKETPLACE_PROXY is not a valid proxy URL")
        return None
    server, username, password = parsed
    proxy = {"server": server}
    if username and server.startswith("socks"):
        log.warning(
            "Chromium does not support authenticated SOCKS5 proxies; "
            "use an HTTP(S) proxy for MARKETPLACE_PROXY"
        )
    if username:
        proxy["username"] = username
        proxy["password"] = password or ""
    return proxy


def _browser_headless() -> bool:
    """Headless is detectable; Docker runs a headed Chromium under Xvfb."""
    return _env_flag("PLAYWRIGHT_HEADLESS", True)


def _browser_timezone() -> str:
    return os.environ.get("BROWSER_TIMEZONE", "Europe/Moscow") or "Europe/Moscow"


async def _apply_windows_identity(context, page) -> None:
    """Make Chromium on Linux consistently present itself as Windows Chrome.

    A Windows User-Agent combined with Linux navigator.platform / UA-CH is a
    mismatch; this overrides all three layers via CDP. Only enabled with
    OZON_WINDOWS_COMPAT=1 (see DEPLOY_DOCKER.md).
    """
    try:
        ua = await page.evaluate("navigator.userAgent")
        m = re.search(r"(?:HeadlessChrome|Chrome)/([0-9.]+)", ua or "")
        version = m.group(1) if m else "0.0.0.0"
        major = version.split(".")[0]
        win_ua = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
        )
        cdp = await context.new_cdp_session(page)
        await cdp.send(
            "Emulation.setUserAgentOverride",
            {
                "userAgent": win_ua,
                "acceptLanguage": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
                "platform": "Win32",
                "userAgentMetadata": {
                    "brands": [
                        {"brand": "Not_A Brand", "version": "24"},
                        {"brand": "Chromium", "version": major},
                        {"brand": "Google Chrome", "version": major},
                    ],
                    "fullVersionList": [
                        {"brand": "Not_A Brand", "version": "24.0.0.0"},
                        {"brand": "Chromium", "version": version},
                        {"brand": "Google Chrome", "version": version},
                    ],
                    "platform": "Windows",
                    "platformVersion": "10.0.0",
                    "architecture": "x86",
                    "model": "",
                    "mobile": False,
                    "bitness": "64",
                    "wow64": False,
                },
            },
        )
        await context.add_init_script(
            "Object.defineProperty(Navigator.prototype, 'platform', "
            "{get: () => 'Win32'});"
        )
        log.debug("Ozon: Windows identity enabled (Chrome/%s)", major)
    except Exception as e:
        log.warning("Ozon: cannot enable Windows identity: %s", e)


# --- Allowed domains config ---
_ALLOWED_DOMAINS: set[str] | None = None


def _load_allowed_domains() -> set[str]:
    """Загружает список разрешённых доменов из JSON-конфига."""
    global _ALLOWED_DOMAINS
    if _ALLOWED_DOMAINS is not None:
        return _ALLOWED_DOMAINS

    config_path = Path(__file__).with_name("allowed_domains.json")
    if not config_path.exists():
        _ALLOWED_DOMAINS = set()
        return _ALLOWED_DOMAINS

    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        domains = data.get("allowed_domains", [])
        # Нормализуем: убираем www., приводим к нижнему регистру
        _ALLOWED_DOMAINS = {d.lower().replace("www.", "") for d in domains}
    except Exception:
        _ALLOWED_DOMAINS = set()

    return _ALLOWED_DOMAINS


def is_domain_allowed(url: str) -> bool:
    """Проверяет, что домен ссылки входит в белый список.
    Если список пуст — разрешаем всё (обратная совместимость)."""
    allowed = _load_allowed_domains()
    if not allowed:
        return True
    domain = urlparse(url).netloc.lower().replace("www.", "")
    return domain in allowed


def _is_valid_image_url(url: str) -> bool:
    try:
        p = urlparse(url)
        return p.scheme in ("http", "https") and bool(p.netloc)
    except Exception:
        return False


def _meta_content(soup: BeautifulSoup, **attrs) -> str | None:
    for tag in soup.find_all("meta"):
        ok = all((tag.get(k) or "").lower() == v.lower() for k, v in attrs.items())
        if ok and tag.get("content", "").strip():
            return tag["content"].strip()
    return None


def _abs(url: str, base: str) -> str:
    return urljoin(base, url)


async def _fetch_wb_api(nm_id: str) -> dict | None:
    """Получает данные товара WB через их API."""
    params = {**WB_API_PARAMS, "nm": nm_id}
    urls = [WB_API_URL, WB_API_URL_ALT, WB_API_URL_MOBILE]
    # Use additional headers that mimic browser requests
    api_headers = {
        **HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.wildberries.ru/",
        "Origin": "https://www.wildberries.ru",
        "X-Requested-With": "XMLHttpRequest",
    }
    for url in urls:
        try:
            async with httpx.AsyncClient(
                headers=api_headers,
                timeout=httpx.Timeout(10.0),
                proxy=_httpx_proxy_url(),
            ) as client:
                resp = await client.get(url, params=params)
                if resp.status_code in (403, 498):
                    log.debug("WB API %s returned %s", url, resp.status_code)
                    continue
                resp.raise_for_status()
                data = resp.json()
                products = data.get("data", {}).get("products", [])
                if products:
                    log.debug("WB API success from %s", url)
                    return products[0]
        except Exception as e:
            log.debug("WB API error for nm_id=%s url=%s: %s", nm_id, url, e)
    return None


async def _parse_yandex_market_jsonld(html_content: str, url: str) -> dict | None:
    """Парсит Яндекс Маркет через JSON-LD схему Product."""
    soup = BeautifulSoup(html_content, "html.parser")

    for script in soup.find_all("script", type="application/ld+json"):
        text = script.get_text()
        if '"@type":"Product"' not in text and '"@type": "Product"' not in text:
            continue
        try:
            data = json.loads(text)
        except Exception:
            continue

        # Title
        title = html.unescape(data.get("name", "")).strip() or None

        # Price from offers
        price = None
        price_regular = None
        offers = data.get("offers")
        if isinstance(offers, list) and offers:
            offers = offers[0]
        if isinstance(offers, dict):
            # Main price
            p = offers.get("price")
            if p:
                price = str(int(float(p)))
            # Check for highPrice/lowPrice or priceSpecification
            price_spec = offers.get("priceSpecification")
            if isinstance(price_spec, dict):
                hp = price_spec.get("highPrice") or price_spec.get("maxPrice")
                if hp and hp != p:
                    price_regular = str(int(float(hp)))

        # Image
        image = None
        img = data.get("image")
        if isinstance(img, list) and img:
            img = img[0]
        if isinstance(img, str) and _is_valid_image_url(img):
            image = img
        elif isinstance(img, dict):
            img_url = img.get("contentUrl") or img.get("url")
            if img_url and _is_valid_image_url(img_url):
                image = img_url

        if not image:
            og_image = _meta_content(soup, property="og:image") or _meta_content(soup, name="og:image")
            if og_image and _is_valid_image_url(_abs(og_image, url)):
                image = _abs(og_image, url)

        return {
            "title": title,
            "price": f"{price} ({price_regular})" if price and price_regular else (price or price_regular),
            "image": image,
            "link": url,
            "domain": "market.yandex.ru",
        }

    return None


async def fetch_page(url: str) -> dict:
    """Возвращает dict: title, description, image, link."""
    if not is_domain_allowed(url):
        allowed = _load_allowed_domains()
        if allowed:
            domains_str = ", ".join(sorted(allowed))
            raise ConnectionError(
                f"Домен не в списке разрешённых: {urlparse(url).netloc}\n"
                f"Разрешены: {domains_str}"
            )
        raise ConnectionError(f"Домен не в списке разрешённых: {urlparse(url).netloc}")

    domain = urlparse(url).netloc.lower().replace("www.", "")
    headers = OZON_HEADERS if "ozon.ru" in domain else HEADERS

    # WB: try API first, then CDP (Edge on Windows, Chromium on Linux)
    if "wildberries.ru" in domain:
            m = re.search(r"/catalog/(\d+)", url)
            if m:
                wb_data = await _fetch_wb_api(m.group(1))
                if wb_data:
                    result = {"title": None, "description": None, "image": None, "link": url}
                    result["title"] = wb_data.get("name")
                    # WB API returns salePriceU (with card) and priceU (without card)
                    sale_price = wb_data.get("salePriceU")
                    price = wb_data.get("priceU")
                    if sale_price and price:
                        sale_price_rub = sale_price / 100
                        price_rub = price / 100
                        result["price"] = f"{sale_price_rub:.0f} ({price_rub:.0f})"
                        result["description"] = f"Цена: {sale_price_rub:.0f} ₽ ({price_rub:.0f} ₽)"
                    elif sale_price:
                        price_rub = sale_price / 100
                        result["price"] = f"{price_rub:.0f}"
                        result["description"] = f"Цена: {price_rub:.0f} ₽"
                    if wb_data.get("images"):
                        result["image"] = wb_data["images"][0]
                    elif wb_data.get("image"):
                        result["image"] = wb_data["image"]
                    result["domain"] = domain
                    return result

            # Fallback 1: Fast HTML parsing (no Playwright, much faster)
            log.debug("WB API failed, trying fast HTML parsing for %s", url)
            html_result = await _parse_wb_html_fast(url)
            if html_result and html_result.get("title"):
                return html_result

            # Fallback 2: CDP (Edge on Windows, Chromium on Linux ARM64)
            log.debug("WB HTML parsing failed, trying CDP for %s", url)
            cdp_result = await _parse_wb_cdp(url)
            if cdp_result and cdp_result.get("title"):
                if cdp_result.get("price"):
                    cdp_result["description"] = f"Цена: {cdp_result['price']} ₽"
                return cdp_result
            # CDP failed (likely challenge/antibot)
            raise ConnectionError("Wildberries: защита от ботов (challenge/antibot). Нужен residential IP или официальный API.")

    # Ozon: read the browser-rendered product page (direct HTTP is blocked)
    if "ozon.ru" in domain:
        log.debug("Trying browser-rendered page for Ozon: %s", url)
        # Pass URL directly to CDP - it handles short URLs by navigating in browser
        cdp_result = await _parse_ozon_cdp(url)
        if cdp_result and cdp_result.get("title"):
            cdp_result["description"] = f"Цена: {cdp_result['price']} ₽" if cdp_result.get("price") else None
            return cdp_result
        # Browser failed (blocked/captcha) - no direct HTTP fallback for Ozon
        raise ConnectionError(
            "Ozon: не удалось открыть карточку (капча/защита от ботов или товар недоступен). "
            "Нужен residential IP или официальный API."
        )

    # AliExpress: basic HTTP (og:tags) — skip Playwright due to captcha
    if "aliexpress.ru" in domain or "ali.click" in domain:
        # Fall through to default HTTP parsing for og:title/og:image
        pass

    # Default HTTP parsing for other domains (Yandex Market, AliExpress, etc.)
    try:
        # Use minimal headers for Yandex Market to get full HTML with JSON-LD
        if "market.yandex.ru" in domain:
            request_headers = {"User-Agent": HEADERS["User-Agent"]}
        else:
            request_headers = headers
        async with httpx.AsyncClient(
            headers=request_headers,
            follow_redirects=True,
            timeout=httpx.Timeout(15.0),
            proxy=_httpx_proxy_url(),
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "")
            text = ""
            if "html" in ctype or "xml" in ctype or not ctype:
                text = resp.text
    except (httpx.HTTPError, socket.timeout) as e:
        raise ConnectionError(f"Не удалось загрузить страницу: {e}") from e

    if not text.strip():
        return {"title": None, "description": None, "image": None, "link": url, "domain": domain}

    # Yandex Market: try JSON-LD first (after we have the HTML)
    if "market.yandex.ru" in domain:
        log.debug("Trying JSON-LD for Yandex Market: %s", url)
        ym_result = await _parse_yandex_market_jsonld(text, url)
        if ym_result and ym_result.get("title"):
            return ym_result

    soup = BeautifulSoup(text, "html.parser")

    # --- Open Graph ---
    og_title = _meta_content(soup, property="og:title") or _meta_content(soup, name="og:title")
    og_desc = (
        _meta_content(soup, property="og:description")
        or _meta_content(soup, name="description")
        or _meta_content(soup, property="twitter:description")
    )
    og_image = (
        _meta_content(soup, property="og:image")
        or _meta_content(soup, name="og:image")
        or _meta_content(soup, name="twitter:image")
        or _meta_content(soup, property="twitter:image")
    )

    # --- <title> как фолбэк ---
    html_title = soup.title.get_text(strip=True) if soup.title else None

    result = {
        "title": html.unescape(og_title or html_title or "") or None,
        "description": html.unescape(og_desc or "") or None,
        "image": None,
        "link": url,
        "domain": domain,
    }

    # --- картинка: og:image, иначе первый <img> с приличным src ---
    image = None
    if og_image and _is_valid_image_url(_abs(og_image, url)):
        image = _abs(og_image, url)
    else:
        for img in soup.find_all("img"):
            src = img.get("src") or img.get("data-src") or img.get("data-original")
            if src and _is_valid_image_url(_abs(src, url)):
                candidate = _abs(src, url)
                if not re.search(r"(sprite|pixel|blank|logo-?small|favicon)", candidate, re.I):
                    image = candidate
                    break

    result["image"] = image
    return result


def extract_url(text: str) -> str | None:
    """Достаёт первую ссылку из текста сообщения."""
    if not text:
        return None
    m = URL_RE.search(text)
    if not m:
        # Fallback: try to find any http/https URL more broadly
        m = re.search(r"https?://[^\s\"'>)]+", text, re.IGNORECASE)
    if not m:
        return None
    url = m.group(0).rstrip(").,!'\"»")
    return url


async def download_image(image_url: str, max_bytes: int = 5_000_000) -> bytes | None:
    """Скачивает картинку или читает локальный файл, возвращает bytes или None."""
    try:
        # Check if it's a local file path
        if not image_url.startswith(("http://", "https://")):
            path = Path(image_url)
            if path.exists() and path.is_file():
                async with aiofiles.open(path, "rb") as f:
                    data = await f.read(max_bytes)
                    return data if data else None
        
        # Otherwise download via HTTP
        async with httpx.AsyncClient(
            headers=HEADERS,
            follow_redirects=True,
            timeout=httpx.Timeout(15.0),
            proxy=_httpx_proxy_url() if _env_flag("PROXY_IMAGES", False) else None,
        ) as c:
            r = await c.get(image_url)
            r.raise_for_status()
            ctype = r.headers.get("content-type", "")
            if not ctype.startswith("image/") and not image_url.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
                return None
            data = r.content[:max_bytes]
            return data if data else None
    except Exception:
        return None


# --- Playwright parsing (for anti-bot sites: WB, Ozon) ---

async def _fetch_with_playwright(url: str, wait_selector: str | None = None, wait_timeout: int = 90000) -> str | None:
    """Загружает страницу через Playwright (Chromium), возвращает HTML."""
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        log.warning("Playwright not installed, skipping browser fetch")
        return None

    try:
        async with async_playwright() as p:
            # headless: configurable via env PLAYWRIGHT_HEADLESS (default true for servers)
            headless = os.environ.get("PLAYWRIGHT_HEADLESS", "true").lower() == "true"
            browser = await p.chromium.launch(
                headless=headless,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                    "--disable-web-security",
                    "--disable-features=IsolateOrigins,site-per-process",
                ]
            )
            context_kwargs = {
                "locale": "ru-RU",
                "viewport": {"width": 1280, "height": 720},
                "java_script_enabled": True,
                "bypass_csp": True,
                "timezone_id": _browser_timezone(),
            }
            proxy = _playwright_proxy()
            if proxy:
                context_kwargs["proxy"] = proxy
            context = await browser.new_context(
                user_agent=HEADERS["User-Agent"],
                **context_kwargs,
            )
            await context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")

            page = await context.new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=wait_timeout)

            if wait_selector:
                try:
                    await page.wait_for_selector(wait_selector, timeout=wait_timeout)
                except Exception:
                    pass
            else:
                # Try to wait for network to settle, but don't block forever
                try:
                    await page.wait_for_load_state("networkidle", timeout=5000)
                except Exception:
                    pass

            # Small buffer for final rendering
            await page.wait_for_timeout(2000)

            html_content = await page.content()
            print(f"DEBUG: Got HTML length: {len(html_content)}")
            await browser.close()
            return html_content
    except Exception as e:
        log.debug("Playwright fetch failed for %s: %s", url, e)
        import traceback
        traceback.print_exc()
        return None

async def _parse_wb_playwright(url: str) -> dict | None:
    """Парсит WB через Playwright (обходит 403/498)."""
    # Wait for price elements to appear (wallet price or regular price)
    html_content = await _fetch_with_playwright(
        url,
        wait_selector="span[class*='productLinePriceWallet'], span[class*='productLinePriceNow'], [data-auto='price']",
        wait_timeout=15000
    )
    if not html_content:
        return None

    soup = BeautifulSoup(html_content, "html.parser")

    # Title: WB uses dynamic class names like productImtName--QcvL_
    title = None
    for sel in ["span[class*='productImtName']", "h1[class*='title']", "h1"]:
        el = soup.select_one(sel)
        if el and el.get_text(strip=True):
            title = html.unescape(el.get_text(strip=True))
            break

    # Price: try to get both wallet price (with card) and regular price (without card)
    price = None
    sale_price = None
    regular_price = None
    
    # Wallet price (with card) - usually the main price shown
    for sel in ["span[class*='productLinePriceWallet']", "[class*='price'] [class*='current']", "[data-auto='price']"]:
        el = soup.select_one(sel)
        if el:
            price_text = el.get_text(strip=True)
            import re
            m = re.search(r"([\d\s]+)", price_text.replace("\u00a0", "").replace(" ", ""))
            if m:
                sale_price = m.group(1).replace(" ", "")
                break
    
    # Regular price (without card) - NOT the crossed-out old price, but the second price
    # Try specific WB selectors for "price without card"
    for sel in [
        "span[class*='productLinePriceNow']",  # NOW price (without card)
        "span[class*='productLinePriceDefault']",  # default/regular price
        "span[class*='price-block__price']:not([class*='Wallet'])",  # non-wallet price
        "[class*='price-block'] span:not([class*='Wallet']):not([class*='Old'])",  # generic
    ]:
        el = soup.select_one(sel)
        if el:
            price_text = el.get_text(strip=True)
            import re
            m = re.search(r"([\d\s]+)", price_text.replace("\u00a0", "").replace(" ", ""))
            if m:
                regular_price = m.group(1).replace(" ", "")
                # Sanity check: regular price should be >= sale price
                if sale_price and int(regular_price) >= int(sale_price):
                    break
                regular_price = None
    
    # Fallback: old price (crossed out) - but validate it's reasonable
    if not regular_price:
        for sel in ["span[class*='productLinePriceOld']", "[class*='price'] [class*='old']", "span[class*='old-price']", "[class*='price-old']"]:
            el = soup.select_one(sel)
            if el:
                price_text = el.get_text(strip=True)
                import re
                m = re.search(r"([\d\s]+)", price_text.replace("\u00a0", "").replace(" ", ""))
                if m:
                    candidate = m.group(1).replace(" ", "")
                    # Only use if it's >= sale price and not absurdly high (like 18500 for a 668 item)
                    if sale_price and int(candidate) >= int(sale_price) and int(candidate) <= int(sale_price) * 3:
                        regular_price = candidate
                    break
    
    # Format price: "sale (regular)" if both found, otherwise just sale
    if sale_price and regular_price:
        price = f"{sale_price} ({regular_price})"
    elif sale_price:
        price = sale_price
    elif regular_price:
        price = regular_price

    # Image: WB serves from basket-XX.wbbasket.ru
    image = None
    og_image = _meta_content(soup, property="og:image") or _meta_content(soup, name="og:image")
    if og_image and _is_valid_image_url(_abs(og_image, url)):
        image = _abs(og_image, url)
    else:
        for sel in ["img[src*='basket-'][src*='wbbasket'][src*='images']", "img[src*='images'][src*='webp']"]:
            img = soup.select_one(sel)
            if img:
                src = img.get("src") or img.get("data-src")
                if src and _is_valid_image_url(_abs(src, url)):
                    image = _abs(src, url)
                    break

    # Fix WB thumbnail URL to get full-size image
        # WB uses /c246x328/ in path for thumbnails, replace with /orig/
        # Don't replace /big/ as it may be the best available for some products
        if image:
            import re
            image = re.sub(r'/c\d+x\d+/', '/orig/', image)

    return {"title": title, "price": price, "image": image, "link": url, "domain": "wildberries.ru"}

async def _parse_ozon_playwright(url: str) -> dict | None:
    """Парсит Ozon через Playwright (обходит 403/anti-bot)."""
    html_content = await _fetch_with_playwright(
        url,
        wait_selector="h1[data-auto='product-title'], h1[class*='heading'], h1",
        wait_timeout=15000
    )
    if not html_content:
        return None

    soup = BeautifulSoup(html_content, "html.parser")

    # Check for VPN/challenge page
    if ("выключите vpn" in html_content.lower() or "подозритель" in html_content.lower() 
        or "captcha" in html_content.lower() or "похоже, нет соединения" in html_content.lower()):
        log.debug("Ozon challenge/VPN block detected")
        return None

    # Title
    title = None
    for sel in ["h1[data-auto='product-title']", "h1[class*='heading']", "h1"]:
        el = soup.select_one(sel)
        if el and el.get_text(strip=True):
            title = html.unescape(el.get_text(strip=True))
            break

    # Price
    price = None
    for sel in ["[data-auto='price-value']", "[class*='price'] [class*='current']", "[class*='price'] span:first-child"]:
        el = soup.select_one(sel)
        if el:
            price_text = el.get_text(strip=True)
            import re
            m = re.search(r"([\d\s]+)", price_text.replace("\u00a0", "").replace(" ", ""))
            if m:
                price = m.group(1).replace(" ", "")
                break

    # Image
    image = None
    og_image = _meta_content(soup, property="og:image") or _meta_content(soup, name="og:image")
    if og_image and _is_valid_image_url(_abs(og_image, url)):
        image = _abs(og_image, url)
    else:
        for sel in ["[data-auto='product-gallery'] img", "[class*='gallery'] img", "img[src*='ozon']"]:
            img = soup.select_one(sel)
            if img:
                src = img.get("src") or img.get("data-src")
                if src and _is_valid_image_url(_abs(src, url)):
                    image = _abs(src, url)
                    break

    return {"title": title, "price": price, "image": image, "link": url, "domain": "ozon.ru"}


def _digits_only(value) -> str | None:
    if value is None:
        return None
    digits = re.sub(r"[^\d]", "", str(value))
    return digits or None


def _is_ozon_product_url(url: str) -> bool:
    """На карточку товара Ozon указывает путь /product/...; /search/ и /category/ — уже редирект."""
    return "/product/" in urlparse(url).path


def _parse_ozon_html(html_content: str, url: str) -> dict | None:
    """Достаёт данные товара из отрендеренной страницы Ozon.

    Старый внутренний API `composer-api.bx/page/json/v2` теперь отвечает 403
    со ссылкой на капчу, даже когда сама карточка товара открывается. Нужные
    поля (название, цена, картинка) при этом лежат в JSON-LD и в атрибутах
    `data-state` у `state-webPrice-*`, поэтому читаем их прямо из DOM.
    """
    soup = BeautifulSoup(html_content, "html.parser")
    title = None
    image = None
    jsonld_price = None

    for script in soup.find_all("script", type="application/ld+json"):
        text = script.get_text()
        if '"Product"' not in text:
            continue
        try:
            data = json.loads(text)
        except Exception:
            continue
        if not isinstance(data, dict) or data.get("@type") != "Product":
            continue
        title = data.get("name") or title
        img = data.get("image")
        if isinstance(img, list):
            img = img[0] if img else None
        if isinstance(img, dict):
            img = img.get("contentUrl") or img.get("url")
        if isinstance(img, str) and _is_valid_image_url(img):
            image = img
        offers = data.get("offers")
        if isinstance(offers, list):
            offers = offers[0] if offers else None
        if isinstance(offers, dict):
            jsonld_price = offers.get("price") or offers.get("lowPrice")
        if title:
            break

    if not title:
        h1 = soup.select_one("h1")
        if h1:
            title = html.unescape(h1.get_text(" ", strip=True))
    if not title:
        title = _meta_content(soup, property="og:title")
    if not title:
        title_tag = soup.find("title")
        if title_tag:
            title = html.unescape(title_tag.get_text(strip=True))

    if not image:
        og_image = _meta_content(soup, property="og:image") or _meta_content(soup, name="og:image")
        if og_image and _is_valid_image_url(_abs(og_image, url)):
            image = _abs(og_image, url)
    if image:
        image = re.sub(r"/c\d+/", "/", image)

    price = None
    for el in soup.select("[id^='state-webPrice']"):
        raw = el.get("data-state")
        if not raw:
            continue
        try:
            state = json.loads(html.unescape(raw))
        except Exception:
            continue
        if not isinstance(state, dict):
            continue
        parts = []
        for key in ("cardPrice", "price", "originalPrice"):
            cleaned = _digits_only(state.get(key))
            if cleaned and cleaned not in parts:
                parts.append(cleaned)
        if parts:
            price = f"{parts[0]} ({parts[1]})" if len(parts) >= 2 else parts[0]
            break
    if not price:
        price = _digits_only(jsonld_price)

    if not (title or price or image):
        return None
    return {"title": title, "price": price, "image": image, "link": url, "domain": "ozon.ru"}


async def _wait_ozon_ready(page, product_page: bool, timeout_s: int = 40) -> bool:
    title = ""
    for _ in range(timeout_s):
        try:
            title = await page.title()
            if "Captcha" in title:
                log.warning("Ozon: captcha page: %r", title)
                return False
            challenge = any(
                marker in title
                for marker in ("нет соединения", "Antibot", "Доступ ограничен", "Доступ запрещен")
            )
            if not challenge:
                if product_page:
                    ready = await page.evaluate(
                        "document.querySelectorAll(\"[data-widget='webPrice'], "
                        "[id^='state-webPrice'], h1\").length"
                    )
                else:
                    ready = await page.evaluate(
                        "document.querySelectorAll('[id^=\"state-\"]').length"
                    )
                if ready:
                    return True
        except Exception:
            pass
        await page.wait_for_timeout(1000)
    log.warning("Ozon: страница не готова (product=%s, title=%r)", product_page, title)
    return False


async def _read_ozon_product(page, url: str) -> dict | None:
    await page.goto("https://www.ozon.ru", wait_until="domcontentloaded", timeout=30000)
    if not await _wait_ozon_ready(page, product_page=False):
        return None
    await page.wait_for_timeout(1000)
    await page.goto(url, wait_until="domcontentloaded", timeout=30000)
    if not _is_ozon_product_url(page.url):
        log.warning("Ozon: карточка недоступна, редирект на %s", page.url)
        raise ConnectionError(
            "Ozon: товар недоступен или закончился (редирект на поиск/категорию)."
        )
    if not await _wait_ozon_ready(page, product_page=True):
        return None
    await page.wait_for_timeout(1000)
    html_content = await page.content()
    result = _parse_ozon_html(html_content, url)
    if result:
        log.debug(
            "Ozon: parsed title=%r price=%r",
            result.get("title"),
            result.get("price"),
        )
    else:
        log.warning("Ozon: страница открылась, но данные товара не найдены (%s)", page.url)
    return result


async def _parse_ozon_cdp(url: str) -> dict | None:
    """Парсит Ozon через Playwright CDP и отрендеренную страницу товара."""
    # First check if playwright is available
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        log.warning("Playwright not installed, skipping CDP fetch")
        return None

    import platform
    
    # Playwright's bundled Chromium works on any non-Windows host
    # (Linux x86_64 in Docker/VPS included). Only Windows uses Edge CDP.
    is_windows = platform.system() == "Windows"
    
    try:
        if not is_windows:
            # Linux/macOS: use Playwright's bundled Chromium with CDP
            result = await _parse_ozon_linux_cdp(url)
            return result
        else:
            # Windows: use Edge as before
            result = await _parse_ozon_windows_cdp(url)
            return result
    except ConnectionError:
        raise
    except Exception as e:
        log.debug("Ozon CDP fetch failed for %s: %s", url, e)
        import traceback
        traceback.print_exc()
        return None


async def _parse_ozon_linux_cdp(url: str) -> dict | None:
    """Парсит Ozon на Linux (Docker/VPS/HAOS) через Playwright Chromium CDP."""
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = None
        context = None
        try:
            launch_kwargs = {
                "headless": _browser_headless(),
                "args": [
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--mute-audio",
                ],
            }
            proxy = _playwright_proxy()
            if proxy:
                launch_kwargs["proxy"] = proxy
            context_kwargs = {
                "locale": "ru-RU",
                "timezone_id": _browser_timezone(),
                "viewport": {"width": 1280, "height": 800},
            }

            # Keep cookies/challenge state between requests when a volume is mounted.
            profile_root = os.environ.get("BROWSER_PROFILE_DIR", "").strip()
            if profile_root:
                profile_dir = os.path.join(profile_root, "ozon")
                os.makedirs(profile_dir, exist_ok=True)
                context = await p.chromium.launch_persistent_context(
                    user_data_dir=profile_dir, **launch_kwargs, **context_kwargs
                )
                log.debug("Ozon: persistent profile %s", profile_dir)
            else:
                browser = await p.chromium.launch(**launch_kwargs)
                context = await browser.new_context(**context_kwargs)

            page = context.pages[0] if context.pages else await context.new_page()

            if _env_flag("OZON_WINDOWS_COMPAT", False):
                await _apply_windows_identity(context, page)

            if _env_flag("BLOCK_HEAVY_RESOURCES", True):
                async def _skip_heavy(route):
                    try:
                        if route.request.resource_type in ("media", "font"):
                            await route.abort()
                        else:
                            await route.continue_()
                    except Exception:
                        pass

                await context.route("**/*", _skip_heavy)

            return await _read_ozon_product(page, url)
        except ConnectionError:
            raise
        except Exception as e:
            log.debug("Ozon CDP fetch failed for %s: %s", url, e)
            import traceback
            traceback.print_exc()
            return None
        finally:
            if context is not None:
                try:
                    await context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass



async def _parse_wb_cdp(url: str) -> dict | None:
    """Парсит WB через CDP + браузер (обходит антибот)."""
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        log.warning("Playwright not installed, skipping CDP fetch")
        return None

    import asyncio
    import platform
    import re

    # Playwright's bundled Chromium works on any non-Windows host.
    is_windows = platform.system() == "Windows"

    # Edge process for Windows (needs cleanup in finally)
    edge_proc = None

    try:
        if not is_windows:
            # Linux/macOS: use Playwright's bundled Chromium with CDP
            result = await _parse_wb_linux_cdp(url)
            return result
        else:
            # Windows: use Edge as before
            result = await _parse_wb_windows_cdp(url)
            return result
    except Exception as e:
        log.debug("WB CDP fetch failed for %s: %s", url, e)
        import traceback
        traceback.print_exc()
        return None
    finally:
        # Cleanup Edge process on Windows
        if edge_proc is not None:
            try:
                edge_proc.terminate()
            except Exception:
                pass


async def _parse_wb_linux_cdp(url: str) -> dict | None:
    """Парсит WB на Linux (Docker/VPS/HAOS) через Playwright Chromium CDP."""
    from playwright.async_api import async_playwright
    from bs4 import BeautifulSoup
    import html

    async with async_playwright() as p:
        browser = None
        context = None
        try:
            launch_kwargs = {
                "headless": _browser_headless(),
                "args": [
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--mute-audio",
                ],
            }
            proxy = _playwright_proxy()
            if proxy:
                launch_kwargs["proxy"] = proxy
            browser = await p.chromium.launch(**launch_kwargs)
            context = await browser.new_context(
                locale="ru-RU",
                timezone_id=_browser_timezone(),
                viewport={"width": 1280, "height": 800},
            )

            page = context.pages[0] if context.pages else await context.new_page()

            # Go directly to product page - challenge happens there anyway
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            
            # First, wait for challenge to pass (up to 30s)
            # Check for actual challenge PAGE (title/overlay), not just scripts in DOM
            challenge_passed = False
            for i in range(30):
                try:
                    title = await page.title()
                    
                    # Check for challenge interstitial page indicators
                    challenge_page = False
                    if "Доступ ограничен" in title or "Доступ запрещен" in title or "Challenge" in title:
                        challenge_page = True
                    else:
                        # Check for visible challenge overlay/iframe
                        try:
                            overlay = await page.query_selector('[class*="challenge-overlay"], [class*="antibot-overlay"], iframe[src*="antibot"], iframe[src*="challenge"]')
                            if overlay:
                                is_visible = await overlay.is_visible()
                                if is_visible:
                                    challenge_page = True
                        except Exception:
                            pass
                    
                    if challenge_page:
                        print(f"DEBUG WB: Challenge page at attempt {i+1}")
                    else:
                        print(f"DEBUG WB: Challenge passed at attempt {i+1}")
                        challenge_passed = True
                        break
                        
                    await page.wait_for_timeout(1000)
                except Exception:
                    await page.wait_for_timeout(1000)
            else:
                print("DEBUG WB: Challenge timeout, continuing anyway")
                challenge_passed = True  # Continue anyway

            # WB on ARM/Pi can render the product after 10+ seconds; wait longer.
            m = re.search(r"/catalog/(\d+)", url)
            product_id = m.group(1) if m else None
            for i in range(40):
                try:
                    title = await page.title()
                    ready = await page.evaluate('document.querySelectorAll("[class*=\"productTitle\"], h1[class*=\"title\"], h1, [data-testid=\"product-price\"], [class*=\"price\"] [class*=\"current\"], [class*=\"productLinePriceWallet\"], [class*=\"productLinePriceNow\"], [data-auto=\"price\"], [data-testid=\"product-price-wallet\"], [data-testid=\"product-price-final\"]").length')
                    body_ready = False
                    if product_id:
                        body_ready = await page.evaluate(
                            "(pid) => (document.body ? document.body.innerText : '').includes(pid)",
                            product_id,
                        )
                    if ready or body_ready or (product_id and product_id in title):
                        print(f"DEBUG WB: Product elements ready at attempt {i+1}")
                        break
                except Exception:
                    pass
                await page.wait_for_timeout(1000)
            else:
                print("DEBUG WB: Product elements timeout, continuing anyway")

            await page.wait_for_timeout(500)

            html_content = await page.content()
            print(f"DEBUG WB: Got HTML length: {len(html_content)}")

            return _parse_wb_html(html_content, url)

        except Exception as e:
            log.debug("WB CDP fetch failed for %s: %s", url, e)
            import traceback
            traceback.print_exc()
            return None
        finally:
            if context is not None:
                try:
                    await context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass


async def _parse_wb_windows_cdp(url: str) -> dict | None:
    import asyncio
    """Парсит WB на Windows через Edge CDP."""
    import os
    import tempfile, socket, subprocess
    from playwright.async_api import async_playwright
    from bs4 import BeautifulSoup
    import html

    edge_paths = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    edge_path = None
    for p in edge_paths:
        if os.path.exists(p):
            edge_path = p
            break
    if not edge_path:
        log.debug("Edge not found, skipping CDP fetch")
        return None

    def free_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    cdp_port = free_port()
    edge_proc = subprocess.Popen([
        edge_path,
        f"--remote-debugging-port={cdp_port}",
        f"--user-data-dir={tempfile.mkdtemp(prefix='wb-edge-')}",
        "--no-first-run",
        "--no-default-browser-check",
        "about:blank",
    ])

    try:
        await asyncio.sleep(3)
        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
            context = browser.contexts[0]
            page = await context.new_page()

            # Go directly to product page - challenge happens there anyway
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            
            # First, wait for challenge to pass (up to 30s)
            # Check for actual challenge PAGE (title/overlay), not just scripts in DOM
            challenge_passed = False
            for i in range(30):
                try:
                    title = await page.title()
                    
                    # Check for challenge interstitial page indicators
                    challenge_page = False
                    if "Доступ ограничен" in title or "Доступ запрещен" in title or "Challenge" in title:
                        challenge_page = True
                    else:
                        # Check for visible challenge overlay/iframe
                        try:
                            overlay = await page.query_selector('[class*="challenge-overlay"], [class*="antibot-overlay"], iframe[src*="antibot"], iframe[src*="challenge"]')
                            if overlay:
                                is_visible = await overlay.is_visible()
                                if is_visible:
                                    challenge_page = True
                        except Exception:
                            pass
                    
                    if challenge_page:
                        print(f"DEBUG WB: Challenge page at attempt {i+1}")
                    else:
                        print(f"DEBUG WB: Challenge passed at attempt {i+1}")
                        challenge_passed = True
                        break
                        
                    await page.wait_for_timeout(1000)
                except Exception:
                    await page.wait_for_timeout(1000)
            else:
                print("DEBUG WB: Challenge timeout, continuing anyway")
                challenge_passed = True  # Continue anyway

            # WB on ARM/Pi can render the product after 10+ seconds; wait longer.
            m = re.search(r"/catalog/(\d+)", url)
            product_id = m.group(1) if m else None
            for i in range(40):
                try:
                    title = await page.title()
                    ready = await page.evaluate('document.querySelectorAll("[class*=\"productTitle\"], h1[class*=\"title\"], h1, [data-testid=\"product-price\"], [class*=\"price\"] [class*=\"current\"], [class*=\"productLinePriceWallet\"], [class*=\"productLinePriceNow\"], [data-auto=\"price\"], [data-testid=\"product-price-wallet\"], [data-testid=\"product-price-final\"]").length')
                    body_ready = False
                    if product_id:
                        body_ready = await page.evaluate(
                            "(pid) => (document.body ? document.body.innerText : '').includes(pid)",
                            product_id,
                        )
                    if ready or body_ready or (product_id and product_id in title):
                        print(f"DEBUG WB: Product elements ready at attempt {i+1}")
                        break
                except Exception:
                    pass
                await page.wait_for_timeout(1000)
            else:
                print("DEBUG WB: Product elements timeout, continuing anyway")

            await page.wait_for_timeout(500)

            html_content = await page.content()
            print(f"DEBUG WB: Got HTML length: {len(html_content)}")
            await browser.close()

            return _parse_wb_html(html_content, url)

    except Exception as e:
        log.debug("WB CDP fetch failed for %s: %s", url, e)
        import traceback
        traceback.print_exc()
        return None
    finally:
        try:
            edge_proc.terminate()
        except Exception:
            pass


def _parse_wb_html(html_content: str, url: str) -> dict | None:
    """Parse WB HTML content (shared logic for both platforms)."""
    from bs4 import BeautifulSoup
    import html
    import re

    soup = BeautifulSoup(html_content, "html.parser")

    # Title: WB uses dynamic class names like productTitle--ktP8Z
    title = None
    for sel in ["[class*='productTitle']", "h1[class*='title']", "h1", "h2[class*='productTitle']"]:
        el = soup.select_one(sel)
        if el and el.get_text(strip=True):
            title = html.unescape(el.get_text(strip=True))
            break

    # Price: try to get both wallet price (with card) and regular price (without card)
    price = None
    sale_price = None
    regular_price = None

    # Wallet price (with card) - new WB uses data-testid
    for sel in [
        "[data-testid='product-price-wallet']",  # new WB wallet price button
        "[data-testid='product-price']",  # generic product price
        "span[class*='productLinePriceWallet']",  # old selector fallback
        "[class*='price'] [class*='current']",
        "[data-auto='price']",
    ]:
        el = soup.select_one(sel)
        if el:
            price_text = el.get_text(strip=True)
            m = re.search(r"([\d\s]+)", price_text.replace(" ", "").replace(" ", ""))
            if m:
                sale_price = m.group(1).replace(" ", "")
                break

    # Regular price (without card) - NOT the crossed-out old price, but the second price
    # New WB uses data-testid="product-price-final" for the final price
    for sel in [
        "[data-testid='product-price-final']",  # new WB final price (without card)
        "span[class*='productLinePriceNow']",  # old NOW price (without card)
        "span[class*='productLinePriceDefault']",  # old default/regular price
        "span[class*='price-block__price']:not([class*='Wallet'])",  # old non-wallet price
        "[class*='price-block'] span:not([class*='Wallet']):not([class*='Old'])",  # old generic
    ]:
        el = soup.select_one(sel)
        if el:
            price_text = el.get_text(strip=True)
            m = re.search(r"([\d\s]+)", price_text.replace(" ", "").replace(" ", ""))
            if m:
                regular_price = m.group(1).replace(" ", "")
                # Sanity check: regular price should be >= sale price
                if sale_price and int(regular_price) >= int(sale_price):
                    break
                regular_price = None

    # Fallback: old price (crossed out) - but validate it's reasonable
    if not regular_price:
        for sel in ["span[class*='productLinePriceOld']", "[class*='price'] [class*='old']", "span[class*='old-price']", "[class*='price-old']"]:
            el = soup.select_one(sel)
            if el:
                price_text = el.get_text(strip=True)
                m = re.search(r"([\d\s]+)", price_text.replace(" ", "").replace(" ", ""))
                if m:
                    candidate = m.group(1).replace(" ", "")
                    # Only use if it's >= sale price and not absurdly high (like 18500 for a 668 item)
                    if sale_price and int(candidate) >= int(sale_price) and int(candidate) <= int(sale_price) * 3:
                        regular_price = candidate
                    break

    # Format price: "sale (regular)" if both found, otherwise just sale
    if sale_price and regular_price:
        price = f"{sale_price} ({regular_price})"
    elif sale_price:
        price = sale_price
    elif regular_price:
        price = regular_price

    # Image: WB serves from basket-XX.wbbasket.ru
    image = None
    og_image = _meta_content(soup, property="og:image") or _meta_content(soup, name="og:image")
    if og_image and _is_valid_image_url(_abs(og_image, url)):
        image = _abs(og_image, url)
    else:
        # Also try to find images/big URLs directly
        for sel in ["img[src*='images/big']", "img[src*='basket-'][src*='wbbasket'][src*='images']", "img[src*='images'][src*='webp']"]:
            img = soup.select_one(sel)
            if img:
                src = img.get("src") or img.get("data-src") or img.get("data-src-pb")
                if src and _is_valid_image_url(_abs(src, url)):
                    image = _abs(src, url)
                    break

    # Fix WB thumbnail URL to get full-size image
    # WB uses /c246x328/ in path for thumbnails, replace with /orig/
    # Don't replace /big/ as it may be the best available for some products
    if image:
        image = re.sub(r'/c\d+x\d+/', '/orig/', image)

    return {"title": title, "price": price, "image": image, "link": url, "domain": "wildberries.ru"}


async def _parse_wb_html_fast(url: str) -> dict | None:
    """Быстрый парсинг WB через HTTP + BeautifulSoup (без Playwright)."""
    try:
        async with httpx.AsyncClient(
            headers=HEADERS,
            follow_redirects=True,
            timeout=httpx.Timeout(15.0),
            proxy=_httpx_proxy_url(),
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            html_content = resp.text
    except Exception as e:
            log.debug("WB fast HTML fetch failed for %s: %s", url, e)
            return None

    return _parse_wb_html(html_content, url)


async def _parse_ozon_windows_cdp(url: str) -> dict | None:
    """Парсит Ozon на Windows через Edge CDP."""
    import asyncio
    import os
    import tempfile, socket, subprocess
    from playwright.async_api import async_playwright
    
    edge_paths = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    edge_path = None
    for p in edge_paths:
        if os.path.exists(p):
            edge_path = p
            break
    if not edge_path:
        log.debug("Edge not found, skipping CDP fetch")
        return None

    def free_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    cdp_port = free_port()
    edge_proc = subprocess.Popen([
        edge_path,
        f"--remote-debugging-port={cdp_port}",
        f"--user-data-dir={tempfile.mkdtemp(prefix='ozon-edge-')}",
        "--no-first-run",
        "--no-default-browser-check",
        "about:blank",
    ])

    try:
        await asyncio.sleep(3)
        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
            context = browser.contexts[0]
            page = await context.new_page()

            return await _read_ozon_product(page, url)
    except ConnectionError:
        raise
    except Exception as e:
        log.debug("Ozon CDP fetch failed for %s: %s", url, e)
        import traceback
        traceback.print_exc()
        return None
    finally:
        try:
            edge_proc.terminate()
        except Exception:
            pass
