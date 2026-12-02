# CloudArchive image: one Flask node, one process, many threads.
#
# A correction worth stating explicitly: exactly ONE Gunicorn worker per
# container. Leader election state (node id, term, leader, heartbeat clock) lives
# in this process's memory. With 2+ workers each worker would hold a different
# view and the same container would answer with two different leaders on
# consecutive requests — a cluster that only looks correct. Concurrency comes
# from threads inside the single worker, which is also what the assignment's
# multithreading requirement asks for. Replication comes from running two
# containers.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    NODE_PORT=5000 \
    WEB_THREADS=16

WORKDIR /srv/cloudarchive

# curl is required by the container health check.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY run.py .

# Never run as root inside the container.
RUN useradd --create-home --uid 10001 cloudarchive \
    && chown -R cloudarchive:cloudarchive /srv/cloudarchive
USER cloudarchive

EXPOSE 5000

# One process, many threads: an S3 upload releases the GIL on the socket wait, so
# other threads keep serving while one request is in flight, and all threads share
# one authoritative election state.
CMD ["sh", "-c", "exec gunicorn --bind 0.0.0.0:${NODE_PORT} --workers 1 --threads ${WEB_THREADS} --timeout 120 --access-logfile - --error-logfile - run:app"]

HEALTHCHECK --interval=15s --timeout=4s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:5000/api/health || exit 1