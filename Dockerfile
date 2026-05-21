FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt pyproject.toml ./
COPY agent_view_web ./agent_view_web

RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir .

# Mount your real ~/.claude at /claude-home and point the app at it.
ENV AGENT_VIEW_CLAUDE_HOME=/claude-home

EXPOSE 7777

ENTRYPOINT ["agent-view-web"]
CMD ["--host", "0.0.0.0"]
