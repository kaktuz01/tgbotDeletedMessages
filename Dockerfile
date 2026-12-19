FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 DB_PATH=/data/bot.db MEDIA_DIR=/data/media
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot ./bot
COPY content ./content
VOLUME /data
CMD ["python", "-m", "bot"]
