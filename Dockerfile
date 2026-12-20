# syntax=docker/dockerfile:1
FROM python:3.11-slim

LABEL maintainer="Nhóm NCKH 23SPT - Khoa Toán-Tin, Trường ĐHSP - ĐH Đà Nẵng"
LABEL description="TinHoc10 LMS + Neuro-Symbolic Agentic RAG + Socratic Tutor (Chủ đề F Tin học 10 KNTT)"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ANONYMIZED_TELEMETRY=False \
    LMS_DISABLE_TUNNEL=1 \
    OLLAMA_HOST=http://ollama:11434

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
COPY lms/requirements.txt /app/lms/requirements.txt

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r /app/requirements.txt -r /app/lms/requirements.txt

COPY . /app

RUN useradd -m -u 10001 appuser && \
    mkdir -p /app/lms/storage /app/data && \
    chown -R appuser:appuser /app

USER appuser
WORKDIR /app/lms

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
