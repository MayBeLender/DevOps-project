#!/bin/sh
set -eu

checks_image="devops-checks:${CI_COMMIT_SHA}"
tools_image="devops-ci-tools:${CI_COMMIT_SHA}"
runtime_image="devops-app:${CI_COMMIT_SHA}"
postgres_image="postgres:17.12-bookworm@sha256:1eff563f6c868b9b433566e9f3cf6e5c79fbd3b95bf70ec7277d376cdbfc50d7"
gitleaks_image="ghcr.io/gitleaks/gitleaks:v8.28.0"
trivy_image="aquasec/trivy:0.67.2"

wait_docker() {
    attempt=0
    until docker info >/dev/null 2>&1; do
        attempt=$((attempt + 1))
        if [ "$attempt" -ge 30 ]; then
            echo "DinD did not become ready" >&2
            return 1
        fi
        sleep 2
    done
}

prepare() {
    docker buildx create --name ci-builder --driver docker-container --use
    docker buildx inspect --bootstrap
    cache_from=""
    if [ -f .buildx-cache/index.json ]; then
        cache_from="--cache-from=type=local,src=.buildx-cache"
    fi
    # The empty expansion intentionally adds no argument on the first build.
    # shellcheck disable=SC2086
    docker buildx build --target checks --build-arg "APP_REVISION=$CI_COMMIT_SHA" \
        --tag "$checks_image" $cache_from \
        --cache-to=type=local,dest=.buildx-cache-next,mode=max --load .
    rm -rf .buildx-cache
    mv .buildx-cache-next .buildx-cache
    docker build --file .gitlab/Dockerfile.tools --tag "$tools_image" .
    docker save "$checks_image" "$tools_image" | gzip -1 > ci-images.tar.gz
}

load_ci_images() {
    gzip -dc ci-images.tar.gz | docker load
    docker network create ci-net >/dev/null
}

database() {
    DB_PASSWORD="$(tr -d '-' </proc/sys/kernel/random/uuid)"
    export DB_PASSWORD TEST_DB_PASSWORD="$DB_PASSWORD"
    export DB_HOST=ci-postgres DB_PORT=5432 DB_NAME=ci_app DB_USER=ci
    export TEST_DB_HOST=ci-postgres TEST_DB_PORT=5432 TEST_DB_NAME=test_ci TEST_DB_USER=ci
    docker run --detach --name ci-postgres --network ci-net \
        --env "POSTGRES_USER=$DB_USER" --env "POSTGRES_DB=$DB_NAME" \
        --env "POSTGRES_PASSWORD=$DB_PASSWORD" "$postgres_image" >/dev/null
    attempt=0
    until docker exec ci-postgres pg_isready -U ci -d ci_app >/dev/null 2>&1; do
        attempt=$((attempt + 1))
        if [ "$attempt" -ge 30 ]; then
            docker logs ci-postgres
            return 1
        fi
        sleep 2
    done
    docker exec ci-postgres psql -U ci -d ci_app -v ON_ERROR_STOP=1 \
        -c 'CREATE DATABASE test_ci' >/dev/null
}

run_checks() {
    docker create --name ci-checks --network ci-net \
        --env "DB_HOST=${DB_HOST:-}" --env "DB_PORT=${DB_PORT:-}" \
        --env "DB_NAME=${DB_NAME:-}" --env "DB_USER=${DB_USER:-}" \
        --env "DB_PASSWORD=${DB_PASSWORD:-}" \
        --env "TEST_DB_HOST=${TEST_DB_HOST:-}" --env "TEST_DB_PORT=${TEST_DB_PORT:-}" \
        --env "TEST_DB_NAME=${TEST_DB_NAME:-}" --env "TEST_DB_USER=${TEST_DB_USER:-}" \
        --env "TEST_DB_PASSWORD=${TEST_DB_PASSWORD:-}" \
        "$checks_image" sh -ec "mkdir -p reports; $1" >/dev/null
    result=0
    docker start --attach ci-checks || result=$?
    mkdir -p reports
    docker cp ci-checks:/opt/python_server/reports/. reports/ 2>/dev/null || true
    docker rm ci-checks >/dev/null
    return "$result"
}

