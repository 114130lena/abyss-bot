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
    def test_password_only_and_session_revocation(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            salt=secrets.token_bytes(32)
            password="example-test-secret"
            config={"salt":salt.hex(),"digest":hashlib.pbkdf2_hmac("sha256",password.encode(),salt,600000).hex(),"generation":secrets.token_hex(32)}
            gallery.ATTEMPTS.clear()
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
                    gallery.ATTEMPTS.clear()
    def test_missing_config_fails_closed(self):
        self.assertFalse(gallery.valid_session(Path("/nonexistent"),"x"*43,None))
