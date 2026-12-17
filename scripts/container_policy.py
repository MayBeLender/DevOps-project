#!/opt/python_server/.venv/bin/python3
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PINNED_IMAGE = re.compile(r"[^\s]+:[^\s@:]+@sha256:[a-f0-9]{64}$")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_compose(config, *, resolved=False):
    services = config["services"]
    require(set(services) == {"app", "db", "migrate", "checks"}, "Unexpected service set")
    for name, service in services.items():
        uid = str(service.get("user", "")).split(":")[0]
        require(uid.isdigit() and int(uid) > 0, f"{name}: explicit non-root UID required")
        image = service.get("image", "")
        require(":latest" not in image, f"{name}: latest is forbidden")
        if resolved or "$" not in image:
            require(":" in image.rsplit("/", 1)[-1], f"{name}: explicit image tag required")
        if not service.get("build"):
            require(PINNED_IMAGE.fullmatch(image), f"{name}: image tag and digest required")
        require(not service.get("privileged"), f"{name}: privileged is forbidden")
        require(not service.get("network_mode"), f"{name}: network_mode is forbidden")
        require(service.get("read_only") is True, f"{name}: read-only filesystem required")
        require("ALL" in service.get("cap_drop", []), f"{name}: drop all capabilities")
        require(not service.get("cap_add"), f"{name}: extra capabilities are forbidden")
        require(
            "no-new-privileges:true" in service.get("security_opt", []),
            f"{name}: no-new-privileges required",
        )
        require(float(service.get("cpus", 0)) > 0, f"{name}: CPU limit required")
        require(service.get("mem_limit"), f"{name}: memory limit required")
        require(int(service.get("pids_limit", 0)) > 0, f"{name}: process limit required")
        health = service.get("healthcheck", {})
        require(not health.get("disable"), f"{name}: disabling healthcheck is forbidden")
        require(
            health.get("test") not in (["NONE"], "NONE"),
            f"{name}: disabling healthcheck is forbidden",
        )
        if name in {"app", "db"}:
            require(health.get("test"), f"{name}: healthcheck required")
        ports = service.get("ports", [])
        if name == "app":
            require(len(ports) == 1 and ports[0]["target"] == 8080, "Only HTTP 8080 allowed")
        else:
            require(not ports, f"{name}: published ports are forbidden")
        if not resolved:
            for key, value in service.get("environment", {}).items():
                if "PASSWORD" in key:
                    require(str(value).startswith("${DB_PASSWORD:?"), "No embedded passwords")
    require(config["networks"]["backend"].get("internal") is True, "Backend must be internal")
    require(set(services["db"]["networks"]) == {"backend"}, "DB must use only internal network")
    require("pgdata" in config.get("volumes", {}), "Named database volume required")
    mounts = services["db"].get("volumes", [])
    require(
        any(
            (isinstance(mount, str) and mount == "pgdata:/var/lib/postgresql/data")
            or (
                isinstance(mount, dict)
                and mount.get("type") == "volume"
                and mount.get("source") == "pgdata"
                and mount.get("target") == "/var/lib/postgresql/data"
            )
            for mount in mounts
        ),
        "Database data must use the named volume",
    )
    for name in ("app", "migrate"):
        require(
            services[name]["depends_on"]["db"]["condition"] == "service_healthy",
            f"{name}: must wait for healthy database",
        )
    require(
        services["app"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully",
        "App must wait for completed migrations",
    )


def check_source(root=ROOT):
    config = yaml.safe_load((root / "compose.yaml").read_text(encoding="utf-8"))
    validate_compose(config)
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    stages = {}
    current_stage = None
    for line in dockerfile.splitlines():
        parts = line.split()
        if line.startswith("FROM "):
            image = parts[1]
            require(":latest" not in image, "latest base image is forbidden")
            require(image in stages or PINNED_IMAGE.fullmatch(image), "Base image digest required")
            current_stage = parts[-1]
            stages[current_stage] = stages.get(image, "0")
        if line.startswith("USER "):
            stages[current_stage] = parts[1].split(":")[0]
        require(not line.startswith(("ADD ", "HEALTHCHECK NONE")), "Unsafe Dockerfile directive")
        require(not re.search(r"^(ARG|ENV) .*?(PASSWORD|SECRET|TOKEN)", line), "No build secrets")
    require(
        all(uid.isdigit() and int(uid) > 0 for uid in stages.values()),
        "Every image stage must finish with a non-root USER",
    )
    require('CMD ["python", "main.py"]' in dockerfile, "Exec-form application command required")
    require("STOPSIGNAL SIGTERM" in dockerfile, "Explicit stop signal required")
    require("HEALTHCHECK --" in dockerfile, "Image healthcheck required")
    require("--require-hashes" in dockerfile, "Hashed dependency installation required")
    ignored = (root / ".dockerignore").read_text(encoding="utf-8").splitlines()
    patterns = [line for line in ignored if line and not line.startswith("#")]
    require(patterns[0] == "**", "Build context must use an allowlist")
    allowed = {
        "Dockerfile",
        ".dockerignore",
        "compose.yaml",
        "requirements.container.lock",
        "requirements.check.lock",
        "pyproject.toml",
        "Makefile",
        ".gitlab-ci.yml",
        ".gitlab/CODEOWNERS",
        ".gitlab/acceptance-baseline.json",
        ".gitlab/Dockerfile.tools",
        ".gitlab/Dockerfile.backup",
        ".gitlab/ci.sh",
        "main.py",
        "db_backup.py",
        "alembic.ini",
        "migrations/*.py",
        "migrations/versions/*.py",
        "html/*.html",
        "css/*.css",
        "scripts/*.py",
        "tests/*.py",
    }
    require(
        all(line[1:] in allowed for line in patterns if line.startswith("!")),
        "Build context contains a forbidden allowlist entry",
    )
    for filename in ("requirements.container.lock", "requirements.check.lock"):
        pins = [
            line
            for line in (root / filename).read_text().splitlines()
            if line and not line.startswith("#")
        ]
        require(bool(pins), f"{filename}: empty lock")
        require(
            all(re.fullmatch(r"[\w.-]+==[\w.]+ --hash=sha256:[a-f0-9]{64}", line) for line in pins),
            f"{filename}: exact versions and wheel hashes required",
        )
    print("Container source policy passed.")


if __name__ == "__main__":
    check_source()
