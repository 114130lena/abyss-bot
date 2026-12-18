"""Ensure GitHub Secret -> production .env installation is atomic and private."""
import importlib.util
import os
import stat
import tempfile
import unittest
from pathlib import Path

HELPER = Path(__file__).resolve().parents[1] / "scripts" / "configure_groq_env.py"
SPEC = importlib.util.spec_from_file_location("configure_groq_env", HELPER)
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class GroqSecretInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.file = Path(self.tmp.name) / ".env"
        self.file.write_text("DISCORD_BOT_TOKEN=existing_value\nNOTICE_AI_ENABLED=0\n", encoding="utf-8")
        self.secret = "gsk_" + "z" * 40

    def tearDown(self):
        self.tmp.cleanup()

    def test_existing_settings_preserved_and_private_permissions(self):
        module.install({"GROQ_API_KEY": self.secret, "NOTICE_AI_ENABLED": "1"}, self.file)
        text = self.file.read_text(encoding="utf-8")
        self.assertIn("DISCORD_BOT_TOKEN=existing_value", text)
        self.assertIn("GROQ_API_KEY=" + self.secret, text)
        self.assertIn("NOTICE_AI_ENABLED=1\n", text)
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(len(list(self.file.parent.glob(".env.groq.*"))), 0)

    def test_idempotent_and_duplicate_keys_removed(self):
        self.file.write_text("GROQ_API_KEY=old\nNOTICE_AI_ENABLED=0\nGROQ_API_KEY=other\n", encoding="utf-8")
        values = {"GROQ_API_KEY": self.secret, "NOTICE_AI_ENABLED": "1"}
        module.install(values, self.file)
        module.install(values, self.file)
        lines = self.file.read_text().splitlines()
        self.assertEqual(sum(s.startswith("GROQ_API_KEY=") for s in lines), 1)
        self.assertEqual(sum(s.startswith("NOTICE_AI_ENABLED=") for s in lines), 1)

    def test_bad_key_never_changes_environment(self):
        original = self.file.read_text()
        for key in ("", "bad" * 20, "gsk_abc\nDISCORD_BOT_TOKEN=stolen", "gsk_" + "a" * 260):
            with self.subTest(key_length=len(key)):
                with self.assertRaises(ValueError):
                    module.install({"GROQ_API_KEY": key, "NOTICE_AI_ENABLED": "1"}, self.file)
                self.assertEqual(self.file.read_text(), original)

    def test_disabled_or_unexpected_input_rejected(self):
        for values in (
            {"GROQ_API_KEY": self.secret, "NOTICE_AI_ENABLED": "0"},
            {"GROQ_API_KEY": self.secret},
            {"GROQ_API_KEY": self.secret, "NOTICE_AI_ENABLED": "1", "EXTRA": "value"},
            [],
        ):
            with self.subTest(values_type=type(values).__name__):
                with self.assertRaises(ValueError):
                    module.install(values, self.file)

    def test_refuses_symlink(self):
        real = Path(self.tmp.name) / "real.env"
        real.write_text("EXISTING=1\n")
        self.file.unlink()
        self.file.symlink_to(real)
        with self.assertRaises(ValueError):
            module.install({"GROQ_API_KEY": self.secret, "NOTICE_AI_ENABLED": "1"}, self.file)
        self.assertEqual(real.read_text(), "EXISTING=1\n")


if __name__ == "__main__":
    unittest.main()
