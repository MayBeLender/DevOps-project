#!/opt/python_server/.venv/bin/python3
import argparse
import hashlib
import json
import os
import shutil
import subprocess  # nosec B404
import tempfile
import uuid
from pathlib import Path

from scripts.container_policy import ROOT, check_source, require, validate_compose

REPORT = ROOT / "reports" / "container-check.json"
UP = ("up", "-d", "--wait", "--wait-timeout", "120", "--no-build", "app")
PG_ENV = 'export PGPASSWORD="$POSTGRES_PASSWORD"; '
PG_CONNECTION = '-h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'


def run(args, *, env=None, capture=False, input=None, stdout=None, stdin=None, timeout=900):
    # Callers use the resolved Docker executable and separate command arguments.
    return subprocess.run(  # nosec B603
        args,
        cwd=ROOT,
        env=env,
        check=True,
        shell=False,
        input=input,
        stdin=stdin,
        stdout=subprocess.PIPE if capture else stdout,
        timeout=timeout,
    )


class Compose:
    def __init__(self, project, env_file, overrides=None):
        self.docker = shutil.which("docker")
        if not self.docker:
            raise RuntimeError("Docker CLI is not installed. Full container-check cannot pass.")
        self.project = project
        self.env = {**os.environ, **(overrides or {})}
        self.command = [
            self.docker,
            "compose",
            "--project-name",
            project,
            "--env-file",
            str(env_file),
            "--file",
            str(ROOT / "compose.yaml"),
            "--profile",
            "tools",
        ]

    def __call__(self, *args, **kwargs):
        return run([*self.command, *args], env=self.env, **kwargs)

    def validate(self):
        result = self("config", "--format", "json", capture=True)
        validate_compose(json.loads(result.stdout), resolved=True)

    def sql(self, sql):
        result = self(
            "exec",
            "-T",
            "db",
            "sh",
            "-ec",
            PG_ENV + "exec psql " + PG_CONNECTION + " -X -v ON_ERROR_STOP=1 -At",
            input=sql.encode(),
            capture=True,
        )
        return result.stdout.decode().strip()

    def inspect(self, service):
        container = self("ps", "--all", "-q", service, capture=True).stdout.decode().strip()
        require(bool(container), f"Missing container: {service}")
        return json.loads(run([self.docker, "inspect", container], capture=True).stdout)[0]

    def image_id(self):
        return json.loads(
            run(
                [self.docker, "image", "inspect", self.env["APP_IMAGE"]],
                capture=True,
            ).stdout
        )[0]["Id"]


def source_fingerprint():
    files = [
        "Dockerfile",
        ".dockerignore",
        ".gitattributes",
        "compose.yaml",
        "Makefile",
        ".gitlab-ci.yml",
        ".gitlab/CODEOWNERS",
        ".gitlab/acceptance-baseline.json",
        ".gitlab/Dockerfile.tools",
        ".gitlab/Dockerfile.backup",
        ".gitlab/ci.sh",
        "requirements.container.lock",
        "requirements.check.lock",
        "pyproject.toml",
        "main.py",
        "db_backup.py",
        "alembic.ini",
    ]
    for folder in ("migrations", "tests", "scripts", "html", "css"):
        files.extend(
            str(path.relative_to(ROOT)).replace("\\", "/")
            for path in (ROOT / folder).rglob("*")
            if path.suffix in {".py", ".html", ".css"}
        )
    digest = hashlib.sha256()
    for filename in sorted(files):
        digest.update(filename.encode() + b"\0")
        digest.update((ROOT / filename).read_bytes() + b"\0")
    return digest.hexdigest()


def write_report(result):
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


