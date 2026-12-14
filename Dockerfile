# Two images: `browser` runs Chromium and holds no secrets; `agent` runs jev and holds the keys.
FROM debian:bookworm-slim AS browser
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates chromium fonts-liberation fonts-noto-core fonts-noto-cjk fonts-noto-color-emoji \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10002 chrome
USER chrome
WORKDIR /home/chrome
COPY deploy/browser.sh /usr/local/bin/browser.sh
CMD ["bash", "/usr/local/bin/browser.sh"]

FROM python:3.12-slim-bookworm AS agent
COPY --from=ghcr.io/astral-sh/uv:0.9.21 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONDONTWRITEBYTECODE=1 PATH=/app/.venv/bin:$PATH
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY jev_ultrafast ./jev_ultrafast
RUN uv sync --frozen --no-dev --no-editable \
    && useradd --create-home --uid 10001 jev \
    && install -d -o jev -g jev -m 700 /data
USER jev
WORKDIR /data
VOLUME /data
CMD ["jev"]
