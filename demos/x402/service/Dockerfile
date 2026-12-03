# The x402 demo service, with the built page. Build context: demos/x402
#   docker build -f service/Dockerfile -t x402-demo-service .
# service/Dockerfile.dockerignore keeps secrets and local builds out of the context.

FROM node:20-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build


FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    X402_DATA_DIR=/data X402_WEB_DIR=/app/web

RUN useradd --system --uid 10001 --home-dir /app service \
    && mkdir -p /app /data && chown service /data

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY service/x402demo ./x402demo
COPY --from=web /web/dist ./web

USER service
VOLUME /data
EXPOSE 8402
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD python -c "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8402/health', timeout=2).status == 200 else 1)"
# One worker: call timers and call locks live in the process.
CMD ["uvicorn", "x402demo.main:create", "--factory", "--host", "0.0.0.0", "--port", "8402", "--workers", "1", "--no-server-header"]
