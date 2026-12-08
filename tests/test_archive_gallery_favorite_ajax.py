import tempfile
import threading
import unittest
import json
from pathlib import Path
from unittest.mock import patch
from http.client import HTTPConnection
from urllib.parse import urlencode
import archive_gallery as g

class GalleryFavoriteAjaxTests(unittest.TestCase):
    def test_json_update_no_redirect_and_authenticated_script(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(g,"ROOT",Path(tmp)), patch.object(g,"auth_config",return_value={}), patch.object(g,"valid_session",side_effect=lambda root,token,config: token=="ok"), patch.object(g,"post_catalog",return_value={"x:123":{"paths":["test.jpg"]}}):
            media=Path(tmp)/"creator_media"
            media.mkdir()
            (media/"test.jpg").write_bytes(b"test")
            server=g.ThreadingHTTPServer(("127.0.0.1",0),g.Handler)
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            def req(method,path,body=None,authenticated=True,owner="a"*43):
                c=HTTPConnection("127.0.0.1",server.server_port,timeout=5)
                headers={"Host":"127.0.0.1:18765","Origin":g.PUBLIC_ORIGIN,"Accept":"application/json","Content-Type":"application/x-www-form-urlencoded"}
                if authenticated: headers["Cookie"]=g.COOKIE+"=ok; "+g.OWNER_COOKIE+"="+owner
                try:
                    c.request(method,path,body=body,headers=headers)
                    response=c.getresponse()
                    return response.status,dict(response.getheaders()),response.read()
                finally:
                    c.close()
            try:
                self.assertEqual(req("GET","/favorite.js",authenticated=False)[0],401)
                self.assertEqual(req("GET","/favorite.js")[0],200)
                for enabled in ("1","0"):
                    body=urlencode({"key":"x:123","enabled":enabled,"return":"?page=3"})
                    status,headers,data=req("POST","/favorite",body)
                    self.assertEqual(status,200)
                    self.assertNotIn("Location",headers)
                    self.assertEqual(json.loads(data),{"saved":enabled=="1","count":int(enabled)})
                self.assertEqual(req("POST","/favorite",body,authenticated=False)[0],401)
                add=urlencode({"key":"x:123","enabled":"1"})
                self.assertEqual(req("POST","/favorite",add,owner="")[0],400)
                self.assertEqual(req("POST","/favorite",add,owner="a"*43)[0],200)
                self.assertEqual(g.favorite_keys(Path(tmp),"b"*43),{})
                status,headers,_=req("POST","/owner",urlencode({"code":"a"*43}),owner="b"*43)
                self.assertEqual(status,303)
                self.assertIn(g.OWNER_COOKIE+"="+"a"*43,headers["Set-Cookie"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)
