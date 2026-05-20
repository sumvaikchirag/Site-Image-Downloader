FROM python:3.12-slim-bookworm

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    wget \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && playwright install chromium \
    && playwright install-deps chromium

COPY site_image_downloader.py app.py ./
COPY static ./static/

ENV DOWNLOAD_OUTPUT_DIR=/data/outputs
RUN mkdir -p /data/outputs

EXPOSE 8000
CMD sh -c 'uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000}'
