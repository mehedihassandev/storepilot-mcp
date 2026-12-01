FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=10000 \
    WEBHOOK_HOST=0.0.0.0

RUN useradd -m -u 1000 user
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --upgrade pip && pip install . \
    && chown -R user:user /app

USER user
EXPOSE 10000

CMD ["sh", "-c", "uvicorn src.webhook_server:app --host 0.0.0.0 --port ${PORT:-10000}"]
