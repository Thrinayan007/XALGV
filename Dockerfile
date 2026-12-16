# XALGV agent: CLI + local web UI. The sandbox (browser, LibreOffice, Linux desktop) is a separate image.
FROM python:3.12-slim

LABEL org.opencontainers.image.title="xalgv-agent" \
      org.opencontainers.image.description="Local autonomous computer-using agent (planner, tools, UI)"

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN useradd -m -u 1000 xalgv
WORKDIR /app
COPY pyproject.toml README.md run_web.py ./
COPY local_agent ./local_agent
COPY web ./web
COPY templates ./templates
COPY static ./static
COPY eval ./eval
RUN pip install --no-cache-dir . && mkdir -p /app/data /app/workspace /app/traces && chown -R xalgv:xalgv /app
USER xalgv

# Inside compose these point at the other containers; override for a bare `docker run`.
ENV XALGV_SANDBOX_URL=http://sandbox:9000 \
    XALGV_SEARXNG_URL=http://searxng:8080 \
    XALGV_OLLAMA_URL=http://host.docker.internal:11434 \
    XALGV_WORKSPACE=/app/workspace XALGV_DATA_DIR=/app/data XALGV_DB_PATH=/app/data/agent.db XALGV_TRACE_DIR=/app/traces

EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:7860/',timeout=4)" || exit 1
ENTRYPOINT ["xalgv"]
CMD ["ui", "--host", "0.0.0.0", "--port", "7860"]
