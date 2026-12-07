# M0-10 throwaway image: proves locked backend deps (incl. pillow-heif) install on
# amd64 + arm64 and that the app runs under an arbitrary UID with a read-only root.
FROM python:3.12-slim AS runtime
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY spikes/docker/probe.py spikes/mcp/spike_app.py ./
# No named user required: any UID works because nothing in /app needs writing.
EXPOSE 8080
CMD ["python", "probe.py"]
