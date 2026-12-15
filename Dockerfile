# Docker-образ бота: для запуску на будь-якому сервері.
# (Для GitHub Actions він НЕ потрібен — там використовується .github/workflows/bot.yml)
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py .

# База зберігається в папці /app/data (підключається як том, щоб не губилась)
ENV DB_PATH=/app/data/bot.db \
    RUN_SECONDS=0 \
    POLL_INTERVAL=180 \
    PYTHONUNBUFFERED=1

VOLUME ["/app/data"]

CMD ["python", "bot.py"]
