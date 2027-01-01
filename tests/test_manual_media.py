import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
import manual_media as m
import community_dashboard as hub
import official_media

def image(color="red"):
    buf=io.BytesIO()
    Image.new("RGB",(960,540),color).save(buf,"PNG")
    return buf.getvalue()

class UploadTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_creator_and_usage_isolation(self):
        sha, added=m.store(self.root,"hanayo","profile",image())
        self.assertTrue(added)
        self.assertEqual(m.store(self.root,"hanayo","profile",image()),(sha,False))
        self.assertEqual(len(official_media.archive_candidates(self.root,"hanayo","profile")),1)
        self.assertEqual(official_media.archive_candidates(self.root,"sakihane","profile"),[])
        self.assertEqual(m.entries(self.root,"hanayo","notification"),[])
        m.remove(self.root,"hanayo","profile",sha)
        self.assertEqual(m.entries(self.root,"hanayo","profile"),[])

    def test_hub_daily_choice_includes_original_and_uploads(self):
        one,_=m.store(self.root,"hanayo","hub",image())
        two,_=m.store(self.root,"hanayo","hub",image("blue"))
        huya,_=m.store(self.root,"sakihane","hub",image("green"))
        with patch.object(m.random.SystemRandom,"choice",return_value=m.HUB_ORIGINAL) as choose:
            self.assertIsNone(m.hub_image(self.root,"hanayo","2027-01-02"))
            self.assertEqual(set(choose.call_args.args[0]),{m.HUB_ORIGINAL,one,two})
        three,_=m.store(self.root,"hanayo","hub",image("yellow"))
        with patch.object(m.random.SystemRandom,"choice",side_effect=AssertionError("reroll")):
            self.assertIsNone(m.hub_image(self.root,"hanayo","2027-01-02"))
        with patch.object(m.random.SystemRandom,"choice",return_value=huya) as choose:
            self.assertEqual(m.hub_image(self.root,"sakihane","2027-01-03").stem,huya)
            self.assertEqual(set(choose.call_args.args[0]),{m.HUB_ORIGINAL,huya})
        with patch.object(m.random.SystemRandom,"choice",return_value=three) as choose:
            self.assertEqual(m.hub_image(self.root,"hanayo","2027-01-04").stem,three)
            self.assertEqual(set(choose.call_args.args[0]),{m.HUB_ORIGINAL,one,two,three})
        with patch.object(m.random.SystemRandom,"choice",side_effect=AssertionError("reroll")):
            self.assertEqual(m.hub_image(self.root,"hanayo","2027-01-04").stem,three)
        m.remove(self.root,"hanayo","hub",three)
        with patch.object(m.random.SystemRandom,"choice",return_value=one):
            self.assertEqual(m.hub_image(self.root,"hanayo","2027-01-04").stem,one)

    def test_immediate_override_for_either_creator_expires_at_midnight(self):
        from datetime import datetime, timedelta
        from unittest.mock import Mock
        day=datetime(2026,12,30,23,59,59,tzinfo=hub.KST)
        base=self.root/"creator_media"
        original_han,_=m.store(base,"hanayo","hub",image("red"))
        immediate,_=m.store(base,"sakihane","hub",image("green"))
        # First draw and an ordinary upload must not change the current cover.
        with patch.object(hub,"ROOT",self.root), patch.object(m.random.SystemRandom,"choice",return_value=original_han):
            self.assertEqual(hub._banner_uploads(day)["files[0]"][0],"community_hanayo.jpg")
            m.store(base,"hanayo","hub",image("blue"))
            self.assertEqual(hub._banner_uploads(day)["files[0]"][0],"community_hanayo.jpg")
            m.set_hub_override(base,"sakihane",immediate,day.date().isoformat())
            name, raw, mime=hub._banner_uploads(day)["files[0]"]
            self.assertEqual(name,"community_sakihane.jpg")
            self.assertEqual(raw,(base/"manual_uploads"/"sakihane"/"hub"/(immediate+".jpg")).read_bytes())
            self.assertEqual(m.hub_selected_id(base,"hanayo",day.date().isoformat()),original_han)
            self.assertEqual(m.hub_override(base,day.date().isoformat())[:2],("sakihane",immediate))
            env={"DISCORD_BOT_TOKEN":"dummy","CHZZK_CLIP_CHANNEL_ID":"111","CHZZK_CLIP_MESSAGE_ID":"222","CHZZK_CLIP_ENABLED":"0","COMMUNITY_DASHBOARD_CHANNEL_ID":"111","COMMUNITY_DASHBOARD_MESSAGE_ID":"222"}
            with patch.dict("os.environ",env), patch.object(hub,"STATE",self.root/"state.json"), patch.object(hub,"update_original",return_value="updated") as send:
                self.assertEqual(hub.sync_once(day,force=True)["status"],"updated")
                item=send.call_args.args[2]["components"][0]["components"][0]["items"][0]
                self.assertEqual(item["media"]["url"],"attachment://community_sakihane.jpg")
                self.assertEqual(item["description"],hub.NAMES["sakihane"])
        midnight=day+timedelta(seconds=1)
        self.assertIsNone(m.hub_override(base,midnight.date().isoformat()))
        with patch.object(hub,"ROOT",self.root), patch.object(m.random.SystemRandom,"choice",return_value=m.HUB_ORIGINAL) as draw:
            self.assertEqual(hub._banner_uploads(midnight)["files[0]"][0],hub._ERROR_IMAGES["sakihane"][1])
            self.assertIn(immediate,draw.call_args.args[0])
        # Deleting today's manual image invalidates the override safely.
        m.remove(base,"sakihane","hub",immediate)
        self.assertIsNone(m.hub_override(base,day.date().isoformat()))

    def test_invalid_upload_and_source(self):
        for args in [("../bad","profile",image()),("hanayo","invalid",image()),("hanayo","profile",b"bad"),("hanayo","guild",image())]:
            with self.assertRaises(ValueError): m.store(self.root,*args)
        with self.assertRaises(ValueError):m.store(self.root,"hanayo","guild",image(),"@artist","https://example.com/a")
        self.assertEqual(m.entries(self.root,"hanayo","guild"),[])

    def test_guild_separation_and_attribution(self):
        source="https://x.com/artist/status/123"
        sha,_=m.store(self.root,"sakihane","guild",image(),"@artist",source)
        entries=m.guild_candidates(self.root)
        self.assertEqual(entries[0][1]["group"],"sakihane")
        self.assertEqual(entries[0][1]["sha256"],sha)
        with self.assertRaises(ValueError):m.store(self.root,"sakihane","notification",image(),"@artist",source)

    def test_hub_attachment_filename_agrees(self):
        from datetime import datetime
        now=datetime(2026,12,30,12,tzinfo=hub.KST)
        sha,_=m.store(self.root/"creator_media","hanayo","hub",image())
        with patch.object(hub,"ROOT",self.root), patch.object(m.random.SystemRandom,"choice",return_value=sha):
            name, raw, mime=hub._banner_uploads(now)["files[0]"]
            payload=hub.render(now,banner_filename=name)
        self.assertEqual(mime,"image/jpeg")
        self.assertEqual(payload["components"][0]["components"][0]["items"][0]["media"]["url"],"attachment://"+name)

