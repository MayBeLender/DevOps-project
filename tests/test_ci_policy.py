import json
import shutil
import tempfile
import unittest
from pathlib import Path

from scripts.ci_policy import MANIFEST, ROOT, verify


class AcceptancePolicyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / MANIFEST.parent).mkdir()
        shutil.copy2(ROOT / MANIFEST, self.root / MANIFEST)
        baseline = json.loads((ROOT / MANIFEST).read_text(encoding="utf-8"))
        for name in baseline["files"]:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)

    def test_current_baseline_passes(self):
        self.assertEqual(verify(self.root), [])

    def test_deleting_a_test_is_detected(self):
        (self.root / "tests/test_backup_cli.py").unlink()
        self.assertIn("Protected file missing: tests/test_backup_cli.py", verify(self.root))

    def test_disabling_a_pipeline_check_is_detected(self):
        pipeline = self.root / ".gitlab-ci.yml"
        pipeline.write_text(
            pipeline.read_text(encoding="utf-8").replace("stage: test", "stage: build")
        )
        self.assertIn("Protected file changed: .gitlab-ci.yml", verify(self.root))

    def test_weakening_an_analyzer_rule_is_detected(self):
        config = self.root / "pyproject.toml"
        config.write_text(
            config.read_text(encoding="utf-8").replace("line-length = 100", "line-length = 1000")
        )
        self.assertIn("Protected file changed: pyproject.toml", verify(self.root))
