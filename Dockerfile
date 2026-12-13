FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot/ ./bot/
RUN mkdir -p /data && chown 1000:1000 /data
USER 1000:1000
CMD ["python", "-m", "bot.main"]
