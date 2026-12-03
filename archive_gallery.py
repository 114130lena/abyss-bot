"""Private, read-only gallery with password-only HTTPS sessions."""
import html
import mimetypes
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs,quote
from pathlib import Path
from contextlib import closing
import json
from archive_store import ROOT,connect
PAGE_SIZE=30
GROUP_NAMES={"hanayo":"하나요 히요리","sakihane":"사키하네 후야"}
import hashlib
import hmac
import os
import secrets
import sqlite3
import time
from collections import deque
from http.cookies import SimpleCookie, CookieError
import threading
from PIL import Image, ImageOps
THUMB_LOCK=threading.Lock()
AUTH_FILE=Path("/etc/abyss-gallery-auth.json")
PUBLIC_PATH="/fanart-archive/"
PUBLIC_ORIGIN="https://abyss-youtube.duckdns.org"
COOKIE="abyss_fanart_session"
SESSION_SECONDS=30*24*60*60
AUTH_LOCK=threading.Lock()
ATTEMPTS=deque()

def auth_config():
    try:
        config=json.loads(AUTH_FILE.read_text())
        if len(bytes.fromhex(config["salt"]))!=32 or len(bytes.fromhex(config["digest"]))!=32 or len(config["generation"])!=64:
            return None
        return config
    except (OSError,ValueError,TypeError,KeyError):
        return None

def verify_password(password,config):
    with AUTH_LOCK:
        now=time.monotonic()
        while ATTEMPTS and ATTEMPTS[0]<=now-60:
            ATTEMPTS.popleft()
        if len(ATTEMPTS)>=12:
            return None
        ATTEMPTS.append(now)
        if not config or not password or len(password.encode("utf-8"))>200:
            return False
        actual=hashlib.pbkdf2_hmac("sha256",password.encode("utf-8"),bytes.fromhex(config["salt"]),600000)
        return hmac.compare_digest(actual,bytes.fromhex(config["digest"]))

def session_db(root):
    path=Path(root)/"archive_auth.sqlite3"
    fd=os.open(path,os.O_CREAT|os.O_WRONLY,0o600)
    os.close(fd)
    db=sqlite3.connect(path,timeout=5)
    db.execute("CREATE TABLE IF NOT EXISTS sessions (digest TEXT PRIMARY KEY, generation TEXT NOT NULL, expires INTEGER NOT NULL)")
    return db

def token_digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()

def create_session(root,config):
    token=secrets.token_urlsafe(32)
    now=int(time.time())
    with closing(session_db(root)) as db, db:
        db.execute("DELETE FROM sessions WHERE expires<=? OR generation<>?",(now,config["generation"]))
        db.execute("INSERT INTO sessions VALUES (?,?,?)",(token_digest(token),config["generation"],now+SESSION_SECONDS))
    return token

def valid_session(root,token,config):
    if not config or len(token)!=43 or not all(c.isascii() and (c.isalnum() or c in "-_") for c in token):
        return False
    try:
        with closing(session_db(root)) as db:
            return db.execute("SELECT 1 FROM sessions WHERE digest=? AND generation=? AND expires>?",(token_digest(token),config["generation"],int(time.time()))).fetchone() is not None
    except (OSError,sqlite3.Error):
        return False

def revoke_session(root,token):
    if len(token)!=43 or not token.isascii():
        return
    with closing(session_db(root)) as db, db:
        db.execute("DELETE FROM sessions WHERE digest=?",(token_digest(token),))

def login_page(message=""):
    return """<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>ABYSS · 팬아트 로그인</title><style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:#edf1f8;color:#17243b;font:16px system-ui,sans-serif;padding:16px}main{width:min(100%,420px);background:white;border:1px solid #dbe3ef;border-radius:22px;padding:26px;box-shadow:0 12px 40px #24365a15}small{color:#6754ac;letter-spacing:1px}h1{font-size:25px;margin:10px 0}p{color:#586983}label{display:block;font-weight:600;margin:24px 0 8px}input,button{width:100%;min-height:48px;font:inherit;border-radius:10px;padding:12px}input{border:1px solid #bdcbe0}button{margin-top:12px;border:0;background:#5545ad;color:white;font-weight:700}a{display:block;margin-top:20px;color:#355ab2}.error{color:#b52a41}</style><main><small>ABYSS / PRIVATE COLLECTION</small><h1>팬아트 아카이브</h1><p>비밀번호를 입력해 주세요.</p>"""+('<p class="error" role="alert">'+html.escape(message)+'</p>' if message else '')+"""<form method="post" action="/fanart-archive/login"><label for="password">비밀번호</label><input id="password" type="password" name="password" autocomplete="current-password" required maxlength="200"><button type="submit">열람하기</button></form><a href="https://114130lena.github.io/abyss-bot/">운영센터로 돌아가기</a></main></html>"""


