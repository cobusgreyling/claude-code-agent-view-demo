FROM python:3.12-slim

WORKDIR /app

# Copy build metadata first so dependency install can be cached across code edits.
COPY pyproject.toml ./
RUN pip install --no-cache-dir "fastapi>=0.110,<1.0" "uvicorn>=0.27,<1.0"

COPY agent_view_web ./agent_view_web
RUN pip install --no-cache-dir --no-deps .

# Mount your real ~/.claude at /claude-home and point the app at it.
ENV AGENT_VIEW_CLAUDE_HOME=/claude-home

EXPOSE 7777

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s \
  CMD python -c "import urllib.request,sys; \
sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:7777/healthz', timeout=2).status == 200 else 1)"

ENTRYPOINT ["agent-view-web"]
CMD ["--host", "0.0.0.0"]
