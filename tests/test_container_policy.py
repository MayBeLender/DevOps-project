#!/opt/python_server/.venv/bin/python3
import copy
import unittest
from unittest.mock import patch

import yaml

from scripts.container_policy import ROOT, check_source, validate_compose
from scripts.containers import deployment


class ContainerPolicyTests(unittest.TestCase):
    def setUp(self):
        self.config = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))

    def test_repository_configuration_passes(self):
        check_source()

    def test_forbidden_container_settings_are_rejected(self):
        changes = (
            ("app", "user", "0:0"),
            ("app", "image", "devops-app:latest"),
            ("app", "privileged", True),
            ("app", "healthcheck", {"disable": True}),
            ("app", "healthcheck", {"test": ["NONE"]}),
            ("db", "ports", [{"target": 5432, "published": "5432"}]),
            ("db", "image", "postgres:17.12-bookworm"),
            ("db", "mem_limit", 0),
            ("db", "networks", ["frontend", "backend"]),
            ("app", "environment", {"DB_PASSWORD": "embedded-test-value"}),
            ("app", "cap_add", ["SYS_ADMIN"]),
        )
        for service, key, value in changes:
            with self.subTest(service=service, key=key):
                config = copy.deepcopy(self.config)
                config["services"][service][key] = value
                with self.assertRaises(ValueError):
                    validate_compose(config)

    def test_deployment_requires_successful_check_before_docker_call(self):
        with (
            patch("pathlib.Path.is_file", return_value=True),
            patch("pathlib.Path.read_text", return_value='{"passed": false}'),
            patch("scripts.containers.Compose") as compose,
        ):
            with self.assertRaisesRegex(ValueError, "has not passed"):
                deployment(checked=True)
            compose.assert_not_called()

    def test_changed_sources_invalidate_successful_check(self):
        with (
            patch("pathlib.Path.is_file", return_value=True),
            patch("pathlib.Path.read_text", return_value='{"passed": true, "fingerprint": "old"}'),
            patch("scripts.containers.source_fingerprint", return_value="new"),
            patch("scripts.containers.Compose") as compose,
        ):
            with self.assertRaisesRegex(ValueError, "Sources changed"):
                deployment(checked=True)
            compose.assert_not_called()