run_scanner() {
    container="$1"
    report="$2"
    docker cp . "$container:/workspace"
    if [ "$container" = ci-dependencies ]; then
        mkdir -p /tmp/ci-dependencies/runtime /tmp/ci-dependencies/checks
        cp requirements.container.lock /tmp/ci-dependencies/runtime/requirements.txt
        cp requirements.check.lock /tmp/ci-dependencies/checks/requirements.txt
        docker cp /tmp/ci-dependencies "$container:/workspace/ci-dependencies"
    fi
    result=0
    docker start --attach "$container" || result=$?
    mkdir -p reports
    docker cp "$container:/tmp/$report" "reports/$report" 2>/dev/null || true
    docker rm "$container" >/dev/null
    return "$result"
}

container_check() {
    docker create --name ci-container-check \
        --volume /var/run/docker.sock:/var/run/docker.sock \
        "$tools_image" sh -ec 'make PYTHON=python3 container-check' >/dev/null
    tar -cf - .dockerignore .gitattributes .gitlab .gitlab-ci.yml Dockerfile Makefile \
        alembic.ini compose.yaml css db_backup.py html main.py migrations pyproject.toml \
        requirements.check.lock requirements.container.lock scripts tests \
        | docker cp - ci-container-check:/workspace
    result=0
    docker start --attach ci-container-check || result=$?
    mkdir -p reports
    docker cp ci-container-check:/workspace/reports/container-check.json \
        reports/container-check.json 2>/dev/null || true
    docker rm ci-container-check >/dev/null
    return "$result"
}

whitespace_check() {
    docker create --name ci-whitespace \
        --env "BASE=${CI_MERGE_REQUEST_DIFF_BASE_SHA:-${CI_COMMIT_BEFORE_SHA:-}}" \
        "$tools_image" sh -ec '
            base="${BASE:-}"
            if [ -z "$base" ] || ! git cat-file -e "$base^{commit}" 2>/dev/null; then
                base="$(git rev-parse HEAD^ 2>/dev/null || git rev-parse HEAD)"
            fi
            git diff --check "$base" HEAD
        ' >/dev/null
    docker cp .git ci-whitespace:/workspace/.git
    result=0
    docker start --attach ci-whitespace || result=$?
    docker rm ci-whitespace >/dev/null
    return "$result"
}

backup_check() {
    run_checks 'make migrate'
    backup_image="devops-backup:${CI_COMMIT_SHA}"
    docker build --file .gitlab/Dockerfile.backup --tag "$backup_image" .
    docker create --name ci-backup --network ci-net --entrypoint sh \
        --env "DB_HOST=$DB_HOST" --env "DB_PORT=$DB_PORT" \
        --env "DB_NAME=$DB_NAME" --env "DB_USER=$DB_USER" \
        --env "DB_PASSWORD=$DB_PASSWORD" \
        "$backup_image" -ec '
            export PGPASSWORD="$DB_PASSWORD"
            psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1 \
                -c "INSERT INTO workshops (code, name, password) VALUES (\$\$ci_backup\$\$, \$\$CI backup\$\$, \$\$temporary\$\$)" >/dev/null
            make PYTHON=python3 FILE=/tmp/ci-backup.dump backup
            test "$(head -c 5 /tmp/ci-backup.dump)" = PGDMP
            psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1 \
                -c "DELETE FROM workshops WHERE code = \$\$ci_backup\$\$" >/dev/null
            make PYTHON=python3 FILE=/tmp/ci-backup.dump restore
            test "$(psql -h "$DB_HOST" -U "$DB_USER" -d "$DB_NAME" -At \
                -c "SELECT code FROM workshops WHERE code = \$\$ci_backup\$\$")" = ci_backup
            mkdir -p reports
            printf "make backup and make restore passed on PostgreSQL 17.\n" \
                > reports/backup-result.txt
        ' >/dev/null
    docker cp Makefile ci-backup:/workspace/Makefile
    docker cp db_backup.py ci-backup:/workspace/db_backup.py
    result=0
    docker start --attach ci-backup || result=$?
    mkdir -p reports
    docker cp ci-backup:/workspace/reports/backup-result.txt \
        reports/backup-result.txt 2>/dev/null || true
    docker rm ci-backup >/dev/null
    return "$result"
}

