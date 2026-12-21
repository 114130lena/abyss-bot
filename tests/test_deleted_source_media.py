"""Offline regressions for unavailable X source images and preserved files."""
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests
from PIL import Image

import resilience


PHOTO = "https://pbs.twimg.com/media/first.jpg"
SECOND = "https://pbs.twimg.com/media/second.jpg"


def image_bytes():
    stream = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(stream, "PNG")
    return stream.getvalue()


def card(*urls):
    return {"components": [{"type": 17, "components": [
        {"type": 10, "content": "원본 게시물 https://x.com/artist/status/42"},
        {"type": 12, "items": [{"media": {"url": url}} for url in urls]},
        {"type": 10, "content": "footer"}]}]}


class Response:
    headers = {"Content-Type": "image/png"}

    def __init__(self, status=200, raw=None):
        self.status_code = status
        self.raw = image_bytes() if raw is None else raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError("source unavailable", response=self)

    def iter_content(self, _):
        yield self.raw


class DeletedSourceMediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        patcher = patch.object(resilience, "BASE_DIR", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        disk = patch("shutil.disk_usage", return_value=SimpleNamespace(
            total=20 * 1024**3, used=5 * 1024**3, free=15 * 1024**3))
        disk.start()
        self.addCleanup(disk.stop)

    def test_download_is_preserved_and_recovered_when_source_disappears(self):
        payload = card(PHOTO)
        with patch.object(resilience.requests, "get", return_value=Response()):
            first = resilience._collect_x_image_attachments(payload)
        self.assertEqual(len(first), 1)
        self.assertEqual(resilience._x_image_cache_path(PHOTO).read_bytes(), image_bytes())
        new = card(PHOTO)
        with patch.object(resilience.requests, "get", return_value=Response(404)):
            second = resilience._collect_x_image_attachments(new)
        self.assertEqual(first, second)
        self.assertIn("attachment://abyss_x_media_0.png", str(new))

    def test_deleted_image_without_cache_replaces_empty_gallery(self):
        payload = card(PHOTO)
        with patch.object(resilience.requests, "get", return_value=Response(410)):
            self.assertEqual(resilience._collect_x_image_attachments(payload), [])
        self.assertIn("원본 이미지 확인 불가", str(payload))
        self.assertNotIn(PHOTO, str(payload))
        self.assertIn("https://x.com/artist/status/42", str(payload))
        self.assertIn("footer", str(payload))

    def test_partial_gallery_preserves_remaining_photo(self):
        payload = card(PHOTO, SECOND)
        with patch.object(resilience.requests, "get", side_effect=lambda url, **kw:
                          Response(404 if url == PHOTO else 200)):
            files = resilience._collect_x_image_attachments(payload)
        self.assertEqual(len(files), 1)
        self.assertIn("attachment://abyss_x_media_1.png", str(payload))
        self.assertNotIn(PHOTO, str(payload))
        self.assertIn("원본 이미지 확인 불가", str(payload))

    def test_transient_error_preserves_remote_reference_and_metadata(self):
        for status in (403, 429, 503):
            with self.subTest(status=status):
                payload = card(PHOTO)
                with patch.object(resilience.requests, "get", return_value=Response(status)):
                    self.assertEqual(resilience._collect_x_image_attachments(payload), [])
                self.assertIn(PHOTO, str(payload))
                self.assertNotIn("원본 이미지 확인 불가", str(payload))

    def test_corrupt_cache_is_never_uploaded(self):
        path = resilience._x_image_cache_path(PHOTO)
        path.parent.mkdir()
        path.write_bytes(b"not an image")
        with patch.object(resilience.requests, "get", return_value=Response(404)):
            self.assertEqual(resilience._collect_x_image_attachments(card(PHOTO)), [])

    def test_storage_error_does_not_block_attachment(self):
        with patch("shutil.disk_usage", side_effect=OSError("disk busy")), \
             patch.object(resilience.requests, "get", return_value=Response()):
            self.assertEqual(len(resilience._collect_x_image_attachments(card(PHOTO))), 1)

    def test_selected_fanart_cache_recovers_exact_url_only(self):
        import fanart_discovery
        base = self.root / "creator_media"
        relative = "fanart_candidates/hanayo/cached.png"
        path = base / relative
        path.parent.mkdir(parents=True)
        path.write_bytes(image_bytes())
        with patch.object(fanart_discovery, "BASE", base), \
             patch.object(resilience.requests, "get", return_value=Response(404)):
            files = resilience._collect_x_image_attachments(card(PHOTO, SECOND), {PHOTO: relative})
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0][1], image_bytes())


if __name__ == "__main__":
    unittest.main()
