#!/opt/python_server/.venv/bin/python3
import http.client
import os
import runpy
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests.support import main, make_handler

ROOT = Path(__file__).resolve().parents[1]


class ContainerRuntimeTests(unittest.TestCase):
    def test_readiness_checks_database_and_migrated_schema(self):
        connection = MagicMock()
        handler = make_handler()
        with patch.object(main, "db_connect") as connect:
            connect.return_value.__enter__.return_value = connection
            handler.ready()
        connection.execute.assert_called_once_with("SELECT 1 FROM workshops LIMIT 1")
        handler.json.assert_called_once_with({"status": "ok"})

    def test_readiness_is_unavailable_without_database(self):
        handler = make_handler()
        with patch.object(main, "db_connect", side_effect=RuntimeError("private database details")):
            handler.ready()
        handler.json.assert_called_once_with({"status": "unavailable"}, 503)

    def test_readiness_is_unavailable_without_migrations(self):
        handler = make_handler()
        with patch.object(main, "db_connect") as connect:
            connect.return_value.__enter__.return_value.execute.side_effect = RuntimeError("schema")
            handler.ready()
        handler.json.assert_called_once_with({"status": "unavailable"}, 503)

    def test_environment_takes_priority_over_dotenv(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shutil.copyfile(ROOT / "main.py", root / "main.py")
            (root / ".env").write_text("HOST=dotenv-host\nPORT=9999\n")
            with patch.dict(os.environ, {"HOST": "environment-host", "PORT": "8123"}):
                settings = runpy.run_path(str(root / "main.py"))
        self.assertEqual(settings["HOST"], "environment-host")
        self.assertEqual(settings["PORT"], 8123)

    @unittest.skipIf(os.name == "nt", "Windows does not deliver POSIX SIGTERM; tested in container")
    def test_sigterm_stops_http_server_with_zero_exit(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        process = subprocess.Popen(
            [sys.executable, "main.py"],
            cwd=ROOT,
            env={**os.environ, "HOST": "127.0.0.1", "PORT": str(port)},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                try:
                    connection.request("GET", "/health")
                    if connection.getresponse().status == 200:
                        break
                except OSError:
                    time.sleep(0.05)
                finally:
                    connection.close()
            else:
                self.fail("HTTP server did not start")
            process.send_signal(signal.SIGTERM)
            output, _ = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, output.decode())
            self.assertIn(b"Server closed", output)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
