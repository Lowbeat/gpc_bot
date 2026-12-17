# gpc_bot

Telegram-бот: ссылка → пост в канал (картинка + название + ссылка).

## Файлы
- `bot.py` — логика бота (python-telegram-bot, long polling)
- `link_parser.py` — загрузка страницы, извлечение `og:title` / `og:image`
- `config.example.py` — шаблон настроек (`BOT_TOKEN`, `CHAT_ID`, `CHANNEL_ID`)
- `config_runtime.py` — чтение настроек: env-переменные имеют приоритет над `config.py`
- `whoami.py` — утилита: показывает `chat.id` чата/канала, где было сообщение
- `requirements.txt` — зависимости проекта (`python-telegram-bot`, `httpx`, `beautifulsoup4`, `playwright`, `aiofiles`); ставить через `pip install -r requirements.txt`
- `allowed_domains.json` — белый список доменов для парсинга
- `Dockerfile`, `docker-compose.yml`, `docker-entrypoint.sh`, `.env.example` — сборка и запуск в Docker (Chromium headed под Xvfb, прокси, постоянный профиль)
- `docker_deploy.bat` — обновление кода, сборка образа и запуск контейнера одной кнопкой на Windows
- [DEPLOY_DOCKER.md](DEPLOY_DOCKER.md) — подробно про облако/VPS, антибот Ozon и выбор прокси
- `check_links.py` — локальная проверка парсеров по тестовым ссылкам (Ozon/WB/Яндекс/AliExpress), без запуска бота

## Быстрый старт локально
```bash
pip install -r requirements.txt
cp config.example.py config.py   # заполнить BOT_TOKEN, CHAT_ID, CHANNEL_ID
python bot.py
```
Три настройки = три переменные окружения (так же они задаются на хостинге):
```bash
export BOT_TOKEN="123:ABC..."
export CHAT_ID="-1003743298448"      # чат, откуда берём ссылки
export CHANNEL_ID="-1004447835579"   # канал, куда публикуем
python bot.py
```

## Запуск в Docker

Нужен Docker Engine с плагином `docker compose`. Образ multi-arch (amd64 и arm64).

### 1. Настройки

```bash
cp .env.example .env      # Windows PowerShell: Copy-Item .env.example .env
```

Обязательно заполнить в `.env`:

| Переменная | Что указать |
|---|---|
| `BOT_TOKEN` | токен от `@BotFather` |
| `CHAT_ID` | чат/группа, откуда берём ссылки (`-100...`) |
| `CHANNEL_ID` | канал, куда публикуем (`-100...` или `@name`) |

Для облачного VPS дополнительно:

| Переменная | Что указать |
|---|---|
| `MARKETPLACE_PROXY` | российский резидентный/мобильный прокси со sticky-сессией — только для Ozon/WB/Яндекс/AliExpress |
| `TELEGRAM_PROXY` | необязательно: прокси только для Telegram, если `api.telegram.org` недоступен с VPS |

Остальное уже задано в `docker-compose.yml` и подходит по умолчанию:

- `PLAYWRIGHT_HEADLESS=false` — Chromium запускается headed под Xvfb (антибот);
- `OZON_WINDOWS_COMPAT=1` — Windows-идентичность для Ozon (можно попробовать `0`);
- `BROWSER_PROFILE_DIR=/app/data/browser` — постоянный профиль Chromium;
- `KEEP_ALIVE_MIN=0` — фоновый пинг Telegram на VPS не нужен;
- `BLOCK_HEAVY_RESOURCES=1` — не грузить видео/шрифты, экономия трафика прокси.

На домашнем сервере/ПК с домашним IP `MARKETPLACE_PROXY` оставьте пустым.

### 2. Запуск

```bash
docker compose up -d --build
docker compose logs -f
```

В логах должно появиться `Бот запущен как @...`. Остановить: `docker compose down`.

### 3. Проверка

```bash
docker compose ps
docker compose exec gpc_bot python check_links.py
```

Скрипт проверит Ozon, WB, Яндекс.Маркет и AliExpress внутри контейнера.
У AliExpress данных не будет из-за капчи — это ожидаемо.

### 4. Обновление

```bash
git pull
docker compose up -d --build
```

### 5. Обновление одной кнопкой (Windows)

Запустите `docker_deploy.bat` из корня проекта. Скрипт сам:

1. сделает `git pull --ff-only`;
2. соберёт образ (`docker compose build`);
3. перезапустит контейнер (`docker compose up -d`);
4. покажет статус и последние логи.

Нужны Git и Docker Desktop; `.env` должен уже существовать (при его отсутствии скрипт создаст шаблон из `.env.example` и попросит заполнить). Если Docker Desktop не запущен, скрипт попробует запустить его сам.

### Важно

- **Один токен = один запущенный экземпляр.** Не держите одновременно
  локальный `python bot.py` и Docker с одним `BOT_TOKEN`: Telegram вернёт
  `409 Conflict` на `getUpdates`. Остановите один перед запуском другого.
- **Docker не обходит антибот.** На домашнем IP всё работает; на датацентровом
  VPS без российского резидентного прокси Ozon, скорее всего, будет отдавать
  `403`/«Похоже, нет соединения». Подробности и выбор прокси —
  в [DEPLOY_DOCKER.md](DEPLOY_DOCKER.md).
- Для Docker `config.py` не нужен — настройки берутся из `.env` и окружения.

