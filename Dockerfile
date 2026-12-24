FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1
WORKDIR /app
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable
# FETCH_DATA=1 downloads the sample of real meter data into the image; 0 uses synthetic data.
ARG FETCH_DATA=1
RUN mkdir data && if [ "$FETCH_DATA" = "1" ]; then /app/.venv/bin/chillerwatch fetch --data data; fi

FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 app
WORKDIR /app
COPY --from=build /app/.venv ./.venv
COPY --from=build /app/data ./data
USER app
ENV PATH=/app/.venv/bin:$PATH
EXPOSE 8000
CMD ["sh", "-c", "exec chillerwatch serve --host 0.0.0.0 --port ${PORT:-8000}"]
