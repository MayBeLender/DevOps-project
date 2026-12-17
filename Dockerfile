FROM python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS base

ARG SOURCE_DATE_EPOCH=0
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH="/opt/python_server/.venv/bin:$PATH"
WORKDIR /opt/python_server
RUN python -m venv .venv \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && chown -R 10001:10001 /opt/python_server
USER 10001:10001
COPY --chown=10001:10001 requirements.container.lock ./
RUN python -m pip install --no-cache-dir --no-compile --only-binary=:all: --require-hashes --no-deps -r requirements.container.lock \
    && python -m pip check

FROM base AS runtime
ARG APP_REVISION=development
LABEL org.opencontainers.image.revision=$APP_REVISION
COPY --chown=10001:10001 --chmod=0755 main.py db_backup.py ./
COPY --chown=10001:10001 alembic.ini ./
COPY --chown=10001:10001 --chmod=0755 migrations/*.py ./migrations/
COPY --chown=10001:10001 --chmod=0755 migrations/versions/*.py ./migrations/versions/
COPY --chown=10001:10001 html/*.html ./html/
COPY --chown=10001:10001 css/*.css ./css/
COPY --chown=10001:10001 --chmod=0755 scripts/healthcheck.py ./scripts/healthcheck.py
EXPOSE 8080
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=10s --timeout=5s --start-period=15s --retries=6 CMD ["python", "scripts/healthcheck.py"]
CMD ["python", "main.py"]

FROM runtime AS checks
USER root
RUN apt-get update \
    && apt-get install --no-install-recommends -y make
USER 10001:10001
COPY --chown=10001:10001 requirements.check.lock ./
RUN python -m pip install --no-cache-dir --no-compile --only-binary=:all: --require-hashes --no-deps -r requirements.check.lock \
    && python -m pip check
COPY --chown=10001:10001 tests/*.py ./tests/
COPY --chown=10001:10001 scripts/*.py ./scripts/
COPY --chown=10001:10001 pyproject.toml compose.yaml Dockerfile .dockerignore requirements.container.lock Makefile .gitlab-ci.yml ./
COPY --chown=10001:10001 .gitlab/CODEOWNERS .gitlab/acceptance-baseline.json .gitlab/Dockerfile.tools .gitlab/Dockerfile.backup .gitlab/ci.sh ./.gitlab/
ENV COVERAGE_FILE=/tmp/.coverage RUFF_CACHE_DIR=/tmp/ruff
CMD ["python", "-m", "pytest", "-o", "addopts=", "-p", "no:cacheprovider", "--cov=main", "--cov=db_backup", "--cov=migrations", "--cov-branch", "--cov-report=term-missing"]
