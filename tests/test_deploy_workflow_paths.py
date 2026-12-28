"""Guard against remote deployment using non-staged Python files.

The bot runs on an Ubuntu host without git pull: new files must be
scp-uploaded, compiled from staging, then copied into production.
"""
import unittest
from pathlib import Path

WORKFLOW = (Path(__file__).resolve().parents[1] /
            ".github" / "workflows" / "deploy.yml")


class DeployWorkflowTests(unittest.TestCase):
    def test_every_uploaded_runtime_module_is_compiled_and_activated_from_staging(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        root = WORKFLOW.parents[2]
        manifest = (root / "runtime_files.txt").read_text(encoding="utf-8").splitlines()
        self.assertGreater(len(manifest), 20)
        self.assertEqual(len(manifest), len(set(Path(item).name for item in manifest)))
        for item in manifest:
            self.assertRegex(item, r"^(scripts/)?[a-zA-Z0-9_]+\.(py|txt|png|webp)$")
            self.assertTrue((root / item).is_file(), item)
        for required in ("main.py","cafe_notifier.py","twitter_notifier.py","requirements.txt",
                         "scripts/creator_public_metrics.py","scripts/creator_home_summary.py"):
            self.assertIn(required, manifest)
        self.assertIn('mapfile -t runtime_sources < runtime_files.txt', source)
        self.assertIn('"${runtime_sources[@]}" runtime_files.txt', source)
        self.assertIn('mapfile -t runtime_sources < .deploy-staging/runtime_files.txt', source)
        self.assertIn('staged_python+=(".deploy-staging/$module")', source)
        self.assertIn('"$BOT_PY" -m py_compile "${staged_python[@]}"', source)
        self.assertIn('cp ".deploy-staging/$module" .', source)
        self.assertIn('"${runtime_files[@]}" > "$backup_dir/runtime-manifest.txt"', source)
        self.assertIn('mapfile -t runtime_files < "$backup_dir/runtime-manifest.txt"', source)
        self.assertIn('cp "$backup_dir/$module" .; else rm -f "$module"', source)
        self.assertNotIn('cp .deploy-staging/main.py', source)

    def test_shell_run_blocks_never_escape_yaml_indentation(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        inside = False
        for index, line in enumerate(source.splitlines(), 1):
            if line.startswith("        run: |"):
                inside = True
                continue
            if inside and (line.startswith("      - name:") or line == "  release:"):
                inside = False
            if not inside or not line.strip():
                continue
            self.assertTrue(line.startswith("          "),
                            "Workflow shell escaped YAML block at line %d: %r" % (index, line))

    def test_release_is_gated_on_successful_main_deployment(self):
        source = WORKFLOW.read_text(encoding="utf-8").split("\n  release:",1)[1]
        self.assertIn("needs: deploy", source)
        self.assertIn("needs.deploy.result == 'success'", source)
        self.assertIn("github.ref == 'refs/heads/main'", source)
        self.assertIn('gh release view "$tag"', source)
        self.assertIn('gh release create "$tag" --target "$GITHUB_SHA"', source)
        self.assertNotIn("git tag -f", source)

    def test_search_regression_is_actually_discovered(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("-p 'test_fanart_fx_search.py' -v", source)
        self.assertNotIn("test_fanart_fx_search.py fanart_weekly_cleanup.py", source)

    def test_production_result_is_published_as_commit_status(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("statuses: write", source)
        self.assertIn("if: always()", source)
        self.assertIn('context="abyss/production-banner"', source)
        self.assertIn('context="abyss/banner-provenance/$provenance_status"', source)

    def test_production_health_probe_uses_actual_dotenv_settings(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        health = source.split("Capture redacted runtime health after deployment", 1)[1]
        health = health.split("Upload redacted health report", 1)[0]
        self.assertIn('load_dotenv("/home/ubuntu/chzzk-bot/.env")', health)
        self.assertLess(health.index("load_dotenv("), health.index("from health_monitor import snapshot"))

    def test_live_banner_card_is_verified_after_restart(self):
        source = WORKFLOW.read_text(encoding="utf-8")
        self.assertLess(source.index('sudo systemctl restart chzzk-bot'),
                        source.index("BANNER_INFO_LIVE_VERIFIED"))
        self.assertIn('if status not in ("updated", "up_to_date"):', source)


if __name__ == "__main__":
    unittest.main()
