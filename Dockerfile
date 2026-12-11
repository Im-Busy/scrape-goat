# Supply compatible, digest-pinned Linux images containing Python 3.13 and /uv.
ARG PYTHON_IMAGE
ARG UV_IMAGE

FROM ${UV_IMAGE} AS uv_binary

FROM ${PYTHON_IMAGE} AS builder
ARG UV_OFFLINE=1
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_CACHE_DIR=/tmp/uv-cache \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_OFFLINE=${UV_OFFLINE}
COPY --from=uv_binary /uv /usr/local/bin/uv
WORKDIR /build
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src/scrape_goat/ ./src/scrape_goat/
RUN --mount=type=cache,id=scrape-goat-uv-cache,target=/tmp/uv-cache \
    uv sync --locked --no-dev --no-editable --python /usr/local/bin/python3.13

FROM ${PYTHON_IMAGE} AS runtime
ENV HOME=/home/scrape-goat \
    PATH=/opt/venv/bin:${PATH} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN mkdir -p /home/scrape-goat/state && chown -R 65532:65532 /home/scrape-goat
WORKDIR /home/scrape-goat
COPY --from=builder /opt/venv /opt/venv
USER 65532:65532
ENTRYPOINT ["/opt/venv/bin/scrape-goat"]
