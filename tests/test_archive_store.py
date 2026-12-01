import tempfile
import unittest
import json
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
import archive_store as a
import resource_guard as r

class ArchiveTests(unittest.TestCase):
    def test_import_idempotent_and_preserve_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            media=root/'creator_media'
            media.mkdir()
            (media/'sample.jpg').write_bytes(b'original')
            source=root/'notice_schedule_state.json'
            source.write_text(json.dumps({'hanayo:2026-12-02:unspecified':{'status':'scheduled'}}))
            original=source.read_bytes()
            a.import_state(root)
            a.import_state(root)
            with closing(a.connect(root)) as db:
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
                self.assertEqual(db.execute('SELECT count(*) FROM records').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM images').fetchone()[0],1)
            self.assertEqual(source.read_bytes(),original)
            self.assertEqual((media/'sample.jpg').read_bytes(),b'original')
    def test_quality(self):
        with tempfile.TemporaryDirectory() as tmp:
            for v in (1,2,3,100):
                a.quality('cafe','source_lag',v,tmp)
            result=a.quality_summary(tmp)[0]
            self.assertEqual(result['samples'],4)
            self.assertEqual(result['p95'],100)
            self.assertEqual(result['p99'],100)
    def test_resource_limits(self):
        with patch.object(r,'memory_pressure',return_value=90),patch.object(r,'cpu_pressure',return_value=10):
            self.assertFalse(r.allow_background())
        with patch.object(r,'memory_pressure',return_value=30),patch.object(r,'cpu_pressure',return_value=90):
            self.assertFalse(r.allow_background())
        with patch.object(r,'memory_pressure',return_value=30),patch.object(r,'cpu_pressure',return_value=10):
            self.assertTrue(r.allow_background())
    def test_public_summary_excludes_private_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            a.put_record('replay','1',{'title':'test','private_path':'secret'},tmp)
            self.assertNotIn('secret',json.dumps(a.public_summary(tmp)))
