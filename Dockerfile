FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 TZ=Asia/Tashkent
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
VOLUME ["/app/data"]
CMD ["python", "-m", "bot.main"]
