# context = ریشهٔ fortune-shafaf (نه پوشهٔ bot)
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

RUN pip install --no-cache-dir "python-telegram-bot>=21,<22"

# موتورهای مشترک با بک‌اند (بدون نیاز به fastapi/sqlalchemy)
COPY backend/app /app/backend/app
COPY bot/bot.py /app/bot.py

ENV PYTHONPATH=/app/backend

RUN useradd -m -u 10002 botuser && chown -R botuser:botuser /app
USER botuser

CMD ["python", "bot.py"]