case "${1:-}" in
    wait) wait_docker ;;
    prepare) prepare ;;
    style)
        load_ci_images
        run_checks 'make lint ci-policy && python -m compileall -q main.py db_backup.py migrations tests scripts'
        whitespace_check
        ;;
    test)
        load_ci_images
        database
        run_checks 'make test'
        ;;
    migrate)
        load_ci_images
        database
        run_checks 'make migrate && python -m alembic downgrade base && make migrate && python -m alembic current > reports/migrations.txt'
        ;;
    backup)
        load_ci_images
        database
        backup_check
        ;;
    sast)
        load_ci_images
        run_checks 'make sast'
        ;;
    secrets)
        docker create --name ci-secrets --entrypoint gitleaks "$gitleaks_image" \
            git /workspace --redact --report-format sarif \
            --report-path /tmp/secrets.sarif >/dev/null
        run_scanner ci-secrets secrets.sarif
        ;;
    dependencies)
        docker create --name ci-dependencies --entrypoint trivy "$trivy_image" \
            fs --scanners vuln --pkg-types library --severity HIGH,CRITICAL \
            --exit-code 1 --format json --output /tmp/dependencies.json /workspace >/dev/null
        run_scanner ci-dependencies dependencies.json
        ;;
    container) load_ci_images; container_check ;;
    build)
        docker buildx create --name ci-builder --driver docker-container --use
        docker buildx inspect --bootstrap
        cache_from=""
        if [ -f .buildx-cache/index.json ]; then
            cache_from="--cache-from=type=local,src=.buildx-cache"
        fi
        # shellcheck disable=SC2086
        docker buildx build --target runtime --build-arg "APP_REVISION=$CI_COMMIT_SHA" \
            --tag "$runtime_image" $cache_from --load .
        docker save "$runtime_image" | gzip -1 > runtime-image.tar.gz
        ;;
    image-scan)
        gzip -dc runtime-image.tar.gz | docker load
        docker create --name ci-image-scan --volume /var/run/docker.sock:/var/run/docker.sock \
            --entrypoint trivy "$trivy_image" image --scanners vuln \
            --severity HIGH,CRITICAL --exit-code 1 --format json \
            --output /tmp/image-vulnerabilities.json "$runtime_image" >/dev/null
        result=0
        docker start --attach ci-image-scan || result=$?
        mkdir -p reports
        docker cp ci-image-scan:/tmp/image-vulnerabilities.json \
            reports/image-vulnerabilities.json 2>/dev/null || true
        docker rm ci-image-scan >/dev/null
        exit "$result"
        ;;
    publish)
        gzip -dc runtime-image.tar.gz | docker load
        if [ -n "${PUBLISH_REGISTRY_IMAGE:-}" ]; then
            : "${PUBLISH_REGISTRY:?Set protected PUBLISH_REGISTRY}"
            : "${PUBLISH_REGISTRY_USER:?Set protected PUBLISH_REGISTRY_USER}"
            : "${PUBLISH_REGISTRY_PASSWORD:?Set protected PUBLISH_REGISTRY_PASSWORD}"
            registry="$PUBLISH_REGISTRY"
            user="$PUBLISH_REGISTRY_USER"
            password="$PUBLISH_REGISTRY_PASSWORD"
            image="$PUBLISH_REGISTRY_IMAGE"
        else
            registry="$CI_REGISTRY"
            user="$CI_REGISTRY_USER"
            password="$CI_REGISTRY_PASSWORD"
            image="$CI_REGISTRY_IMAGE"
        fi
        printf '%s' "$password" | docker login "$registry" \
            --username "$user" --password-stdin
        docker tag "$runtime_image" "$image:$CI_COMMIT_SHA"
        docker push "$image:$CI_COMMIT_SHA"
        ;;
    *) echo "Unknown CI action: ${1:-}" >&2; exit 2 ;;
esac
