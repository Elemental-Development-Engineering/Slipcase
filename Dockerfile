# syntax=docker/dockerfile:1.7@sha256:a57df69d0ea827fb7266491f2813635de6f17269be881f696fbfdf2d83dda33e
#
# Slipcase image: Node build stage -> Python slim runtime. No Node at runtime.
# Runs as the unprivileged numeric user 65532:65532 by default, and under any `user: UID:GID`
# override, with a read-only root; only /data, /backups and /tmp need to be writable
# (plan §13.1, ADR-0010). No root entrypoint, no named user (no /etc/passwd entry needed).

# Base images are pinned by digest (M8-05, R1-23): the tag says what it is, the digest is what
# is pulled (the multi-arch index, so amd64 and arm64 both resolve). To update one, run
# `docker buildx imagetools inspect <image:tag>` and replace the digest and the date together.
#   ghcr.io/astral-sh/uv:0.13.7  2026-11-08
#   node:22-slim                 2026-11-08
#   python:3.12-slim             2026-11-08
#   docker/dockerfile:1.7        2026-11-08 (the syntax line above)
FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv

# ---- Stage 1: build the static frontend -------------------------------------------------
FROM node:22-slim@sha256:5ec23b7c622b00547753bc6ffd78085dd868a68aeb41c8e0a1418f033e13d96d AS web
ENV PNPM_HOME=/pnpm CI=true
WORKDIR /web
RUN corepack enable
# Lockfile first so the dependency layer caches. `packageManager` in package.json pins pnpm.
COPY frontend/vendor/ ./vendor/
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN --mount=type=cache,target=/pnpm/store \
    pnpm config set store-dir /pnpm/store && pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm build

# ---- Stage 2: resolve and install the backend into a venv -------------------------------
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS backend
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /src
COPY backend/vendor/ ./vendor/
COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY backend/ ./
# The agent guide is packaged into the wheel from ../docs (pyproject force-include).
COPY docs/agent-guide.md /docs/agent-guide.md
# Non-editable install of the project itself (wheel build; no source tree needed at runtime).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable
# Built SPA goes inside the installed package (slipcase/web/). Copied after the install
# so packaging rules (e.g. .gitignore) cannot drop it. The site-packages path is derived, not
# hard-coded, so a Python base bump needs no edit here.
COPY --from=web /web/dist /tmp/web-dist
RUN set -eu; \
    purelib="$(/opt/venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"; \
    test -d "$purelib/slipcase"; \
    cp -r /tmp/web-dist "$purelib/slipcase/web"; \
    test -f "$purelib/slipcase/web/index.html"; \
    rm -rf /tmp/web-dist

# ---- Stage 3: the agent client pieces shipped in the image ------------------------------
# `slipcase agent add` (install.sh) installs these for an agent's account with no network:
# the slipcasectl wheel built from this same tree (so its version is the server's), its locked
# runtime dependencies as wheels for this image's Python and CPU (hash-checked against
# clients/slipcasectl/uv.lock), and the agent skill. `slipcase-admin clients export` streams
# them out. Their licences are in THIRD_PARTY_NOTICES.md (the CLI's lockfile is part of it).
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS clients
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
WORKDIR /src
COPY clients/slipcasectl/ ./slipcasectl/
RUN --mount=type=cache,target=/root/.cache/uv \
    set -eu; \
    out=/opt/slipcase/clients; \
    mkdir -p "$out/wheels"; \
    uv build --quiet --wheel --build-constraints ./slipcasectl/build-constraints.txt --out-dir "$out" ./slipcasectl; \
    rm -f "$out/.gitignore"; \
    uv export --quiet --frozen --no-dev --no-emit-project --no-header \
        --project ./slipcasectl -o /tmp/requirements.txt; \
    python -m pip download --quiet --no-deps --require-hashes --only-binary=:all: \
        -r /tmp/requirements.txt -d "$out/wheels"; \
    ls "$out"/slipcasectl-*.whl >/dev/null
COPY clients/agent-skill/slipcase/ /opt/slipcase/clients/agent-skill/slipcase/

# ---- Stage 4: runtime ------------------------------------------------------------------
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS runtime
ARG VERSION=0.0.0-dev
ARG REVISION=unknown
ARG CREATED=unknown
LABEL org.opencontainers.image.title="Slipcase" \
      org.opencontainers.image.description="Self-hosted household media catalog. Every copy, accounted for." \
      org.opencontainers.image.source="https://github.com/elemental-development-engineering/slipcase" \
      org.opencontainers.image.url="https://github.com/elemental-development-engineering/slipcase" \
      org.opencontainers.image.documentation="https://github.com/elemental-development-engineering/slipcase/blob/mvp/docs/deployment.md" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.vendor="Elemental Development Engineering" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    BACKUP_DIR=/backups \
    PORT=8080
# Pick up Debian security fixes published after the base image was built (R1-16: the Trivy gate
# fails on fixable HIGH/CRITICAL findings, e.g. zlib1g CVE-2026-85091 on 2026-11-07). Remove this
# once the base image carries the fixes; the scan, not this line, is the control.
RUN apt-get update \
    && apt-get -y --no-install-recommends upgrade \
    && rm -rf /var/lib/apt/lists/*
COPY --from=backend /opt/venv /opt/venv
COPY --from=clients /opt/slipcase/clients /opt/slipcase/clients
# Licence texts travel with the image: the LGPL-3.0 libraries in pi_heif need LGPL-3.0 §4(b).
COPY THIRD_PARTY_NOTICES.md LICENSE /usr/share/doc/slipcase/
COPY licenses/ /usr/share/doc/slipcase/licenses/
# Mount points belong to the default user (65532), so a fresh named volume works unchanged
# (Docker copies this ownership into an empty named volume). Operators who set `user:` to
# another UID chown their bind-mounted host dirs to match. /data is 0700, never world-writable.
RUN mkdir -p /data /backups && chown 65532:65532 /data /backups && chmod 0700 /data
USER 65532:65532
WORKDIR /tmp
EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-m", "slipcase.healthcheck"]
CMD ["python", "-m", "slipcase"]
