#!/usr/bin/env python3
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path(".gitlab/acceptance-baseline.json")
REQUIRED = {
    ".dockerignore",
    ".gitlab-ci.yml",
    ".gitlab/CODEOWNERS",
    ".gitlab/Dockerfile.tools",
    ".gitlab/Dockerfile.backup",
    ".gitlab/ci.sh",
    "Dockerfile",
    "Makefile",
    "pyproject.toml",
    "requirements.check.lock",
    "requirements.container.lock",
    "scripts/ci_policy.py",
    "scripts/container_policy.py",
    "scripts/containers.py",
}


def digest(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def update(root=ROOT):
    names = REQUIRED | {
        path.relative_to(root).as_posix() for path in (root / "tests").glob("test_*.py")
    }
    manifest = {
        "schema": 1,
        "files": {name: digest(root / name) for name in sorted(names)},
    }
    path = root / MANIFEST
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def verify(root=ROOT):
    manifest = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    files = manifest["files"]
    issues = []
    if manifest.get("schema") != 1:
        issues.append("Unsupported acceptance baseline schema")
    missing_entries = REQUIRED - files.keys()
    if missing_entries:
        issues.append("Missing protected entries: " + ", ".join(sorted(missing_entries)))
    test_files = {path.relative_to(root).as_posix() for path in (root / "tests").glob("test_*.py")}
    if not test_files:
        issues.append("No test files found")
    missing_tests = test_files - files.keys()
    if missing_tests:
        issues.append("Tests absent from baseline: " + ", ".join(sorted(missing_tests)))
    for name, expected in sorted(files.items()):
        path = root / name
        if not path.is_file():
            issues.append(f"Protected file missing: {name}")
        elif digest(path) != expected:
            issues.append(f"Protected file changed: {name}")
    return issues


def main():
    issues = verify()
    report = ROOT / "reports" / "ci-policy.json"
    report.parent.mkdir(exist_ok=True)
    report.write_text(
        json.dumps({"passed": not issues, "issues": issues}, indent=2) + "\n",
        encoding="utf-8",
    )
    if issues:
        for issue in issues:
            print(issue)
        return 1
    print("Acceptance baseline passed.")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--update"]:
        update()
    elif len(sys.argv) == 1:
        raise SystemExit(main())
    else:
        raise SystemExit("Usage: python -m scripts.ci_policy [--update]")
