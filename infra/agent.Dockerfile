FROM mcr.microsoft.com/playwright:v1.56.1-noble
COPY --from=ghcr.io/astral-sh/uv:0.9.30 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python HERMES_PYTHON=/opt/hermes/runtime/bin/python PLAYWRIGHT_EXECUTABLE_PATH=/ms-playwright/chromium-1194/chrome-linux/chrome
COPY packages/hermes/install.sh packages/hermes/install.sh
RUN sh packages/hermes/install.sh /opt/hermes
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev
COPY packages/generation/package*.json packages/generation/
RUN npm ci --prefix packages/generation --ignore-scripts
COPY packages/core packages/core
COPY packages/hermes packages/hermes
COPY packages/generation packages/generation
COPY packages/runtime/bridge.py packages/runtime/bridge.py
ENV PATH="/app/.venv/bin:$PATH" HOME=/tmp
USER pwuser