if __name__=="__main__":
    unittest.main()

class UploadHTTPTests(unittest.TestCase):
    def test_admin_auth_csrf_and_upload(self):
        import archive_gallery as gallery
        import hashlib,json,secrets,threading
        from http.client import HTTPConnection
        from urllib.parse import urlencode
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            salt=secrets.token_bytes(32)
            password="test-shared-gallery-123"
            config={"generation":secrets.token_hex(32),"salt":salt.hex(),
                    "digest":hashlib.pbkdf2_hmac("sha256",password.encode(),salt,600000).hex()}
            gallery.ATTEMPTS.clear();gallery.CLIENT_ATTEMPTS.clear()
            with patch.object(gallery,"ROOT",root), patch.object(gallery,"auth_config",return_value=config):
                server=gallery.ThreadingHTTPServer(("127.0.0.1",0),gallery.Handler)
                thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                def req(method,path,body=None,cookie="",origin=gallery.PUBLIC_ORIGIN,typ="application/octet-stream"):
                    conn=HTTPConnection("127.0.0.1",server.server_port,timeout=5)
                    headers={"Host":"127.0.0.1:18765","Origin":origin,"Cookie":cookie,"Content-Type":typ}
                    try:
                        conn.request(method,path,body,headers)
                        res=conn.getresponse()
                        return res.status,dict(res.getheaders()),res.read()
                    finally:conn.close()
                try:
                    url="/uploads/add?group=hanayo&kind=profile&permission=1"
                    self.assertEqual(req("POST",url,image())[0],401)
                    gallery_status,gallery_headers,_=req("POST","/login",urlencode({"password":password}),typ="application/x-www-form-urlencoded")
                    self.assertEqual(gallery_status,303)
                    gallery_cookie=gallery_headers["Set-Cookie"].split(";",1)[0]
                    # Same password; independently issued sessions, separate cookie scope.
                    self.assertEqual(req("POST",url,image(),gallery_cookie)[0],401)
                    status,headers,_=req("POST","/uploads/login",urlencode({"password":password}),typ="application/x-www-form-urlencoded")
                    self.assertEqual(status,303)
                    cookie=headers["Set-Cookie"].split(";",1)[0]
                    self.assertEqual(req("GET","/uploads",cookie=cookie)[0],200)
                    self.assertEqual(req("GET","/uploads/script.js",cookie=cookie)[0],200)
                    self.assertEqual(req("POST",url,image(),cookie,origin="https://example.com")[0],403)
                    self.assertEqual(req("POST",url,image(),cookie)[0],200)
                    self.assertEqual(req("POST",url+"&mode=immediate",image(),cookie)[0],400)
                    huburl="/uploads/add?group=sakihane&kind=hub&permission=1"
                    status,_,body=req("POST",huburl+"&mode=immediate",image("blue"),cookie)
                    self.assertEqual(status,200)
                    immediate=json.loads(body)["id"]
                    status,_,body=req("GET","/uploads/list?group=sakihane",cookie=cookie)
                    self.assertEqual(status,200)
                    self.assertTrue(next(i for i in json.loads(body)["hub"] if i["sha256"]==immediate)["current"])
                    self.assertEqual(req("POST",huburl+"&mode=plus",image("green"),cookie)[0],200)
                    _,_,body=req("GET","/uploads/list?group=sakihane",cookie=cookie)
                    items=json.loads(body)["hub"]
                    self.assertEqual(len(items),3)
                    self.assertTrue(next(i for i in items if i["sha256"]==immediate)["current"])
                    status,_,body=req("GET","/uploads/list?group=hanayo",cookie=cookie)
                    self.assertEqual(status,200)
                    items=json.loads(body)
                    self.assertEqual(items["hub"][0]["sha256"],m.HUB_ORIGINAL)
                    self.assertTrue(items["hub"][0]["original"])
                    self.assertEqual(req("GET","/uploads/image?group=hanayo&kind=hub&id=original",cookie=cookie)[0],200)
                    self.assertEqual(req("POST","/uploads/delete?group=hanayo&kind=hub&id=original",cookie=cookie)[0],400)
                    sha=items["profile"][0]["sha256"]
                    self.assertEqual(req("GET","/uploads/image?group=hanayo&kind=profile&id="+sha,cookie=cookie)[0],200)
                    self.assertEqual(req("GET","/uploads/image?group=sakihane&kind=profile&id="+sha,cookie=cookie)[0],404)
                    self.assertEqual(req("POST","/uploads/delete?group=hanayo&kind=profile&id="+sha,cookie=cookie)[0],200)
                    self.assertEqual(req("POST","/uploads/logout",cookie=cookie)[0],303)
                    self.assertEqual(req("POST",url,image(),cookie)[0],401)
                    self.assertTrue(gallery.valid_session(root,gallery_cookie.split("=",1)[1],config))
                finally:
                    server.shutdown();server.server_close();thread.join()
                    gallery.ATTEMPTS.clear();gallery.CLIENT_ATTEMPTS.clear()