def thumbnail(root,path):
    st=path.stat()
    key=hashlib.sha256((str(path)+str(st.st_mtime_ns)+str(st.st_size)).encode()).hexdigest()
    cache=Path(root)/"archive_thumbnails"
    target=cache/(key+".webp")
    if target.is_file(): return target
    with THUMB_LOCK:
        if target.is_file(): return target
        from resource_guard import memory_pressure
        pressure=memory_pressure()
        if pressure is not None and pressure>=85: return None
        try:
            with Image.open(path) as im:
                if im.width*im.height>24000000: return None
                im.thumbnail((480,480))
                im=ImageOps.exif_transpose(im).convert("RGB")
                cache.mkdir(exist_ok=True)
                temp=target.with_suffix(".tmp")
                im.save(temp,format="WEBP",quality=78)
                temp.replace(target)
            return target
        except (OSError,ValueError,Image.DecompressionBombError): return None


def images(root,query="",page=0,group="",sort="new"):
    with closing(connect(root)) as db:
        rows=db.execute("SELECT relative_path,bytes FROM images WHERE available=1 ORDER BY mtime_ns DESC").fetchall()
        # Build associations from actual recorded metadata; never guess artist.
        meta={}
        for payload, in db.execute("SELECT payload FROM records WHERE kind LIKE 'media:%'"):
            obj=json.loads(payload)
            items=obj if isinstance(obj,list) else [obj]
            for item in items:
                if not isinstance(item,dict): continue
                for p in [item.get("original_path"),item.get("banner_path"),item.get("path"),item.get("profile_path"),*(item.get("cached_files") or [])]:
                    if isinstance(p,str): meta.setdefault(p,item)
        selected=[]
        for path,size in rows:
            m=meta.get(path,{})
            g=m.get("group","")
            if not g:
                parts=Path(path).parts
                g=next((v for v in parts if v in ("hanayo","sakihane")),"")
            artist=str(m.get("artist",""))
            source=str(m.get("post_url",""))
            if group=="unknown" and g in GROUP_NAMES: continue
            if group and group!="unknown" and group!=g: continue
            if query.casefold() not in " ".join((path,artist,source,g)).casefold(): continue
            selected.append(dict(path=path,size=size,group=g,artist=artist,source=source))
        if sort=="artist": selected.sort(key=lambda x:(not bool(x["artist"]),x["artist"].casefold()))
        return selected[page*PAGE_SIZE:(page+1)*PAGE_SIZE],len(selected)

def image_path(root,relative):
    base=(Path(root)/"creator_media").resolve()
    if not relative or Path(relative).is_absolute() or ".." in Path(relative).parts: return None
    path=(base/relative).resolve()
    if not path.is_relative_to(base) or not path.is_file() or path.suffix.lower() not in (".jpg",".jpeg",".png",".webp",".gif",".avif"): return None
    with closing(connect(root)) as db:
        if not db.execute("SELECT 1 FROM images WHERE relative_path=? AND available=1",(relative,)).fetchone(): return None
    return path

def gallery(root,query="",page=0,group="",sort="new"):
    esc=html.escape
    rows,total=images(root,query,page,group,sort)
    def url(p): return "?q="+quote(query)+"&group="+quote(group)+"&sort="+quote(sort)+"&page="+str(p)
    cards=[]
    for item in rows:
        src="image?path="+quote(item["path"],safe="")
        source=item["source"]
        original='<a rel="noreferrer" target="_blank" href="'+esc(source,quote=True)+'">원문</a>' if source.startswith(("https://x.com/","https://twitter.com/")) else ""
        cards.append('<article class="'+esc(item["group"],quote=True)+'"><a href="'+esc(src,quote=True)+'"><img loading="lazy" decoding="async" src="'+esc(src+"&thumb=1",quote=True)+'" alt=""></a><p>'+esc(item["artist"] or "작가 미확인")+' · '+esc(GROUP_NAMES.get(item["group"],"미분류"))+'</p>'+original+'</article>')
    return """<!doctype html><html lang=ko><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>ABYSS · Private Gallery</title><style>
*{box-sizing:border-box}body{font:15px system-ui;background:#f4f6fb;color:#18243a;margin:0}main{max-width:1400px;margin:auto;padding:24px}header{background:linear-gradient(125deg,#24365e,#6b4cb0);color:white;padding:28px;border-radius:20px}form{display:flex;gap:10px;flex-wrap:wrap;margin:24px 0}input,select,button{font:inherit;padding:12px;border:1px solid #d3dae7;border-radius:10px;background:white}input{flex:1;min-width:160px}button{background:#5545ad;color:white}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:14px}article{background:white;border:1px solid #e0e5ef;border-radius:14px;overflow:hidden;padding:8px}img{width:100%;aspect-ratio:4/5;object-fit:contain;background:#edf0f5;border-radius:8px}p{overflow-wrap:anywhere}a{color:#5545ad}nav{margin:22px 0;display:flex;gap:20px}.hanayo{border-top:4px solid #d57498}.sakihane{border-top:4px solid #8275bd}nav{flex-wrap:wrap}nav a{padding:8px;border:1px solid #d3dae7;border-radius:8px}@media(max-width:600px){main{padding:12px}.grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}}</style><main><header><small>ABYSS / PRIVATE COLLECTION</small><h1>팬아트 갤러리</h1><p>서버 보관 이미지 · 비공개 읽기 전용</p><form method="post" action="/fanart-archive/logout"><button type="submit">로그아웃</button></form></header>"""+'<nav>'+''.join('<a href="?group='+v+'&sort='+quote(sort)+'&q='+quote(query)+'"'+(' aria-current="page" style="background:#dce4fb;font-weight:bold"' if v==group else '')+'>'+label+'</a>' for v,label in (("","전체"),("hanayo","히요리"),("sakihane","후야"),("unknown","미분류")))+'</nav><form><input name=q placeholder="작가 · 파일 · 원문 검색" value="'+esc(query,quote=True)+'"><select name=group>'+''.join('<option value="'+v+'"'+(' selected' if v==group else '')+'>'+label+'</option>' for v,label in (("","전체"),("hanayo","히요리"),("sakihane","후야"),("unknown","미분류")))+'</select><select name=sort><option value=new>최신순</option><option value=artist'+(' selected' if sort=="artist" else '')+'>작가별</option></select><button>검색</button></form><p>'+str(total)+'개 파일 · '+str(page+1)+' 페이지</p><div class=grid>'+''.join(cards)+'</div><nav>'+('<a href="'+esc(url(page-1),quote=True)+'">이전</a>' if page else '')+('<a href="'+esc(url(page+1),quote=True)+'">다음</a>' if (page+1)*PAGE_SIZE<total else '')+'</nav></main></html>'

