"""Catch mismatched staging paths which silently block production deploys."""
import pathlib
import re
import unittest

DEPLOY = pathlib.Path(__file__).resolve().parents[1] / ".github/workflows/deploy.yml"

class WorkflowStagingTests(unittest.TestCase):
    def test_new_runtime_files_compile_from_staging(self):
        source = DEPLOY.read_text(encoding="utf-8")
        manifest=(DEPLOY.parents[2]/"runtime_files.txt").read_text(encoding="utf-8").splitlines()
        self.assertIn("chzzk_clip_digest.py",manifest)
        self.assertIn("discord_message_sync.py",manifest)
        self.assertIn('staged_python+=(".deploy-staging/$module")',source)
        self.assertIn('"$BOT_PY" -m py_compile "${staged_python[@]}"',source)
        self.assertIn("'test_fanart_vision.py' -v", source)
        self.assertNotIn("'test_fanart_vision.py chzzk_clip_digest.py discord_message_sync.py'", source)

    def test_runtime_modules_are_uploaded_and_deployed(self):
        source = DEPLOY.read_text(encoding="utf-8")
        manifest=(DEPLOY.parents[2]/"runtime_files.txt").read_text(encoding="utf-8").splitlines()
        for name in ("chzzk_clip_digest.py", "discord_message_sync.py"):
            self.assertIn(name,manifest)
        self.assertIn('"${runtime_sources[@]}" runtime_files.txt',source)
        self.assertIn('cp ".deploy-staging/$module" .',source)
        self.assertIn('mapfile -t runtime_files < "$backup_dir/runtime-manifest.txt"',source)

if __name__ == "__main__":
    unittest.main()
