# Archiver image. Deliberately boring — this has to run untouched for months.
FROM python:3.11-slim

# tini reaps zombies and forwards SIGTERM, so `docker stop` reaches the
# archiver's signal handler and it exits cleanly mid-poll instead of being
# killed with a half-written parquet file.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first so code edits do not invalidate the pip layer.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config.py ./
COPY ingest/ ./ingest/
COPY analysis/ ./analysis/
COPY scripts/ ./scripts/

# Unbuffered so `docker logs -f` shows progress live rather than in blocks.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# Runs as a non-root user; the compose file chowns the bind mount to match.
RUN useradd --create-home --uid 1000 archiver \
    && mkdir -p /app/data && chown -R archiver:archiver /app
USER archiver

VOLUME ["/app/data"]

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "ingest.archive_rt", "--interval", "20"]
