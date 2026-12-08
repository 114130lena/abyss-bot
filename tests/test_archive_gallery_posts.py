import json
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
import archive_gallery as g
from archive_store import connect

class GalleryPostsTests(unittest.TestCase):
    def test_posts_and_favorites(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            owner="a"*43
            one="fanart_candidates/hanayo/one.jpg"
            two="fanart_candidates/sakihane/two.jpg"
            variant="fanart_banners/hanayo/one.jpg"
            with closing(connect(root)) as db, db:
                for p in (one,two,variant):
                    actual=root/"creator_media"/p
                    actual.parent.mkdir(parents=True,exist_ok=True)
                    actual.write_bytes(b"test")
                    db.execute("INSERT INTO images VALUES (?,?,?,1)",(p,12,100))
                for idx,item in enumerate((
                    {"post_url":"https://x.com/artist/status/123","group":"hanayo","artist":"@artist","cached_files":[one],"banner_path":variant},
                    {"post_url":"https://twitter.com/artist/status/123/photo/2","group":"sakihane","cached_files":[two]},
                )):
                    db.execute("INSERT INTO records VALUES (?,?,?,?)",("media:fanart_discovery.json",str(idx),json.dumps(item),"now"))
            posts=g.post_catalog(root)
            self.assertEqual(len(posts),1)
            post=posts["x:123"]
            self.assertEqual(set(post["paths"]),{one,two})
            self.assertEqual(post["groups"],{"hanayo","sakihane"})
            self.assertTrue(g.set_favorite(root,"x:123",True,owner))
            self.assertTrue(g.set_favorite(root,"x:123",True,owner))
            self.assertEqual(len(g.favorite_keys(root,owner)),1)
            self.assertIn("사진 2장",g.gallery(root,favorites=True,owner=owner))
            self.assertTrue(g.set_favorite(root,"x:123",False,owner))
            self.assertEqual(g.favorite_keys(root,owner),{})
            self.assertFalse(g.set_favorite(root,"x:999",True,owner))
