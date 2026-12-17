"""Локальная проверка парсеров по тестовым ссылкам.

Запуск:
    python check_links.py
    python check_links.py https://ozon.ru/t/rhdSNFM

Скрипт не запускает Telegram-бота и ничего не публикует в канал — только
вызывает fetch_page() и печатает найденные название/цену/картинку.
"""

import asyncio
import sys
import time

from link_parser import fetch_page

# Ссылки, на которых проверялся парсер (Ozon, WB, Яндекс.Маркет, AliExpress).
DEFAULT_LINKS = [
    "https://ozon.ru/t/rhdSNFM",
    "https://www.wildberries.ru/catalog/225120540/detail.aspx",
    "https://market.yandex.ru/card/moyka-vysokogo-davleniya-bort-kex-3000/5939487160",
    "https://aliexpress.ru/item/1005013068124123.html",
]


async def check(url: str) -> bool:
    print("=" * 60)
    print(url)
    started = time.monotonic()
    try:
        data = await fetch_page(url)
    except Exception as e:
        print(f"FAIL {time.monotonic() - started:.1f}s: {type(e).__name__}: {e}")
        return False
    print(f"OK {time.monotonic() - started:.1f}s")
    print("  title:  ", data.get("title"))
    print("  price:  ", data.get("price"))
    print("  image:  ", data.get("image"))
    print("  domain: ", data.get("domain"))
    if not any((data.get("title"), data.get("price"), data.get("image"))):
        print("  ВНИМАНИЕ: данных нет (для AliExpress это ожидаемо из-за капчи — нужен комментарий).")
    return True


async def main(urls: list[str]) -> int:
    results = [await check(url) for url in urls]
    print("=" * 60)
    print(f"Готово: {sum(results)}/{len(results)} ссылок обработано")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:] or DEFAULT_LINKS)))
