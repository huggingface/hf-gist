FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.6 /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core ca-certificates && rm -rf /var/lib/apt/lists/* && useradd -m -u 1000 app
USER app
ENV HOME=/home/app PATH=/home/app/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
WORKDIR /home/app/app
COPY --chown=app pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache
COPY --chown=app gist ./gist
CMD ["uvicorn", "gist.main:app", "--host", "0.0.0.0", "--port", "7860", "--no-access-log"]
