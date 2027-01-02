import hashlib
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from http.client import HTTPConnection
from urllib.parse import urlencode
import archive_gallery as gallery

class GalleryAuthTests(unittest.TestCase):
    def test_live_state_token_tracks_only_session_transitions(self):
        import json
        from scripts.creator_public_metrics import CREATORS
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            cid=CREATORS["hanayo"][0]
            self.assertIsNone(gallery.live_state_token(root, CREATORS))
            path=root/"live_state.json"
            closed={cid:{"status":"CLOSED","live_id":"","open_date":""}}
            path.write_text(json.dumps(closed))
            before=gallery.live_state_token(root, CREATORS)
            path.write_text(json.dumps({cid:{**closed[cid],"unrelated":"changed"}}))
            self.assertEqual(before,gallery.live_state_token(root, CREATORS))
            path.write_text(json.dumps({cid:{"status":"OPEN","live_id":"123","open_date":"2027-01-02 18:00:00"}}))
            self.assertNotEqual(before,gallery.live_state_token(root, CREATORS))

    def test_login_rate_isolated_per_client(self):
        gallery.ATTEMPTS.clear(); gallery.CLIENT_ATTEMPTS.clear()
        try:
            for _ in range(6):
                self.assertFalse(gallery.verify_password("",{},"192.0.2.1"))
            self.assertIsNone(gallery.verify_password("",{},"192.0.2.1"))
            self.assertFalse(gallery.verify_password("",{},"192.0.2.2"))
            self.assertEqual(gallery.login_client("192.0.2.1","192.0.2.2"),"192.0.2.1")
            self.assertEqual(gallery.login_client("127.0.0.1","192.0.2.2"),"192.0.2.2")
        finally:
            gallery.ATTEMPTS.clear(); gallery.CLIENT_ATTEMPTS.clear()

    def test_password_only_and_session_revocation(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            salt=secrets.token_bytes(32)
            password="example-test-secret"
            config={"salt":salt.hex(),"digest":hashlib.pbkdf2_hmac("sha256",password.encode(),salt,600000).hex(),"generation":secrets.token_hex(32)}
            gallery.ATTEMPTS.clear(); gallery.CLIENT_ATTEMPTS.clear()
            with patch.object(gallery,"ROOT",root), patch.object(gallery,"auth_config",return_value=config):
                server=gallery.ThreadingHTTPServer(("127.0.0.1",0),gallery.Handler)
                thread=threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                def request(method,path,body=None,cookie=None,origin=None):
                    client=HTTPConnection("127.0.0.1",server.server_port,timeout=5)
                    headers={"Host":"127.0.0.1:18765"}
                    if body is not None: headers["Content-Type"]="application/x-www-form-urlencoded"
                    if origin: headers["Origin"]=origin
                    if cookie: headers["Cookie"]=cookie
                    try:
                        client.request(method,path,body=body,headers=headers)
                        response=client.getresponse()
                        return response.status,dict(response.getheaders()),response.read().decode("utf-8")
                    finally:
                        client.close()
                try:
                    status,headers,body=request("GET","/")
                    self.assertEqual(status,200)
                    self.assertIn('name="password"',body)
                    self.assertNotIn('name="username"',body)
                    self.assertNotIn("WWW-Authenticate",headers)
                    public_status,public_headers,public_body=request("GET","/creator-live.json",origin=gallery.LIVE_STATS_ORIGIN)
                    self.assertEqual(public_status,200)
                    self.assertEqual(public_headers["Access-Control-Allow-Origin"],gallery.LIVE_STATS_ORIGIN)
                    self.assertNotIn("Set-Cookie",public_headers)
                    data=__import__("json").loads(public_body)
                    self.assertEqual(set(data),{"version","checked_at","creators","schedule_summary"})
                    self.assertFalse(data["schedule_summary"]["schedule_available"])
                    # A same-day edit is visible immediately without waiting for
                    # the cached channel statistics or publishing a new site.
                    from datetime import datetime
                    from scripts.creator_home_summary import KST
                    day=datetime.now(KST).date().isoformat()
                    source="https://x.com/HanayoHiyori/status/123"
                    schedule=root/"notice_schedule_state.json"
                    for time_value in ("18:00","19:30","21:00"):
                        schedule.write_text(__import__("json").dumps({
                            "hanayo:"+day+":unspecified":{"status":"scheduled","time":time_value,"source":source,"content":"PRIVATE BODY","evidence":"PRIVATE EVIDENCE"}
                        }))
                        code,_,body=request("GET","/creator-live.json")
                        self.assertEqual(code,200)
                        self.assertNotIn("PRIVATE",body)
                        event=__import__("json").loads(body)["schedule_summary"]["schedule"]["hanayo"][0]
                        self.assertEqual(event["time"],time_value)
                        self.assertEqual(event["url"],source)
                    self.assertEqual(request("GET","/creator-live.json?path=private")[0],401)
                    self.assertEqual(request("GET","/image?path=x")[0],401)
                    self.assertEqual(request("GET","/image?path=x&thumb=1")[0],401)
                    self.assertEqual(request("POST","/login",urlencode({"password":password}),origin="https://example.com")[0],403)
                    self.assertEqual(request("POST","/login",urlencode({"password":"wrong"}),origin=gallery.PUBLIC_ORIGIN)[0],401)
                    status,headers,_=request("POST","/login",urlencode({"password":password}),origin=gallery.PUBLIC_ORIGIN)
                    self.assertEqual(status,303)
                    self.assertIn("Max-Age=2592000",headers["Set-Cookie"])
                    cookie=headers["Set-Cookie"].split(";",1)[0]
                    status, owner_headers, _ = request("GET","/",cookie=cookie)
                    self.assertEqual(status,303)
                    self.assertIn(gallery.OWNER_COOKIE+"=",owner_headers["Set-Cookie"])
                    cookie += "; "+owner_headers["Set-Cookie"].split(";",1)[0]
                    self.assertIn("로그아웃",request("GET","/",cookie=cookie)[2])
                    self.assertEqual(request("GET","/image?path=x",cookie=cookie)[0],404)
                    self.assertEqual(request("POST","/logout",cookie=cookie,origin=gallery.PUBLIC_ORIGIN)[0],303)
                    self.assertEqual(request("GET","/image?path=x",cookie=cookie)[0],401)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)
                    gallery.ATTEMPTS.clear(); gallery.CLIENT_ATTEMPTS.clear()
    def test_image_cache_auth_and_thumbnail_failure(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            image=root/"sample.png"
            Image.new("RGB",(20,20),"red").save(image)
            config={"generation":secrets.token_hex(32)}
            token=gallery.create_session(root,config)
            with patch.object(gallery,"ROOT",root), patch.object(gallery,"auth_config",return_value=config), patch.object(gallery,"image_path",return_value=image):
                server=gallery.ThreadingHTTPServer(("127.0.0.1",0),gallery.Handler)
                thread=threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                def request(path,auth=True,etag=None):
                    client=HTTPConnection("127.0.0.1",server.server_port,timeout=5)
                    headers={"Host":"127.0.0.1:18765"}
                    if auth: headers["Cookie"]=gallery.COOKIE+"="+token
                    if etag: headers["If-None-Match"]=etag
                    try:
                        client.request("GET",path,headers=headers)
                        response=client.getresponse()
                        return response.status,dict(response.getheaders()),response.read()
                    finally:
                        client.close()
                try:
                    code,headers,body=request("/image?path=sample.png")
                    self.assertEqual(code,200)
                    self.assertEqual(body,image.read_bytes())
                    self.assertEqual(headers["Cache-Control"],"private, no-cache")
                    self.assertEqual(request("/image?path=sample.png",etag=headers["ETag"])[0],304)
                    self.assertEqual(request("/image?path=sample.png",auth=False,etag=headers["ETag"])[0],401)
                    with patch.object(gallery,"thumbnail",return_value=None):
                        code,headers,body=request("/image?path=sample.png&thumb=1")
                        self.assertEqual(code,200)
                        self.assertEqual(headers["Content-Type"],"image/png")
                        self.assertEqual(headers["Cache-Control"],"private, no-store")
                        self.assertEqual(body,image.read_bytes())
                        code,headers,body=request("/image?path=sample.png&thumb=1&size=320")
                        self.assertEqual(code,503)
                        self.assertEqual(body,b"")
                        self.assertEqual(headers["Cache-Control"],"no-store")
                        self.assertEqual(request("/image?path=sample.png&thumb=1&size=320",auth=False)[0],401)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)

    def test_missing_config_fails_closed(self):
        self.assertFalse(gallery.valid_session(Path("/nonexistent"),"x"*43,None))