## Как это работает
Бот постит **только когда его тегнут** (4 способа передать ссылку):
1. **Тег в группе/чате**: `@bot_username https://...` → пост уходит в канал (`CHANNEL_ID`);
2. **Реплай на сообщение бота** со ссылкой — тоже считается тегом;
3. **В личке (DM)**: тегать не нужно — просто пришли ссылку;
4. **Команда `/post`**: в **чате/группе** — `/post https://...` (бот должен быть в чате);
5. **Комментарий к посту**: текст после ссылки (через пробел) попадёт в пост как цитата `<blockquote>`.

⚠️ **Важно для AliExpress**: из-за защиты от ботов (капча) бот не может автоматически получить данные товара. **Обязательно добавьте комментарий после ссылки** — без комментария бот не опубликует пост и попросит его добавить.

Сообщения без упоминания бота (в группах) игнорируются полностью.

### Примеры использования
**В группе (бот должен быть участником):**
```
@god_of_gpc_bot https://www.wildberries.ru/catalog/12345/detail.aspx
```
или реплай на сообщение бота:
```
> @god_of_gpc_bot https://www.wildberries.ru/catalog/12345/detail.aspx
https://www.ozon.ru/product/67890/
```
или команда `/post`:
```
/post https://market.yandex.ru/product--12345
```

**В личке (тегать не нужно):**
```bash
https://www.wildberries.ru/catalog/12345/detail.aspx Отличная вещь, беру!
```

**AliExpress (требует комментарий из-за капчи):**
```bash
https://aliexpress.ru/item/1005013068124123.html Цена отличная, заказываю
```

**С комментарием (работает везде):**
```
@god_of_gpc_bot https://market.yandex.ru/product--12345 Цена отличная, заказываю
```
В посте появится:
> Цена отличная, заказываю

Важно: чтобы бот видел упоминания в группах, у него должен быть выключен
Privacy Mode (`/setprivacy` → Disable) — иначе Telegram вообще не присылает
ему обычные сообщения, и тег до бота не дойдёт.

## Как работает парсинг Ozon (CDP + разбор страницы)
Ozon блокирует обычные HTTP-запросы (403/antibot). На Windows бот использует
**Edge CDP**, на Linux/Docker — Chromium через Playwright:
1. Запускает настоящий Edge (Windows) или Chromium (Linux/Docker)
2. Playwright подключается к браузеру
3. Браузер проходит антибот-челлендж (2-3 сек «Похоже, нет соединения»)
4. Открывает карточку товара (короткие ссылки `ozon.ru/t/...` редиректятся внутри браузера)
5. Данные извлекаются из **отрендеренной страницы**:
   - JSON-LD `Product` → название, картинка, запасная цена;
   - `data-state` у `state-webPrice-*` → `cardPrice` (по карте), `price` (обычная), `originalPrice` (зачёркнутая);
   - `h1` / `og:title` / `og:image` — Fallback, если JSON-LD нет.
6. Формат цены: `💰 Цена: 1382₽ (1489₽)` — как на WB

Раньше бот после прогрева вызывал внутренний API Ozon
(`/api/composer-api.bx/page/json/v2`). По состоянию на декабрь 2026 этот
эндпоинт отдаёт `403` со ссылкой на капчу даже при нормально открытой
карточке, поэтому парсер переведён на чтение DOM/JSON-LD.

Ozon чувствителен к IP: с датацентрового IP облака он отдаёт 403/antibot даже
при корректных заголовках. На домашнем (резидентном российском) IP работает;
для облака нужен резидентный прокси — см. [DEPLOY_DOCKER.md](DEPLOY_DOCKER.md).

## Backlog
- [x] **WB парсинг** — название, картинка, цена (Playwright работает локально)
- [x] **Ozon парсинг** — CDP + разбор отрендеренной карточки (JSON-LD / data-state): title, cardPrice/price/originalPrice, фулл-рез изображение. Работает на домашнем IP.
- [x] **Yandex Market парсинг** — JSON-LD (Product schema): title, price (card), image, link
- [x] **AliExpress парсинг** — HTTP (og:tags / JSON-LD) работает частично; капча блокирует цены/название/картинку. Локальный логотип используется как фоллбек. В посту: 🛒 «Ссылка на товар: AliExpress» → кликабельная ссылка на товар. **Требуется комментарий** — без комментария бот не публикует пост и просит добавить его (защита от пустых постов).
- [x] **Playwright интеграция** — Chromium для WB/Ozon (в Docker — headed под Xvfb, с прокси и постоянным профилем)
- [x] **Сборка сообщения** — пост в канал: картинка + заголовок + цена + ссылка + автор тега
- [x] **Комментарий к посту** — текст после ссылки попадает в пост как цитата (`<blockquote>`)
- [ ] **Среднерыночная цена** — получение и отображение средней цены по маркетплейсам
- [x] **keep_awake** — опционально, `KEEP_ALIVE_MIN=0` выключает (реализовано в `_post_init`)
- [x] **Unit tests** — для `link_parser` и `extract_url` (GitHub Actions CI, запускаются автоматически при push/PR)

Партнёрские API (WB/Ozon) — не нужны, доступов нет.

---

## Деплой на Home Assistant OS (Raspberry Pi)
См. отдельный файл: [DEPLOY_HAOS.md](DEPLOY_HAOS.md)
