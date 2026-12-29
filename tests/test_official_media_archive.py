import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import official_media as official
import random_media as media


def png(color):
    out = io.BytesIO()
    Image.new("RGB", (40, 20), color).save(out, "PNG")
    return out.getvalue()


def card():
    return {"components": [{"type": 17, "components": [
        {"type": 9, "components": [{"type": 10, "content": "하나요 히요리"}],
         "accessory": {"type": 11, "media": {"url": "https://example.com/avatar"}}},
        {"type": 10, "content": "𝕏 X"},
        {"type": 12, "items": [{"media": {"url": "https://pbs.twimg.com/media/native.jpg"}}]},
        {"type": 10, "content": "-# 공식 채널"},
        {"type": 12, "items": [{"media": {"url": "https://example.com/banner"}}]},
    ]}]}


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name, value in (("MEDIA_ROOT", self.root),
                            ("MEDIA_INDEX", self.root / "index.json"),
                            ("MEDIA_LAST", self.root / "last_used.json")):
            p = patch.object(media, name, value)
            p.start()
            self.addCleanup(p.stop)

    def add(self, kind, color, source="x", group="hanayo"):
        with patch.object(official, "_download", return_value=(png(color), ".png")):
            return official.add_image(self.root, group, kind, source, "unused")

    def test_union_preserves_old_candidates_and_content_deduplication(self):
        old = self.root / "legacy.png"
        old.write_bytes(png("red"))
        media.MEDIA_INDEX.write_text(json.dumps({
            "hanayo": {"profile": [{"path": "legacy.png", "sha256": "old"}]}
        }))
        self.assertEqual(len(media._local_candidates("hanayo", "profile")), 1)
        p, first = self.add("profile", "green")
        self.assertTrue(first)
        q, duplicate = self.add("profile", "green", "youtube")
        self.assertEqual(p, q)
        self.assertFalse(duplicate)
        self.add("profile", "blue")
        self.assertEqual(len(media._local_candidates("hanayo", "profile")), 3)
        self.assertEqual(len(media._local_candidates("sakihane", "profile")), 0)
        self.assertTrue(old.is_file())

    def test_banner_pool_accumulates_without_overwriting(self):
        a, _ = self.add("banner", "red", "youtube")
        b, _ = self.add("banner", "blue")
        self.add("banner", "red")
        self.assertNotEqual(a, b)
        self.assertEqual(len(official.archive_candidates(self.root, "hanayo", "banner")), 2)
        self.assertTrue(a.is_file() and b.is_file())

    def test_failure_keeps_all_previous_images(self):
        p, _ = self.add("banner", "red")
        with patch.object(official, "x_urls", side_effect=ValueError("unavailable")), \
             patch.object(official, "_download", side_effect=ValueError("invalid")):
            official.refresh(self.root, {}, {"hanayo": "https://yt3.ggpht.com/test"})
        self.assertTrue(p.is_file())
        self.assertEqual(len(official.archive_candidates(self.root, "hanayo", "banner")), 1)

    def test_native_gallery_unmodified_and_fanart_not_inserted(self):
        self.add("profile", "red")
        self.add("banner", "blue")
        before = card()
        outgoing, chosen = media.prepare_official_payload(before)
        self.assertEqual(set(chosen[1]), {"profile", "banner"})
        parts = outgoing["components"][0]["components"]
        self.assertEqual(parts[2], before["components"][0]["components"][2])
        self.assertIn("attachment://abyss_profile", parts[0]["accessory"]["media"]["url"])
        self.assertIn("attachment://abyss_banner", parts[4]["items"][0]["media"]["url"])
        self.assertNotEqual(outgoing, before)

    def test_fanart_footer_is_kept_and_partial_attachment_supported(self):
        self.add("profile", "red")
        self.add("banner", "blue")
        before = card()
        before["components"][0]["components"][3]["content"] = "-# 🎨 FAN ART"
        outgoing, chosen = media.prepare_official_payload(before, allow_banner=False)
        self.assertEqual(set(chosen[1]), {"profile"})
        self.assertEqual(outgoing["components"][0]["components"][3:],
                         before["components"][0]["components"][3:])

    def test_banner_only_is_safe_when_profile_unavailable(self):
        self.add("banner", "blue")
        before = card()
        outgoing, chosen = media.prepare_official_payload(before)
        self.assertEqual(set(chosen[1]), {"banner"})
        self.assertEqual(outgoing["components"][0]["components"][0],
                         before["components"][0]["components"][0])

    def test_optional_images_do_not_consume_native_media_budget(self):
        self.add("profile", "red")
        self.add("banner", "blue")
        before = card()
        self.assertEqual(media.prepare_official_payload(before, max_bytes=1), (before, None))

    def test_unchanged_payload_without_archive(self):
        before = card()
        self.assertEqual(media.prepare_official_payload(before), (before, None))

    def test_x_cdn_kind_and_identity_constraints(self):
        self.assertTrue(official._valid_url("https://pbs.twimg.com/profile_banners/1/2", "x", "banner"))
        self.assertFalse(official._valid_url("https://pbs.twimg.com/media/x.jpg", "x", "banner"))
        self.assertFalse(official._valid_url("https://evil.test/profile_images/x.jpg", "x", "profile"))
        with patch.object(official.requests, "get") as get:
            response = get.return_value.__enter__.return_value
            response.status_code = 200
            response.json.return_value = {"code": 200, "user": {"screen_name": "another"}}
            with self.assertRaises(ValueError):
                official.x_urls("hanayo")
            response.json.return_value = {"code": 200, "user": {
                "screen_name": "HanayoHiyori",
                "avatar_url": "https://pbs.twimg.com/profile_images/1/a_normal.jpg",
                "banner_url": "https://pbs.twimg.com/profile_banners/1/2"}}
            self.assertEqual(official.x_urls("hanayo"), {
                "profile": "https://pbs.twimg.com/profile_images/1/a.jpg",
                "banner": "https://pbs.twimg.com/profile_banners/1/2"})


if __name__ == "__main__":
    unittest.main()