def backup(compose, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as archive:
        compose(
            "exec",
            "-T",
            "db",
            "sh",
            "-ec",
            PG_ENV + "exec pg_dump " + PG_CONNECTION + " --format=custom --no-owner --no-acl",
            stdout=archive,
        )
    with path.open("rb") as archive:
        require(archive.read(5) == b"PGDMP", "Invalid PostgreSQL archive")


def restore(compose, path):
    with path.open("rb", buffering=0) as archive:
        require(archive.read(5) == b"PGDMP", "Expected a PostgreSQL custom-format archive")
        archive.seek(0)
        compose(
            "exec",
            "-T",
            "db",
            "sh",
            "-ec",
            PG_ENV
            + "exec pg_restore "
            + PG_CONNECTION
            + " --clean --if-exists --no-owner --no-acl --single-transaction --exit-on-error",
            stdin=archive,
        )


def verify_runtime(compose):
    for service in ("app", "db", "migrate"):
        info = compose.inspect(service)
        require(info["Config"]["User"].split(":")[0] not in {"", "0", "root"}, "Root container")
        limits = info["HostConfig"]
        require(limits["Memory"] > 0 and limits["NanoCpus"] > 0, "Resource limits not applied")
        require(limits["PidsLimit"] > 0 and limits["ReadonlyRootfs"], "Runtime policy not applied")
        if service == "db":
            require(not limits.get("PortBindings"), "Database port was published")
        if service in {"app", "db"}:
            require(info["State"]["Health"]["Status"] == "healthy", f"{service} is unhealthy")
    compose(
        "exec",
        "-T",
        "app",
        "python",
        "-c",
        "import os; from pathlib import Path; "
        "assert os.geteuid() != 0; "
        "assert not any(p.name.startswith('.env') or p.suffix == '.dump' "
        "for p in Path('.').rglob('*') if '.venv' not in p.parts)",
    )


def check_http(compose):
    compose(
        "exec",
        "-T",
        "app",
        "python",
        "-c",
        """
import http.client
import json

def request(method, path, body=None, cookie=None):
    conn = http.client.HTTPConnection('127.0.0.1', 8080, timeout=5)
    headers = {'Content-Type': 'application/json'}
    if cookie:
        headers['Cookie'] = cookie
    conn.request(method, path, json.dumps(body) if body else None, headers)
    response = conn.getresponse()
    result = response.status, response.getheader('Set-Cookie'), response.read()
    conn.close()
    return result

assert request('GET', '/ready')[0] == 200
assert request('GET', '/api/materials')[0] == 401
status, cookie, _ = request('POST', '/api/auth/login', {
    'workshop_code': 'container_probe', 'password': 'container-fixture'
})
assert status == 200 and cookie
status, _, body = request('GET', '/api/materials', cookie=cookie)
assert status == 200
assert any(row['name'] == 'container_probe_material' for row in json.loads(body)['data'])
assert request('POST', '/api/materials', {'quantity': -1}, cookie)[0] == 400
""",
    )


def check():
    write_report({"passed": False})
    check_source()
    fingerprint = source_fingerprint()
    project = "devops-check-" + uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory(prefix="devops-container-") as temporary:
        empty_env = Path(temporary) / "empty.env"
        empty_env.touch()
        compose = Compose(
            project,
            empty_env,
            {
                "DB_NAME": "workshops",
                "DB_USER": "workshops",
                "DB_PASSWORD": uuid.uuid4().hex,
                "APP_PORT": "0",
                "APP_BIND": "127.0.0.1",
                "APP_IMAGE": f"devops-app:{project}-baseline",
                "APP_REVISION": "baseline",
            },
        )
        run([compose.docker, "info"], capture=True, timeout=30)
        compose.validate()
        try:
            print("Building and starting the isolated acceptance stack.", flush=True)
            compose("build", "app", "checks")
            old_image = compose.image_id()
            compose(*UP)
            verify_runtime(compose)
            compose.sql("CREATE DATABASE test_container;")
            for command in (
                ("python", "-m", "ruff", "check", "."),
                ("python", "-m", "ruff", "format", "--check", "."),
                (
                    "python",
                    "-m",
                    "bandit",
                    "-r",
                    "main.py",
                    "db_backup.py",
                    "migrations",
                    "scripts",
                ),
                (),
            ):
                compose("run", "--rm", "--no-deps", "checks", *command)
            compose.sql("""
                INSERT INTO workshops(code, name, password)
                    VALUES ('container_probe', 'Container probe', 'container-fixture');
                INSERT INTO materials(workshop_id, name, unit, quantity)
                    SELECT id, 'container_probe_material', 'kg', 7
                    FROM workshops WHERE code = 'container_probe';
            """)
            probe = "SELECT quantity FROM materials WHERE name = 'container_probe_material';"
            require(compose.sql(probe) == "7", "Probe insert failed")
            check_http(compose)

            print("Checking data after container removal and recreation.", flush=True)
            compose("down")
            compose(*UP)
            require(compose.sql(probe) == "7", "Data lost after container recreation")

            print("Checking backup and restore with PostgreSQL tools inside db.", flush=True)
            archive = Path(temporary) / "probe.dump"
            backup(compose, archive)
            compose.sql("DELETE FROM materials WHERE name = 'container_probe_material';")
            require(compose.sql(probe) == "", "Probe delete failed")
            restore(compose, archive)
            require(compose.sql(probe) == "7", "Backup restore lost data")

            print("Checking a new image revision against the existing volume.", flush=True)
            compose.env.update(APP_IMAGE=f"devops-app:{fingerprint[:32]}", APP_REVISION=fingerprint)
            compose("build", "app")
            image_id = compose.image_id()
            require(image_id != old_image, "Image update did not create a new revision")
            compose(*UP)
            require(compose.sql(probe) == "7", "Data lost after image update")
            verify_runtime(compose)
            check_http(compose)

            print("Checking SIGTERM and clean exit.", flush=True)
            compose("stop", "--timeout", "20", "app")
            state = compose.inspect("app")["State"]
            require(state["ExitCode"] == 0 and not state["OOMKilled"], "App did not stop cleanly")
            require(source_fingerprint() == fingerprint, "Sources changed during container-check")
        finally:
            require(compose.project.startswith("devops-check-"), "Unsafe cleanup project")
            compose("down", "--volumes", "--remove-orphans", timeout=120)
        write_report(
            {
                "passed": True,
                "fingerprint": fingerprint,
                "image": compose.env["APP_IMAGE"],
                "image_id": image_id,
            }
        )
        print("container-check passed; the checked image is ready for container-up.")


def deployment(*, checked):
    env_file = ROOT / ".env.container"
    require(env_file.is_file(), "Create .env.container from .env.container.example first")
    overrides = {}
    if checked:
        require(REPORT.is_file(), "Run make container-check first")
        report = json.loads(REPORT.read_text())
        require(report.get("passed"), "container-check has not passed")
        require(
            report["fingerprint"] == source_fingerprint(), "Sources changed; run container-check"
        )
        overrides["APP_IMAGE"] = report["image"]
    compose = Compose("devops-project", env_file, overrides)
    compose.validate()
    if checked:
        require(compose.image_id() == report["image_id"], "Checked image has changed")
    return compose


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "up", "backup", "restore"))
    parser.add_argument("file", nargs="?", type=Path)
    args = parser.parse_args()
    if args.action == "check":
        check()
    elif args.action == "up":
        deployment(checked=True)(*UP)
    else:
        require(args.file is not None, "Archive path is required")
        compose = deployment(checked=args.action == "restore")
        if args.action == "backup":
            backup(compose, args.file)
        else:
            require(args.file.is_file(), "Backup archive does not exist")
            compose("stop", "app")
            restore(compose, args.file)
            compose(*UP)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Container operation failed: {error}") from None
