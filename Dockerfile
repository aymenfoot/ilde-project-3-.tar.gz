# ILDE application image: API + worker use the same image.
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system ilde \
    && useradd --system --gid ilde --create-home ilde

COPY pyproject.toml README.md LICENSE /app/
COPY src /app/src
COPY policies /app/policies
COPY proto /app/proto
COPY scripts /app/scripts

# Base dependencies include trafilatura, extruct, lingua, flashtext, cdx-toolkit,
# nats-py, asyncpg, opensearch-py, SQLAlchemy, FastAPI, grpcio and its generated
# URLFrontier stubs. Full composition extras are installed too:
#   [ai]      → fastembed (local embeddings, ONNX on CPU)
#   [extract] → scrapling (adaptive extraction fallback)
RUN pip install --upgrade pip && pip install ".[ai,extract]"

RUN mkdir -p /app/data && chown -R ilde:ilde /app
USER ilde

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3).status == 200 else 1)"

CMD ["uvicorn", "ilde.api:app", "--host", "0.0.0.0", "--port", "8080"]
