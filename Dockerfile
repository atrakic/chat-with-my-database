ARG PYTHON_VERSION=3.12

FROM python:${PYTHON_VERSION}-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
WORKDIR /src
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-editable --no-install-project

FROM python:${PYTHON_VERSION}-slim AS final
WORKDIR /app
RUN useradd --system --create-home app && install -d -o app -g app /data
COPY --from=builder /opt/venv /opt/venv
COPY src/ ./src/
COPY openspec.yml ./
COPY example/ ./example/
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app/src \
    DATABASE_URL=/data/mydatabase.db
USER app
EXPOSE 8501
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health')"
ENTRYPOINT ["sh", "-c", "python -m src.cli init-db && python -m src.cli load-samples --if-present && exec python -m streamlit run src/ui.py --browser.gatherUsageStats false --server.port=8501 --server.address=0.0.0.0"]
