"""Catch silent startup regressions in configuration and fanart maintenance."""
import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class StartupIntegrityTests(unittest.TestCase):
    def test_dotenv_loaded_before_importing_modules_that_cache_settings(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertLess(source.index('load_dotenv(Path(os.getenv("BOT_DATA_DIR"'),
                        source.index("from cafe_notifier import check_cafe"))
        self.assertLess(source.index('load_dotenv(Path(os.getenv("BOT_DATA_DIR"'),
                        source.index("from resilience import load_json"))

    def test_orphan_cleanup_starts_under_worker_supervision(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('"FANART_WEEKLY_CLEANUP_ENABLED"', source)
        tree = ast.parse(source)
        workers = []
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call):
                continue
            kwargs = {kw.arg: kw.value for kw in call.keywords}
            target, args = kwargs.get("target"), kwargs.get("args")
            if not isinstance(target, ast.Name) or target.id != "run_worker" or not isinstance(args, ast.Tuple):
                continue
            if len(args.elts) not in (3, 4):
                continue
            name, callback, interval = args.elts[:3]
            if isinstance(name, ast.Constant) and name.value == "팬아트 저장 공간 보호":
                self.assertIsInstance(callback, ast.Name)
                self.assertEqual(callback.id, "cleanup_fanart_cache")
                self.assertIsInstance(interval, ast.Constant)
                self.assertEqual(interval.value, 3600)
                if len(args.elts) == 4:
                    delay = args.elts[3]
                    self.assertIsInstance(delay, ast.Constant)
                    self.assertTrue(0 <= delay.value < 3600)
                workers.append(call)
        self.assertEqual(len(workers), 1)


if __name__ == "__main__":
    unittest.main()