class Handler(BaseHTTPRequestHandler):
    def allowed_host(self):
        return self.headers.get("Host","") in ("127.0.0.1:18765","localhost:18765")

    def cookie_token(self):
        try:
            jar=SimpleCookie(self.headers.get("Cookie",""))
            return jar[COOKIE].value if COOKIE in jar else ""
        except CookieError:
            return ""

    def html_response(self,status,body):
        data=body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def redirect(self,token="",clear=False):
        self.send_response(303)
        self.send_header("Location",PUBLIC_PATH)
        self.send_header("Cache-Control","no-store")
        age=0 if clear else SESSION_SECONDS
        self.send_header("Set-Cookie",f"{COOKIE}={token}; Path={PUBLIC_PATH}; Max-Age={age}; HttpOnly; Secure; SameSite=Lax")
        self.end_headers()

    def do_POST(self):
        if not self.allowed_host() or self.headers.get("Origin")!=PUBLIC_ORIGIN:
            self.send_error(403);return
        route=urlsplit(self.path).path
        if route=="/logout":
            try:
                revoke_session(ROOT,self.cookie_token())
            except (OSError,sqlite3.Error):
                self.html_response(503,login_page("로그아웃 처리 실패. 다시 시도해 주세요."));return
            self.redirect(clear=True);return
        if route!="/login":
            self.send_error(404);return
        config=auth_config()
        if not config:
            self.html_response(503,login_page("인증 설정을 확인해 주세요."));return
        try:
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<=2048 or self.headers.get_content_type()!="application/x-www-form-urlencoded":
                self.send_error(400);return
            data=parse_qs(self.rfile.read(length).decode("utf-8"),max_num_fields=4)
            password=data.get("password",[""])[0]
        except (ValueError,UnicodeError):
            self.send_error(400);return
        verified=verify_password(password,config)
        if verified is None:
            self.html_response(429,login_page("로그인 시도가 너무 많습니다. 잠시 후 다시 시도해 주세요."));return
        if not verified:
            self.html_response(401,login_page("비밀번호가 올바르지 않습니다."));return
        try:
            token=create_session(ROOT,config)
        except (OSError,sqlite3.Error):
            self.html_response(503,login_page("로그인 저장에 실패했습니다. 다시 시도해 주세요."));return
        self.redirect(token)

    def do_GET(self):
        if not self.allowed_host():
            self.send_error(403);return
        u=urlsplit(self.path); q=parse_qs(u.query)
        if not valid_session(ROOT,self.cookie_token(),auth_config()):
            if u.path=="/":
                self.html_response(200,login_page());return
            self.send_error(401);return
        if u.path=="/image":
            p=image_path(ROOT,q.get("path",[""])[0])
            if p is None: self.send_error(404);return
            if q.get("thumb")==["1"]:
                p=thumbnail(ROOT,p)
                if p is None: self.send_error(503);return
            self.send_response(200);self.send_header("Content-Type",mimetypes.guess_type(p.name)[0] or "application/octet-stream");self.send_header("Content-Length",str(p.stat().st_size));self.send_header("X-Content-Type-Options","nosniff");self.send_header("Cache-Control","private, no-store");self.end_headers()
            import shutil
            with p.open("rb") as f: shutil.copyfileobj(f,self.wfile)
            return
        if u.path!="/": self.send_error(404);return
        try: page=max(0,min(100000,int(q.get("page",["0"])[0])))
        except ValueError: page=0
        self.html_response(200,gallery(ROOT,q.get("q",[""])[0][:120],page,q.get("group",[""])[0],q.get("sort",["new"])[0]))
    def log_message(self,*args): pass

if __name__=="__main__":
    ThreadingHTTPServer(("127.0.0.1",18765),Handler).serve_forever()
