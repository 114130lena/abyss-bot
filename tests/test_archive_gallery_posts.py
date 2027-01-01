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

    def test_known_character_mismatch_hidden_without_deleting_source(self):
        from unittest.mock import patch
        from archive_store import import_state
        wrong_id="2121389082907754938"
        wrong_source="https://x.com/Sallyf4cel3ss/status/"+wrong_id
        digest="b"*64
        wrong="fanart_candidates/hanayo/"+digest+".jpg"
        copy="fanart_candidates/sakihane/"+digest+".jpg"
        variant="fanart_banners/hanayo/wrong.jpg"
        profile="fanart_profiles/hanayo/wrong.jpg"
        good="fanart_candidates/hanayo/good.jpg"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            media=root/"creator_media"
            for rel in (wrong,copy,variant,profile,good):
                actual=media/rel;actual.parent.mkdir(parents=True,exist_ok=True);actual.write_bytes(b"image")
            meta={"bad":{"post_url":"https://mobile.twitter.com/Sallyf4cel3ss/status/"+wrong_id+"/photo/1","group":"hanayo","artist":"@Sallyf4cel3ss","hashtag":"#hiyoriart_","cached_media":{"https://pbs.twimg.com/media/1":wrong},"banner_path":variant,"profile_path":profile},
                  "good":{"post_url":"https://x.com/Sallyf4cel3ss/status/123","group":"hanayo","artist":"@Sallyf4cel3ss","hashtag":"#hiyoriart_","cached_files":[good]}}
            (media/"fanart_discovery.json").write_text(json.dumps(meta))
            import_state(root)
            # Simulate an existing persisted gallery from before the fix.
            owner="a"*43
            with patch.object(g,"_blocked_post_keys",return_value=frozenset()):
                rows,_,_,_=g.gallery_page(root,"",0,"","new",False,{})
                self.assertIn("x:"+wrong_id,{item["key"] for item in rows})
                self.assertTrue(g.set_favorite(root,"x:"+wrong_id,True,owner))
                self.assertEqual(g.image_path(root,wrong),media/wrong)
            # No source record changed: policy revision alone must rebuild the SQL index.
            rows,_,total,_=g.gallery_page(root,"",0,"","new",False,{})
            self.assertEqual(total,1)
            self.assertEqual(rows[0]["paths"],[good])
            self.assertEqual(set(g.post_catalog(root)),{"x:123"})
            self.assertEqual(g.images(root)[1],1)
            for rel in (wrong,copy,variant,profile):
                self.assertIsNone(g.image_path(root,rel))
                self.assertTrue((media/rel).is_file())
            self.assertEqual(g.image_path(root,good),media/good)
            self.assertFalse(g.set_favorite(root,"x:"+wrong_id,True,owner))
            self.assertEqual(g.gallery_page(root,"",0,"","new",True,g.favorite_keys(root,owner))[2],0)
            self.assertNotIn(wrong_source,g.gallery(root))
            # Reimporting the original records cannot restore the blocked images.
            import_state(root)
            self.assertEqual(g.gallery_page(root,"",0,"hanayo","new",False,{})[2],1)
            self.assertEqual(g.gallery_page(root,wrong_id,0,"","new",False,{})[2],0)

    def test_blocked_post_not_cached_again(self):
        from unittest.mock import patch, Mock
        import fanart_candidate_cache as cache
        queue={"bad":{"group":"hanayo","post_url":"https://x.com/Sallyf4cel3ss/status/2121389082907754938",
                      "image_urls":["https://pbs.twimg.com/media/bad.jpg"]}}
        with patch.object(cache,"read",return_value=queue), patch.object(cache,"retrieve") as fetch, patch.object(cache,"write") as write:
            result=cache._run_locked(Mock(),set(),set())
        self.assertEqual(result["cached"],0)
        fetch.assert_not_called()
        write.assert_not_called()

    def test_sql_page_reuses_index_and_invalidates_on_data_change(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with closing(connect(root)) as db, db:
                for i in range(35):
                    db.execute("INSERT INTO images VALUES (?,?,?,1)",(f"hanayo/{i}.jpg",12,i))
            first,next_rows,total,page=g.gallery_page(root,"",0,"hanayo","new",False,{})
            self.assertEqual((len(first),len(next_rows),total,page),(15,15,35,0))
            with patch.object(g,"post_catalog",side_effect=AssertionError("unchanged index rebuilt")):
                second,_,total,page=g.gallery_page(root,"",1,"hanayo","new",False,{})
                self.assertEqual(second,next_rows)
                saved={first[0]["key"]:1}
                favorites,_,total,_=g.gallery_page(root,"",0,"","new",True,saved)
                self.assertEqual((favorites,total),([first[0]],1))
            with closing(connect(root)) as db, db:
                db.execute("UPDATE images SET available=0 WHERE relative_path='hanayo/34.jpg'")
            rows,_,total,_=g.gallery_page(root,"",0,"hanayo","new",False,{})
            self.assertEqual(total,34)
            self.assertNotIn(first[0]["key"],[x["key"] for x in rows])
            html=g.gallery(root)
            self.assertEqual(html.count("<article "),15)
            self.assertIn('id="gallery-next"',html)
            self.assertIn("size=320",html)
            self.assertIn("size=480",html)
            self.assertIn("IntersectionObserver",g.FAVORITE_SCRIPT)

    def test_thumbnail_sizes_and_only_obsolete_cache_pruned(self):
        import os
        from PIL import Image
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            original=root/"creator_media"/"hanayo"/"one.jpg"
            original.parent.mkdir(parents=True)
            Image.new("RGB",(1000,800),"red").save(original)
            st=original.stat()
            with closing(connect(root)) as db, db:
                db.execute("INSERT INTO images VALUES (?,?,?,1)",("hanayo/one.jpg",st.st_size,st.st_mtime_ns))
            with patch("resource_guard.memory_pressure",return_value=20):
                small=g.thumbnail(root,original,320)
                large=g.thumbnail(root,original,480)
            self.assertNotEqual(small,large)
            with Image.open(small) as im: self.assertEqual(max(im.size),320)
            with Image.open(large) as im: self.assertEqual(max(im.size),480)
            obsolete=small.parent/("a"*64+".webp")
            obsolete.write_bytes(b"obsolete")
            os.utime(obsolete,(1,1))
            os.utime(small,(1,1))
            self.assertEqual(g.prune_thumbnails(root,now=100000),1)
            self.assertTrue(small.exists())
            self.assertTrue(large.exists())
            self.assertTrue(original.exists())
            self.assertFalse(obsolete.exists())


    def test_mobile_navigation_keeps_filters_favorites_and_private_access(self):
        from html.parser import HTMLParser
        from urllib.parse import urlsplit,parse_qs
        class Links(HTMLParser):
            def __init__(self):
                super().__init__()
                self.links=[]
                self.ids=[]
            def handle_starttag(self,tag,attrs):
                a=dict(attrs)
                if "id" in a: self.ids.append(a["id"])
                if tag=="a" and a.get("href","").startswith("?"):
                    self.links.append((parse_qs(urlsplit(a["href"]).query,keep_blank_values=True),a))
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            page=g.gallery(root,query="artist",group="hanayo",sort="artist",favorites=True,owner="a"*43)
            parser=Links();parser.feed(page)
            self.assertIn("gallery-sidebar",parser.ids)
            self.assertIn("gallery-menu",parser.ids)
            self.assertIn("gallery-backdrop",parser.ids)
            self.assertEqual(parser.ids.count("favorite-count"),1)
            self.assertIn('aria-controls="gallery-sidebar"',page)
            self.assertIn('aria-expanded="false"',page)
            self.assertIn("로그아웃",page)
            self.assertIn("/fanart-archive/owner",page)
            self.assertIn('name="favorites" value="1"',page)
            self.assertIn('name="group" value="hanayo"',page)
            self.assertTrue(any(q["group"]==["sakihane"] and q["favorites"]==["1"] and q["sort"]==["artist"] and q["q"]==["artist"] and q["page"]==["0"] for q,a in parser.links))
            self.assertTrue(any(q["group"]==["hanayo"] and q["favorites"]==["0"] for q,a in parser.links))
            self.assertIn("grid-template-columns:repeat(2,minmax(0,1fr))",g.GALLERY_CSS)
            self.assertIn("abyss-ops-theme",g.FAVORITE_SCRIPT)
            self.assertIn("content.inert=active",g.FAVORITE_SCRIPT)
            self.assertIn("IntersectionObserver",g.FAVORITE_SCRIPT)
            self.assertIn("object-fit:contain",g.GALLERY_CSS)

    def test_h_square_brand_and_compatible_link(self):
        import image_upload_ui
        base=Path(__file__).resolve().parents[1]
        site=(base/"site/index.html").read_text()
        self.assertIn("<title>H² | 에이치 스퀘어</title>",site)
        self.assertIn('<div class="brand">H²<small>에이치 스퀘어</small>',site)
        self.assertIn('brand::before{content:"H²"',site)
        self.assertNotIn("어비스 운영센터",site)
        alias="https://abyss-youtube.duckdns.org/h-square/"
        self.assertIn(alias,g.login_page())
        self.assertIn(alias,image_upload_ui.PAGE)
        self.assertIn(alias,image_upload_ui.LOGIN)
        with tempfile.TemporaryDirectory() as tmp:
            gallery=g.gallery(tmp)
            self.assertIn(alias,gallery)
            self.assertIn("<title>H² · 팬아트</title>",gallery)
        proxy=(base/"scripts/configure_archive_proxy.py").read_text()
        self.assertIn("redir /h-square/ https://114130lena.github.io/abyss-bot/ 302",proxy)
        self.assertIn("handle_path /fanart-archive/*",proxy)

    def test_mobile_gallery_theme_matches_operations_center(self):
        site=(Path(__file__).resolve().parents[1]/"site/index.html").read_text()
        for token in ("--bg:#181a1e","--surface:#1e2025","--surface2:#26292f",
                      "--line:#383b42","--ink:#e7e9ed","--accent:#a7c9ef",
                      "--bg:#f5f5f6","--accent:#365f95"):
            self.assertIn(token,site)
            self.assertIn(token,g.GALLERY_CSS)
        self.assertIn('aria-controls="opsSidebar"',site)
        self.assertIn('id="mobileRoute"',site)
        self.assertIn('id="videoRows"',site)
        self.assertIn("routePage",site)
        self.assertIn("ops-drawer-ready",site)
