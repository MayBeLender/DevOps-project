#!/opt/python_server/.venv/bin/python3
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import db_backup


class BackupCliTests(unittest.TestCase):
    def test_backup_uses_environment_credentials_and_separate_file_argument(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".env").write_text("DB_PASSWORD=dotenv-test-value\n")
            archive = root / "backup with spaces.dump"
            settings = {
                "DB_HOST": "test-db",
                "DB_NAME": "test_database",
                "DB_USER": "test_user",
                "DB_PASSWORD": "environment-test-value",
            }
            with (
                patch.object(db_backup, "__file__", str(root / "db_backup.py")),
                patch.dict(os.environ, settings),
                patch("sys.argv", ["db_backup.py", "backup", str(archive)]),
                patch.object(db_backup.shutil, "which", return_value="/trusted/pg_dump"),
                patch.object(db_backup.subprocess, "run", return_value=Mock(returncode=0)) as run,
            ):
                self.assertEqual(db_backup.main(), 0)
            command = run.call_args.args[0]
            self.assertEqual(command[0], "/trusted/pg_dump")
            self.assertEqual(command[-2:], ["--file", str(archive)])
            self.assertEqual(run.call_args.kwargs["env"]["PGPASSWORD"], settings["DB_PASSWORD"])
            self.assertIs(run.call_args.kwargs["shell"], False)

    def test_missing_database_settings_fail_before_starting_client(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(db_backup, "load_dotenv"),
            patch("sys.argv", ["db_backup.py", "backup", "test.dump"]),
            patch.object(db_backup.subprocess, "run") as run,
        ):
            with self.assertRaises(SystemExit) as error:
                db_backup.main()
            self.assertEqual(error.exception.code, 2)
            run.assert_not_called()
