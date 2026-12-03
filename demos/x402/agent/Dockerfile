# The buyer agent of the x402 demo. Build context: demos/x402
#   docker build -f agent/Dockerfile -t x402-demo-agent .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    X402_AGENT_DATA_DIR=/data

RUN useradd --system --uid 10001 --home-dir /app agent \
    && mkdir -p /app /data && chown agent /data

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# The agent reads its settings and shared types from the service package:
# exactly these three files, nothing else of the service.
COPY service/x402demo/__init__.py service/x402demo/settings.py service/x402demo/contracts.py ./x402demo/
COPY agent/x402agent ./x402agent

USER agent
VOLUME /data
EXPOSE 8403
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
    CMD python -c "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8403/agent/health', timeout=2).status == 200 else 1)"
CMD ["python", "-m", "x402agent", "serve", "--host", "0.0.0.0"]
