# syntax=docker/dockerfile:1
FROM python:3.13-slim

# tesseract : OCR des pages sans couche texte (latin + français) ; tini : init minimal.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-lat tesseract-ocr-fra tini \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/data \
    OMP_THREAD_LIMIT=1 \
    PARTITIONS_LIBRARY_DIR=/library \
    PARTITIONS_DATA_DIR=/data

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY partitions ./partitions

# Utilisateur non privilégié ; UID/GID ajustables via `user:` dans le compose.
RUN useradd --uid 1000 --user-group --no-create-home app \
 && mkdir -p /data /library /export \
 && chown app:app /data /export
USER app

EXPOSE 8000
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health').status==200 else 1)"
ENTRYPOINT ["tini", "--"]
CMD ["python", "-m", "partitions.main"]
