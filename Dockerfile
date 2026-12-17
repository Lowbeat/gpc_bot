FROM mcr.microsoft.com/playwright/python:v1.65.2-jammy

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PLAYWRIGHT_HEADLESS=false \
    DISPLAY=:99 \
    TZ=Europe/Moscow

WORKDIR /app

# xvfb lets us run a *headed* Chromium on a server without a monitor.
# Headless Chromium is one of the first things Ozon/WB anti-bot checks.
RUN apt-get update \
    && apt-get install -y --no-install-recommends xvfb xauth \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 bot

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Normalize CRLF if the repo was checked out on Windows and fix permissions.
RUN sed -i 's/\r$//' docker-entrypoint.sh \
    && chmod +x docker-entrypoint.sh \
    && mkdir -p /app/data \
    && chown -R bot:bot /app

USER bot

ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["python", "bot.py"]
