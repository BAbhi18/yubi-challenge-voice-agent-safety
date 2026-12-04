# Reproducible image: base image pinned by digest + exact-pinned Python dependencies (--no-deps: nothing unpinned can be installed).
FROM python:3.12.8-slim-bookworm@sha256:2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PYTHONPATH=/app/src \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.lock requirements-dev.lock ./
RUN pip install --no-cache-dir --no-deps -r requirements-dev.lock && pip check

COPY src ./src
COPY config ./config
COPY tests ./tests
COPY data ./data
COPY examples ./examples

# Runs as root on purpose: results are written to a bind-mounted ./out whose host
# UID is unknown to us; a fixed non-root UID can fail with EACCES on evaluator hosts.
RUN mkdir -p /app/out /app/data
EXPOSE 8080

# Default: one-command end-to-end demo (generate 100k calls -> audit -> held-out eval).
#   docker run --rm -v "$PWD/out:/app/out" yubi-voice-safety
# Other entry points: ... yubi-voice-safety test | audit --input /data/x.jsonl | serve --host 0.0.0.0
ENTRYPOINT ["python", "-m", "vasafe"]
CMD ["demo"]
