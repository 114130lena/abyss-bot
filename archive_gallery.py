"""Private, read-only gallery with password-only HTTPS sessions."""
import html
import mimetypes
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs,quote
from pathlib import Path
from contextlib import closing, nullcontext
import json
import logging
from archive_store import ROOT,connect
PAGE_SIZE=15
GROUP_NAMES={"hanayo":"하나요 히요리","sakihane":"사키하네 후야"}
import hashlib
import ipaddress
import hmac
import os
import secrets
import sqlite3
import time
from collections import deque
from http.cookies import SimpleCookie, CookieError
import threading
import shutil
import re
from PIL import Image, ImageOps
THUMB_LOCKS=tuple(threading.Lock() for _ in range(16))
THUMB_SLOTS=threading.BoundedSemaphore(2)
CATALOG_LOCK=threading.Lock()
WARM_LOCK=threading.Lock()
WARM_QUEUE=deque(maxlen=180)
WARM_PENDING=set()
THUMB_SIZES=(320,480)
_CATALOG_CACHE=None
AUTH_FILE=Path("/etc/abyss-gallery-auth.json")
PUBLIC_PATH="/fanart-archive/"
PUBLIC_ORIGIN="https://abyss-youtube.duckdns.org"
COOKIE="abyss_fanart_session"
OWNER_COOKIE="abyss_fanart_owner"
OWNER_SECONDS=365*24*60*60
SESSION_SECONDS=30*24*60*60
AUTH_LOCK=threading.Lock()
ATTEMPTS=deque()
CLIENT_ATTEMPTS={}
AUTH_WORK=threading.BoundedSemaphore(2)

def auth_config():
    try:
        config=json.loads(AUTH_FILE.read_text())
        if len(bytes.fromhex(config["salt"]))!=32 or len(bytes.fromhex(config["digest"]))!=32 or len(config["generation"])!=64:
            return None
        return config
    except (OSError,ValueError,TypeError,KeyError):
        return None

def login_client(peer, forwarded):
    # Only the loopback-bound Caddy reverse proxy may convey client addresses.
    # Caddy replaces untrusted incoming X-Forwarded-For by default; reject lists.
    try:
        addr = ipaddress.ip_address(peer)
        if addr.is_loopback and forwarded and "," not in forwarded:
            addr = ipaddress.ip_address(forwarded.strip())
        return str(addr)
    except ValueError:
        return "unknown"


def verify_password(password,config,client="local"):
    with AUTH_LOCK:
        now=time.monotonic()
        while ATTEMPTS and ATTEMPTS[0]<=now-60:
            ATTEMPTS.popleft()
        for key, entries in list(CLIENT_ATTEMPTS.items()):
            while entries and entries[0]<=now-60:
                entries.popleft()
            if not entries:
                CLIENT_ATTEMPTS.pop(key,None)
        attempts=CLIENT_ATTEMPTS.get(client)
        if len(ATTEMPTS)>=60 or (attempts is not None and len(attempts)>=6):
            return None
        if not AUTH_WORK.acquire(blocking=False):
            return None
        ATTEMPTS.append(now)
        CLIENT_ATTEMPTS.setdefault(client,deque()).append(now)
    try:
        if not config or not password or len(password.encode("utf-8"))>200:
            return False
        actual=hashlib.pbkdf2_hmac("sha256",password.encode("utf-8"),bytes.fromhex(config["salt"]),600000)
        return hmac.compare_digest(actual,bytes.fromhex(config["digest"]))
    finally:
        AUTH_WORK.release()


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
    return """<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MYSTIC · 팬아트 로그인</title><style>:root{color-scheme:dark;--bg:#181a1e;--surface:#1e2025;--surface2:#26292f;--line:#383b42;--ink:#e7e9ed;--muted:#a7abb5;--accent:#a7c9ef;--green:#86c9aa;--amber:#e6c184;--red:#f1a0a7;--hanayo:#e696b3;--sakihane:#c1afff}
:root[data-theme=light]{color-scheme:light;--bg:#f5f5f6;--surface:#fff;--surface2:#eeeeF0;--line:#d9dadd;--ink:#22252b;--muted:#616670;--accent:#365f95;--green:#247652;--amber:#916018;--red:#b03542;--hanayo:#a83c66;--sakihane:#6352aa}*{box-sizing:border-box}body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;background:var(--bg);color:var(--ink);font:14px/1.5 system-ui,sans-serif;padding:12px}main{width:min(100%,380px);background:var(--surface);border:1px solid var(--line);border-radius:9px;padding:18px}small{font-size:11px;letter-spacing:1px;color:var(--muted)}h1{font-size:21px;margin:5px 0}p{color:var(--muted);margin:8px 0}label{display:block;font-weight:600;margin:16px 0 6px}input,button{width:100%;min-height:44px;font:inherit;border-radius:7px;padding:8px 10px;border:1px solid var(--line);background:var(--surface2);color:var(--ink)}input{font-size:16px}button{margin-top:8px;font-weight:700;color:var(--accent);cursor:pointer}a{display:block;margin-top:14px;color:var(--accent)}.error{color:var(--red)}</style><main><small>MYSTIC / PRIVATE COLLECTION</small><h1>팬아트 아카이브</h1><p>비밀번호를 입력해 주세요.</p>"""+('<p class="error" role="alert">'+html.escape(message)+'</p>' if message else '')+"""<form method="post" action="/fanart-archive/login"><label for="password">비밀번호</label><input id="password" type="password" name="password" autocomplete="current-password" required maxlength="200"><button type="submit">열람하기</button></form><a href="https://114130lena.github.io/abyss-bot/">MYSTIC로 돌아가기</a></main></html>"""


def thumbnail_key(path,mtime_ns,size_bytes,size=480):
    # Keep existing 480px cache files valid across the upgrade.
    raw=str(path)+str(mtime_ns)+str(size_bytes)
    if size!=480: raw+=":"+str(size)
    return hashlib.sha256(raw.encode()).hexdigest()


def thumbnail_target(root,path,size=480):
    st=path.stat()
    key=thumbnail_key(path,st.st_mtime_ns,st.st_size,size)
    return Path(root)/"archive_thumbnails"/(key+".webp")


def thumbnail(root,path,size=480):
    if size not in THUMB_SIZES: raise ValueError("invalid thumbnail size")
    target=thumbnail_target(root,path,size)
    key=target.stem
    cache=target.parent
    if cache.is_symlink(): return None
    if target.is_symlink(): return None
    if target.is_file(): return target
    with THUMB_LOCKS[int(key[:8],16)%len(THUMB_LOCKS)], THUMB_SLOTS:
        if target.is_symlink(): return None
        if target.is_file(): return target
        from resource_guard import memory_pressure
        pressure=memory_pressure()
        if pressure is not None and pressure>=85:
            logging.warning('GALLERY_THUMB_DEFERRED reason=memory')
            return None
        try:
            with Image.open(path) as im:
                if im.format=='JPEG': im.draft('RGB',(size,size))
                if im.width*im.height>24000000:
                    logging.warning('GALLERY_THUMB_DEFERRED reason=pixel_limit')
                    return None
                im.thumbnail((size,size),reducing_gap=2.0)
                im=ImageOps.exif_transpose(im).convert("RGB")
                cache.mkdir(exist_ok=True)
                temp=target.with_suffix(".tmp")
                im.save(temp,format="WEBP",quality=75 if size==320 else 78)
                temp.replace(target)
            return target
        except (OSError,ValueError,Image.DecompressionBombError) as exc:
            logging.warning('GALLERY_THUMB_FAILED type=%s',type(exc).__name__)
            return None


def queue_previews(root,posts):
    keyroot=str(Path(root).resolve())
    with WARM_LOCK:
        for post in posts:
            for path in post["paths"]:
                for size in THUMB_SIZES:
                    item=(keyroot,path,size)
                    if item in WARM_PENDING or len(WARM_QUEUE)>=WARM_QUEUE.maxlen: continue
                    WARM_QUEUE.append(item);WARM_PENDING.add(item)


def prune_thumbnails(root,now=None):
    """Only remove obsolete generated cache entries, never creator_media files."""
    now=time.time() if now is None else now
    cache=Path(root)/"archive_thumbnails"
    if cache.is_symlink() or not cache.is_dir(): return 0
    base=(Path(root)/"creator_media").resolve()
    with closing(connect(root)) as db:
        live=set()
        for relative,mtime,bytes_ in db.execute("SELECT relative_path,mtime_ns,bytes FROM images WHERE available=1"):
            path=(base/relative).resolve()
            if not path.is_relative_to(base): continue
            live.update(thumbnail_key(path,mtime,bytes_,size)+".webp" for size in THUMB_SIZES)
    removed=0
    for path in cache.iterdir():
        if removed>=200: break
        if not re.fullmatch(r"[0-9a-f]{64}\.(?:webp|tmp)",path.name) or path.name in live: continue
        try:
            if not path.is_symlink() and path.is_file() and now-path.stat().st_mtime>86400:
                path.unlink();removed+=1
        except OSError: continue
    return removed


def warm_previews(root=ROOT):
    """Prepare one thumbnail per tick; yield to alert and optional workers."""
    from resource_guard import defer_optional,memory_pressure,cpu_pressure,optional_slot
    root=Path(root).resolve()
    cursor=""
    last_cleanup=-3600
    next_scan=0
    failed={}
    while True:
        try:
            with WARM_LOCK: queued=bool(WARM_QUEUE)
            if not queued and time.monotonic()<next_scan:
                time.sleep(10);continue
            pressure=memory_pressure()
            if pressure is None or pressure>=75 or defer_optional(root):
                time.sleep(15);continue
            cpu=cpu_pressure()
            if cpu is None or cpu>=60 or shutil.disk_usage(root).free<1024**3:
                time.sleep(15);continue
            with optional_slot(root) as acquired:
                if acquired:
                    now=time.monotonic()
                    if now-last_cleanup>=3600:
                        prune_thumbnails(root)
                        with closing(connect(root)) as db: ensure_gallery_index(db)
                        last_cleanup=now
                    with WARM_LOCK:
                        if WARM_QUEUE:
                            item=WARM_QUEUE.popleft();WARM_PENDING.discard(item)
                        else: item=None
                    if item is None:
                        with closing(connect(root)) as db:
                            batch=db.execute("SELECT relative_path FROM images WHERE available=1 AND relative_path>? ORDER BY relative_path LIMIT 24",(cursor,)).fetchall()
                        if batch:
                            cursor=batch[-1][0]
                            queue_previews(root,[{"paths":[row[0] for row in batch]}])
                        else:
                            cursor=""
                            next_scan=time.monotonic()+300
                    elif item[0]==str(root):
                        path=image_path(root,item[1])
                        if path is not None:
                            target=thumbnail_target(root,path,item[2])
                            if not target.is_file() and failed.get(target.name,0)<=now:
                                if thumbnail(root,path,item[2]) is None:
                                    if len(failed)>=2048: failed.clear()
                                    failed[target.name]=now+3600
        except Exception as exc:
            logging.warning("GALLERY_WARM_FAILED type=%s",type(exc).__name__)
            time.sleep(15)
        time.sleep(3)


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
        blocked=_blocked_paths(db)
        for path,size in rows:
            if path in blocked: continue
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
        ensure_gallery_index(db)
        if db.execute("SELECT 1 FROM gallery_blocked_paths_v1 WHERE relative_path=?",(relative,)).fetchone(): return None
    return path

def post_key(source):
    import re
    try:
        u=urlsplit(source)
        if u.scheme=="https" and u.hostname in ("x.com","twitter.com","www.x.com","www.twitter.com","mobile.twitter.com"):
            match=re.fullmatch(r"/(?:[A-Za-z0-9_]+/status|i/web/status)/([0-9]+)(?:/photo/[0-9]+)?/?",u.path)
            if match: return "x:"+match.group(1)
    except ValueError:
        pass
    return ""

def _blocked_post_keys():
    from fanart_usage import KNOWN_CHARACTER_MISMATCH_POST_IDS
    return frozenset("x:"+pid for pid in KNOWN_CHARACTER_MISMATCH_POST_IDS)


def _digest_name(value):
    return isinstance(value,str) and re.fullmatch(r"[0-9a-fA-F]{64}",value) is not None


def _blocked_paths(db):
    """Resolve confirmed mismatches to every recorded artifact, including copies.

    Use verified X IDs and exact SHA-256 filenames, never artist names or
    hashtags. Keep originals and source metadata intact; only hide display.
    """
    keys=_blocked_post_keys()
    if not keys: return set()
    patterns=["%"+key[2:]+"%" for key in sorted(keys)]
    clauses=" OR ".join("payload LIKE ?" for _ in patterns)
    paths=set();digests=set()
    for payload, in db.execute("SELECT payload FROM records WHERE kind LIKE 'media:%' AND ("+clauses+")",patterns):
        try: obj=json.loads(payload)
        except (ValueError,TypeError): continue
        for item in (obj if isinstance(obj,list) else [obj]):
            if not isinstance(item,dict) or not isinstance(item.get("post_url"),str): continue
            if post_key(item["post_url"]) not in keys: continue
            candidates=[item.get(k) for k in ("original_path","banner_path","profile_path","path")]
            cached=item.get("cached_files")
            if isinstance(cached,list): candidates.extend(cached)
            mapping=item.get("cached_media")
            if isinstance(mapping,dict): candidates.extend(mapping.values())
            for path in candidates:
                if not isinstance(path,str) or not path: continue
                paths.add(path)
                digest=Path(path).stem
                if _digest_name(digest): digests.add(digest.lower())
            if _digest_name(item.get("sha256")): digests.add(item["sha256"].lower())
    if digests:
        for path, in db.execute("SELECT relative_path FROM images WHERE available=1"):
            if Path(path).stem.lower() in digests: paths.add(path)
    return paths


def post_catalog(root, db=None, blocked=None):
    """Group only verified post IDs; retain unassociated files separately."""
    with (closing(connect(root)) if db is None else nullcontext(db)) as db:
        blocked=_blocked_paths(db) if blocked is None else blocked
        files={path:stamp for path,stamp in db.execute("SELECT relative_path,mtime_ns FROM images WHERE available=1") if path not in blocked}
        forbidden=_blocked_post_keys()
        posts={}
        associated=set()
        for payload, in db.execute("SELECT payload FROM records WHERE kind LIKE 'media:%'"):
            try: obj=json.loads(payload)
            except (ValueError,TypeError): continue
            for item in (obj if isinstance(obj,list) else [obj]):
                if not isinstance(item,dict): continue
                source=item.get("post_url") or ""
                if not isinstance(source,str): continue
                key=post_key(source)
                if not key or key in forbidden: continue
                cached=item.get("cached_files")
                paths=[item.get("original_path")]+(cached if isinstance(cached,list) else [])
                variants=[item.get(k) for k in ("banner_path","profile_path","path")]
                valid=[p for p in paths if isinstance(p,str) and p in files]
                fallback=[p for p in variants if isinstance(p,str) and p in files]
                associated.update(valid+fallback)
                if not valid and not fallback: continue
                post=posts.setdefault(key,{"key":key,"source":source,"artist":"","groups":set(),"paths":set(),"fallback":set(),"stamp":0})
                if item.get("artist"): post["artist"]=str(item["artist"])
                group=item.get("group")
                if group in GROUP_NAMES: post["groups"].add(group)
                for p in valid+fallback:
                    post["groups"].update(v for v in Path(p).parts if v in GROUP_NAMES)
                    post["stamp"]=max(post["stamp"],files[p])
                post["paths"].update(valid)
                post["fallback"].update(fallback)
        for p,stamp in files.items():
            if p in associated: continue
            # No verified post identity: do not invent a grouping.
            key="file:"+hashlib.sha256(p.encode()).hexdigest()
            posts[key]={"key":key,"source":"","artist":"","groups":set(v for v in Path(p).parts if v in GROUP_NAMES),"paths":{p},"fallback":set(),"stamp":stamp}
        for post in posts.values():
            # Identical digest filenames in separate creator directories represent one cached image.
            unique={}
            for p in sorted(post["paths"] or post["fallback"]):
                stem=Path(p).stem
                identity=stem.lower() if len(stem)==64 and all(c in "0123456789abcdefABCDEF" for c in stem) else p
                unique.setdefault(identity,p)
            post["paths"]=list(unique.values())
        return posts

def gallery_catalog(root):
    """Bounded short-lived read cache; favorite mutations still validate live data."""
    global _CATALOG_CACHE
    from resource_guard import memory_pressure
    with CATALOG_LOCK:
        pressure=memory_pressure()
        if pressure is not None and pressure>=75:
            _CATALOG_CACHE=None
            return post_catalog(root)
        now=time.monotonic()
        key=(str(Path(root).resolve()),_blocked_post_keys())
        if _CATALOG_CACHE and _CATALOG_CACHE[0]==key and now-_CATALOG_CACHE[1]<20:
            return _CATALOG_CACHE[2]
        posts=post_catalog(root)
        # Avoid retaining an unbounded catalog on the small server.
        _CATALOG_CACHE=(key,now,posts) if len(posts)<=3000 else None
        return posts


def ensure_gallery_index(db):
    # Generation changes only when the underlying gallery data actually changes.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gallery_revision_v1'").fetchone():
        db.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS gallery_revision_v1 (id INTEGER PRIMARY KEY, source INTEGER NOT NULL, built INTEGER NOT NULL);
        INSERT OR IGNORE INTO gallery_revision_v1 VALUES(1,0,-1);
        CREATE TABLE IF NOT EXISTS gallery_posts_v1 (key TEXT PRIMARY KEY, artist TEXT NOT NULL, artist_fold TEXT NOT NULL, artist_missing INTEGER NOT NULL, stamp INTEGER NOT NULL, group_bits INTEGER NOT NULL, hay TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS gallery_new_v1 ON gallery_posts_v1(stamp DESC,key);
        CREATE INDEX IF NOT EXISTS gallery_artist_v1 ON gallery_posts_v1(artist_missing,artist_fold,stamp DESC,key);
        CREATE TRIGGER IF NOT EXISTS gallery_image_insert_v1 AFTER INSERT ON images BEGIN UPDATE gallery_revision_v1 SET source=source+1 WHERE id=1; END;
        CREATE TRIGGER IF NOT EXISTS gallery_image_update_v1 AFTER UPDATE ON images BEGIN UPDATE gallery_revision_v1 SET source=source+1 WHERE id=1; END;
        CREATE TRIGGER IF NOT EXISTS gallery_image_delete_v1 AFTER DELETE ON images BEGIN UPDATE gallery_revision_v1 SET source=source+1 WHERE id=1; END;
        CREATE TRIGGER IF NOT EXISTS gallery_media_insert_v1 AFTER INSERT ON records WHEN NEW.kind LIKE 'media:%' BEGIN UPDATE gallery_revision_v1 SET source=source+1 WHERE id=1; END;
        CREATE TRIGGER IF NOT EXISTS gallery_media_update_v1 AFTER UPDATE ON records WHEN NEW.kind LIKE 'media:%' OR OLD.kind LIKE 'media:%' BEGIN UPDATE gallery_revision_v1 SET source=source+1 WHERE id=1; END;
        CREATE TRIGGER IF NOT EXISTS gallery_media_delete_v1 AFTER DELETE ON records WHEN OLD.kind LIKE 'media:%' BEGIN UPDATE gallery_revision_v1 SET source=source+1 WHERE id=1; END;
        COMMIT;
        """)
    db.execute("CREATE TABLE IF NOT EXISTS gallery_blocked_paths_v1 (relative_path TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS gallery_policy_v1 (id INTEGER PRIMARY KEY, signature TEXT NOT NULL)")
    signature="character-mismatch-v1:"+",".join(sorted(_blocked_post_keys()))
    def current():
        row=db.execute("SELECT signature FROM gallery_policy_v1 WHERE id=1").fetchone()
        return bool(row and row[0]==signature)
    rev,built=db.execute("SELECT source,built FROM gallery_revision_v1 WHERE id=1").fetchone()
    if rev==built and current(): return
    # Build from a consistent transaction and publish atomically; no partial index.
    with db:
        db.execute("BEGIN IMMEDIATE")
        rev,built=db.execute("SELECT source,built FROM gallery_revision_v1 WHERE id=1").fetchone()
        if rev==built and current(): return
        blocked=_blocked_paths(db)
        posts=post_catalog(None,db=db,blocked=blocked)
        db.execute("DELETE FROM gallery_blocked_paths_v1")
        db.executemany("INSERT INTO gallery_blocked_paths_v1 VALUES(?)",((p,) for p in sorted(blocked)))
        db.execute("INSERT INTO gallery_policy_v1 VALUES(1,?) ON CONFLICT(id) DO UPDATE SET signature=excluded.signature",(signature,))
        db.execute("DELETE FROM gallery_posts_v1")
        def records():
            for p in posts.values():
                groups=sorted(p["groups"])
                bits=sum(1 if g=="hanayo" else 2 for g in groups)
                hay=" ".join([p["artist"],p["source"],*p["paths"],*(GROUP_NAMES[g] for g in groups)]).casefold()
                payload=json.dumps({k:p[k] for k in ("key","source","artist","paths","stamp")}|{"groups":groups},ensure_ascii=False)
                yield p["key"],p["artist"],p["artist"].casefold(),int(not p["artist"]),p["stamp"],bits,hay,payload
        db.executemany("INSERT INTO gallery_posts_v1 VALUES(?,?,?,?,?,?,?,?)",records())
        db.execute("UPDATE gallery_revision_v1 SET built=? WHERE id=1",(rev,))


def gallery_page(root,query,page,group,sort,favorites,saved):
    with closing(connect(root)) as db:
        ensure_gallery_index(db)
        db.execute("BEGIN")
        filters=[];args=[]
        if group=="unknown": filters.append("group_bits=0")
        elif group in GROUP_NAMES:
            filters.append("(group_bits & ?) != 0");args.append(1 if group=="hanayo" else 2)
        elif group: filters.append("0")
        if query: filters.append("instr(hay,?)>0");args.append(query.casefold())
        join=""
        if favorites:
            db.execute("CREATE TEMP TABLE gallery_saved (key TEXT PRIMARY KEY,saved_at INTEGER NOT NULL)")
            db.executemany("INSERT INTO gallery_saved VALUES(?,?)",saved.items())
            join=" JOIN gallery_saved USING(key)"
        where=" WHERE "+" AND ".join(filters) if filters else ""
        order="artist_missing,artist_fold,stamp DESC,key" if sort=="artist" else "saved_at DESC,stamp DESC,key" if favorites else "stamp DESC,key"
        source=" FROM gallery_posts_v1"+join+where
        total=db.execute("SELECT count(*)"+source,args).fetchone()[0]
        page=min(page,max(0,(total-1)//PAGE_SIZE))
        rows=[]
        for payload, in db.execute("SELECT payload"+source+" ORDER BY "+order+" LIMIT ? OFFSET ?",[*args,PAGE_SIZE*2,page*PAGE_SIZE]):
            post=json.loads(payload);post["groups"]=set(post["groups"]);rows.append(post)
        return rows[:PAGE_SIZE],rows[PAGE_SIZE:],total,page


def favorite_db(root):
    db=session_db(root)
    db.execute("CREATE TABLE IF NOT EXISTS favorites (post_key TEXT PRIMARY KEY, saved_at INTEGER NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS personal_favorites (owner TEXT NOT NULL, post_key TEXT NOT NULL, saved_at INTEGER NOT NULL, PRIMARY KEY(owner,post_key))")
    return db

def valid_owner(token):
    return len(token)==43 and all(c.isascii() and (c.isalnum() or c in "-_") for c in token)

def favorite_keys(root,owner=""):
    if not valid_owner(owner): return {}
    with closing(favorite_db(root)) as db:
        return dict(db.execute("SELECT post_key,saved_at FROM personal_favorites WHERE owner=?",(token_digest(owner),)))

def set_favorite(root,key,enabled,owner=""):
    if not valid_owner(owner): return False
    with closing(favorite_db(root)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if enabled:
            post=post_catalog(root).get(key)
            if not post or not post.get("paths"): return False
            base=(Path(root)/"creator_media").resolve()
            for relative in post["paths"]:
                path=base/relative
                if not path.is_file() or not path.resolve().is_relative_to(base): return False
            db.execute("INSERT OR IGNORE INTO personal_favorites VALUES (?,?,?)",(token_digest(owner),key,int(time.time())))
        else:
            db.execute("DELETE FROM personal_favorites WHERE owner=? AND post_key=?",(token_digest(owner),key))
    return True

FAVORITE_SCRIPT = "(() => {\n  const status = document.getElementById(\"favorite-status\");\n  const count = document.getElementById(\"favorite-count\");\n  const grid = document.querySelector(\".grid\");\n  const favoriteMode = new URLSearchParams(location.search).get(\"favorites\") === \"1\";\n  let busy = false;\n  document.addEventListener(\"submit\", async (event) => {\n    const form = event.target;\n    if (!(form instanceof HTMLFormElement) || !form.matches(\"form.star\")) return;\n    event.preventDefault();\n    if (busy) return;\n    const button = form.querySelector(\"button\");\n    const enabled = form.elements.namedItem(\"enabled\");\n    const requested = enabled.value === \"1\";\n    busy = true;\n    button.disabled = true;\n    status.textContent = \"\";\n    try {\n      const response = await fetch(form.action, {\n        method: \"POST\", credentials: \"same-origin\", redirect: \"error\",\n        headers: {\"Accept\":\"application/json\"},\n        body: new URLSearchParams(new FormData(form))\n      });\n      if (response.status === 401) throw new Error(\"로그인이 만료되었습니다. 새로고침 후 다시 로그인해 주세요.\");\n      if (!response.ok) throw new Error(\"즐겨찾기 저장에 실패했습니다. 다시 시도해 주세요.\");\n      const result = await response.json();\n      if (typeof result.saved !== \"boolean\" || !Number.isInteger(result.count)) throw new Error(\"저장 결과를 확인할 수 없습니다.\");\n      enabled.value = result.saved ? \"0\" : \"1\";\n      button.textContent = result.saved ? \"★\" : \"☆\";\n      button.setAttribute(\"aria-pressed\", String(result.saved));\n      button.setAttribute(\"aria-label\", result.saved ? \"즐겨찾기 해제\" : \"즐겨찾기 추가\");\n      count.textContent = String(result.count);\n      status.textContent = result.saved ? \"즐겨찾기에 저장했습니다.\" : \"즐겨찾기에서 해제했습니다.\";\n      if (favoriteMode && !result.saved) {\n        const card = form.closest(\"article\");\n        // Keep the card's position for this visit; allow immediate undo without jumping.\n        card.classList.add(\"favorite-removed\");\n        card.querySelector(\".favorite-note\").textContent = \"저장 해제됨 · 다시 별표를 눌러 복구할 수 있습니다.\";\n      } else {\n        const card = form.closest(\"article\");\n        card.classList.remove(\"favorite-removed\");\n        card.querySelector(\".favorite-note\").textContent = \"\";\n      }\n    } catch (error) {\n      status.textContent = error.message || \"저장 실패. 다시 시도해 주세요.\";\n    } finally {\n      busy = false;\n      button.disabled = false;\n    }\n  });\n})();"

FAVORITE_SCRIPT += "\n" + "(() => {\n  const grid = document.querySelector(\".grid\");\n  const pages = document.getElementById(\"gallery-pages\");\n  if (!grid || !pages) return;\n  let loading = false;\n  const retries = new WeakMap();\n  grid.addEventListener(\"error\", event => {\n    const image = event.target;\n    if (!(image instanceof HTMLImageElement) || !grid.contains(image)) return;\n    const attempt = retries.get(image) || 0;\n    if (attempt >= 2) return;\n    retries.set(image, attempt + 1);\n    const src = image.currentSrc || image.src;\n    setTimeout(() => {\n      if (!image.isConnected || (image.complete && image.naturalWidth)) return;\n      image.removeAttribute(\"srcset\");\n      const url = new URL(src, location.href);\n      if (url.origin !== location.origin) return;\n      url.searchParams.set(\"retry\", String(attempt + 1));\n      image.src = url.href;\n    }, attempt === 0 ? 3000 : 9000);\n  }, true);\n  let observer;\n  async function next(event) {\n    if (event) event.preventDefault();\n    const link = document.getElementById(\"gallery-next\");\n    if (!link || loading) return;\n    loading = true;\n    if (observer) observer.unobserve(link);\n    const label = \"다음 게시글 불러오기\";\n    link.textContent = \"불러오는 중…\";\n    try {\n      const response = await fetch(link.href, {credentials:\"same-origin\",cache:\"no-store\"});\n      if (!response.ok) throw Error(\"목록을 불러오지 못했습니다.\");\n      const doc = new DOMParser().parseFromString(await response.text(), \"text/html\");\n      const cards = doc.querySelectorAll(\".grid > article\");\n      if (!cards.length || !doc.getElementById(\"gallery-pages\")) throw Error(\"다음 페이지 없음\");\n      const keys = new Set(Array.from(grid.querySelectorAll('input[name=\"key\"]'), input => input.value));\n      for (const card of cards) { const key=card.querySelector('input[name=\"key\"]')?.value; if(key && !keys.has(key)){grid.append(document.importNode(card,true));keys.add(key);} }\n      const following = doc.getElementById(\"gallery-next\");\n      if (following) { link.href = new URL(following.getAttribute(\"href\"), response.url).href; link.textContent = label; }\n      else link.remove();\n    } catch (error) { link.textContent = \"다시 불러오기\"; }\n    finally { loading = false; }\n    const following = document.getElementById(\"gallery-next\");\n    if (following && observer && following.textContent !== \"다시 불러오기\") observer.observe(following);\n  }\n  pages.addEventListener(\"click\", event => {\n    if (event.target.closest(\"#gallery-next\")) next(event);\n  });\n  if (\"IntersectionObserver\" in window) {\n    observer = new IntersectionObserver(entries => {\n      if (entries.some(entry => entry.isIntersecting)) next();\n    }, {rootMargin:\"120px\"});\n    const link = document.getElementById(\"gallery-next\");\n    if (link) observer.observe(link);\n  }\n})();"

FAVORITE_SCRIPT += "\n(() => {\n  const sidebar=document.getElementById(\"gallery-sidebar\");\n  const open=document.getElementById(\"gallery-menu\");\n  const close=document.getElementById(\"gallery-close\");\n  const backdrop=document.getElementById(\"gallery-backdrop\");\n  const content=document.getElementById(\"gallery-main\");\n  const toggle=document.getElementById(\"gallery-theme\");\n  if(!sidebar||!open||!close||!backdrop||!content||!toggle)return;\n  const mobile=window.matchMedia(\"(max-width:760px)\");\n  const setTheme=theme=>{\n    document.documentElement.dataset.theme=theme;\n    toggle.textContent=theme===\"dark\"?\"라이트 모드\":\"다크 모드\";\n    try{localStorage.setItem(\"abyss-ops-theme\",theme)}catch(e){}\n  };\n  let theme=\"dark\";\n  try{if(localStorage.getItem(\"abyss-ops-theme\")===\"light\")theme=\"light\"}catch(e){}\n  setTheme(theme);\n  toggle.addEventListener(\"click\",()=>setTheme(document.documentElement.dataset.theme===\"dark\"?\"light\":\"dark\"));\n  function setDrawer(active,restore=false){\n    active=active&&mobile.matches;\n    sidebar.classList.toggle(\"open\",active);\n    document.body.classList.toggle(\"drawer-active\",active);\n    open.setAttribute(\"aria-expanded\",String(active));\n    backdrop.hidden=!active;\n    sidebar.inert=mobile.matches&&!active;\n    content.inert=active;\n    if(active){sidebar.setAttribute(\"role\",\"dialog\");sidebar.setAttribute(\"aria-modal\",\"true\");close.focus()}\n    else{sidebar.removeAttribute(\"role\");sidebar.removeAttribute(\"aria-modal\");if(restore&&mobile.matches)open.focus()}\n  }\n  open.addEventListener(\"click\",()=>setDrawer(true));\n  close.addEventListener(\"click\",()=>setDrawer(false,true));\n  backdrop.addEventListener(\"click\",()=>setDrawer(false,true));\n  sidebar.addEventListener(\"click\",e=>{if(e.target.closest(\"nav a\"))setDrawer(false)});\n  document.addEventListener(\"keydown\",e=>{\n    if(!sidebar.classList.contains(\"open\"))return;\n    if(e.key===\"Escape\"){e.preventDefault();setDrawer(false,true)}\n    if(e.key===\"Tab\"){\n      const items=[...sidebar.querySelectorAll('a[href],button,input,summary')].filter(el=>!el.disabled&&el.getClientRects().length);\n      if(!items.length)return;\n      if(e.shiftKey&&document.activeElement===items[0]){e.preventDefault();items.at(-1).focus()}\n      else if(!e.shiftKey&&document.activeElement===items.at(-1)){e.preventDefault();items[0].focus()}\n    }\n  });\n  mobile.addEventListener(\"change\",()=>setDrawer(false));\n  window.addEventListener(\"pageshow\",()=>setDrawer(false));\n  document.documentElement.classList.add(\"js-drawer\");\n  setDrawer(false);\n})();"

GALLERY_THEME = ":root{color-scheme:dark;--bg:#181a1e;--surface:#1e2025;--surface2:#26292f;--line:#383b42;--ink:#e7e9ed;--muted:#a7abb5;--accent:#a7c9ef;--green:#86c9aa;--amber:#e6c184;--red:#f1a0a7;--hanayo:#e696b3;--sakihane:#c1afff}\n:root[data-theme=light]{color-scheme:light;--bg:#f5f5f6;--surface:#fff;--surface2:#eeeeF0;--line:#d9dadd;--ink:#22252b;--muted:#616670;--accent:#365f95;--green:#247652;--amber:#916018;--red:#b03542;--hanayo:#a83c66;--sakihane:#6352aa}"
GALLERY_CSS = ":root{color-scheme:dark;--bg:#181a1e;--surface:#1e2025;--surface2:#26292f;--line:#383b42;--ink:#e7e9ed;--muted:#a7abb5;--accent:#a7c9ef;--green:#86c9aa;--amber:#e6c184;--red:#f1a0a7;--hanayo:#e696b3;--sakihane:#c1afff}\n:root[data-theme=light]{color-scheme:light;--bg:#f5f5f6;--surface:#fff;--surface2:#eeeeF0;--line:#d9dadd;--ink:#22252b;--muted:#616670;--accent:#365f95;--green:#247652;--amber:#916018;--red:#b03542;--hanayo:#a83c66;--sakihane:#6352aa}\n*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 system-ui,-apple-system,sans-serif}a{color:var(--accent)}small{font-size:11px;color:var(--muted)}button,input,select{font:inherit;color:var(--ink);background:var(--surface2);border:1px solid var(--line);border-radius:7px;padding:8px 10px;min-width:0}button{cursor:pointer}button:disabled{opacity:.5}a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}main{max-width:1600px;min-height:100vh;margin:auto;padding:24px 24px 24px 248px;min-width:0}header{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:14px}header h1{font-size:22px;letter-spacing:-.5px;margin:0}header small{display:block}.header-title{flex:1;min-width:0}.header-actions{display:flex;gap:6px;align-items:center}.sidebar{position:fixed;inset:0 auto 0 0;width:224px;overflow:auto;overscroll-behavior:contain;z-index:30;background:var(--surface);border-right:1px solid var(--line);padding:22px 13px;display:flex;flex-direction:column;gap:4px}.brand{font-size:19px;font-weight:800;letter-spacing:1px;padding:0 9px 15px}.brand small{display:block;letter-spacing:1.4px;font-weight:600;font-size:10px;margin-top:4px}.nav-group{font-size:11px;font-weight:650;color:var(--muted);padding:12px 10px 4px}.sidebar nav{display:grid;gap:4px}.sidebar nav a,.back-link{display:flex;align-items:center;gap:8px;min-height:40px;text-decoration:none;color:var(--muted);border-radius:7px;padding:9px 11px;overflow-wrap:anywhere}.sidebar nav a:hover,.back-link:hover{background:var(--surface2);color:var(--ink)}.sidebar nav a[aria-current=page]{color:var(--accent);background:var(--surface2);box-shadow:inset 3px 0 var(--accent);font-weight:650}.nav-icon{width:18px;text-align:center;flex-shrink:0}.sidebar .hanayo-label{color:var(--hanayo)}.sidebar .sakihane-label{color:var(--sakihane)}.sidebar-bottom{margin-top:12px;border-top:1px solid var(--line);padding-top:8px}.sidebar-bottom form{margin:5px 0}.sidebar-bottom button{width:100%;min-height:40px}.sidebar details{padding:8px 0;color:var(--muted);font-size:12px}.sidebar summary{cursor:pointer;padding:7px 4px;color:var(--ink)}.sidebar details p{margin:6px 0;overflow-wrap:anywhere}.sidebar details input{width:100%;font-size:16px}.drawer-open,.drawer-close,.drawer-backdrop{display:none}.search{display:flex;gap:6px;margin:0 0 8px;align-items:stretch}.search input[type=search]{flex:1 1 0;min-width:0}.search select,.search button{flex:0 0 auto}.results{display:flex;justify-content:space-between;align-items:center;gap:8px;color:var(--muted);font-size:12px;margin:0 0 10px}.results strong{color:var(--ink);font-weight:650}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,260px),1fr));gap:9px;align-items:start}.grid>p{grid-column:1/-1;color:var(--muted);margin:12px 0}.grid article{background:var(--surface);border:1px solid var(--line);border-radius:9px;padding:9px;min-width:0;overflow:hidden}.grid article.hanayo{border-top:3px solid var(--hanayo)}.grid article.sakihane{border-top:3px solid var(--sakihane)}.cardhead{display:flex;justify-content:space-between;align-items:center;gap:4px;margin-bottom:6px;min-width:0}.cardhead>div{min-width:0;flex:1}.cardhead strong{display:block;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.cardhead small{display:block;font-size:11px;line-height:1.35;overflow-wrap:anywhere}.hanayo .cardhead small{color:var(--hanayo)}.sakihane .cardhead small{color:var(--sakihane)}.star{margin:0;flex-shrink:0}.star button{font-size:23px;line-height:1;min-width:44px;min-height:44px;padding:5px;color:var(--muted)}.star button[aria-pressed=true]{color:var(--amber);border-color:var(--amber);background:var(--surface2)}.photos{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px}.photos a{display:block;min-width:0;overflow:hidden;border-radius:5px;background:var(--bg)}.photos a:only-child{grid-column:1/-1}.photos img{display:block;width:100%;aspect-ratio:4/5;object-fit:contain;background:var(--bg)}.photos a:only-child img{aspect-ratio:4/3}.foot{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:3px;margin-top:5px;font-size:12px}.foot a{display:inline-flex;align-items:center;min-height:30px;text-decoration:none}.favorite-note{display:block;color:var(--muted);overflow-wrap:anywhere}.favorite-note:empty{display:none}.favorite-removed{opacity:.72}#gallery-pages{display:flex;justify-content:center;gap:6px;margin:12px 0}#gallery-pages a{padding:9px 13px;border:1px solid var(--line);border-radius:7px;text-decoration:none;background:var(--surface2)}#favorite-status{position:fixed;bottom:12px;bottom:calc(12px + env(safe-area-inset-bottom));left:50%;transform:translateX(-50%);max-width:90vw;z-index:35;background:var(--surface2);color:var(--ink);border:1px solid var(--line);padding:9px 12px;border-radius:7px;font-size:12px;pointer-events:none}#favorite-status:empty{display:none}\n@media(max-width:1000px){main{padding-left:204px}.sidebar{width:180px;padding:19px 9px}}\n@media(max-width:760px){main{padding:8px 8px calc(18px + env(safe-area-inset-bottom))}.sidebar{position:static;width:auto;border-right:0;border-bottom:1px solid var(--line);padding:10px}.sidebar nav{grid-template-columns:repeat(2,minmax(0,1fr))}header{gap:6px;margin:0 0 8px;padding:4px 0;min-height:44px}header h1{font-size:18px;line-height:1.25}header small{font-size:11px}.header-actions button{font-size:12px;min-height:44px;padding:6px 8px}.search{gap:4px;margin-bottom:6px}.search input[type=search],.search select{font-size:16px;min-height:44px;padding:6px}.search select{max-width:94px}.search button{min-height:44px;padding:6px 8px}.results{margin-bottom:6px}.grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:6px}.grid article{padding:6px;border-radius:7px}.cardhead{margin-bottom:4px;gap:2px}.cardhead strong{font-size:12px}.cardhead small{font-size:10px}.star button{min-width:44px;min-height:44px;font-size:21px;border-color:transparent;background:transparent}.star button[aria-pressed=true]{border-color:transparent;background:transparent}.photos{gap:3px}.photos img,.photos a:only-child img{aspect-ratio:1/1;max-height:210px}.foot{font-size:11px;margin-top:3px}.foot a{min-height:32px}.favorite-note{font-size:10px}.js-drawer .sidebar{position:fixed;inset:0 auto 0 0;width:min(280px,86vw);padding:12px 10px calc(12px + env(safe-area-inset-bottom));border:0;border-right:1px solid var(--line);transform:translateX(-105%);visibility:hidden;transition:transform .16s ease,visibility .16s}.js-drawer .sidebar nav{grid-template-columns:1fr}.js-drawer .sidebar nav a,.js-drawer .back-link{min-height:44px}.js-drawer .sidebar.open{transform:translateX(0);visibility:visible}.js-drawer .drawer-open,.js-drawer .drawer-close{display:inline-flex;align-items:center;justify-content:center;min-width:44px;min-height:44px;padding:6px;font-size:20px}.js-drawer .drawer-close{position:absolute;right:10px;top:10px}.js-drawer .brand{padding-right:48px}.js-drawer .drawer-backdrop:not([hidden]){display:block;position:fixed;inset:0;width:100%;height:100%;border:0;border-radius:0;background:#0009;z-index:29}.js-drawer header{position:sticky;top:0;z-index:10;background:var(--bg)}body.drawer-active{overflow:hidden}}\n@media(max-width:359px){.grid{grid-template-columns:minmax(0,1fr)}.photos a:only-child img{aspect-ratio:4/3;max-height:205px}.photos img{max-height:170px}}\n@media(prefers-reduced-motion:reduce){.sidebar{transition:none!important}}\n"

def gallery(root,query="",page=0,group="",sort="new",favorites=False,owner=""):
    from urllib.parse import urlencode
    esc=html.escape
    saved=favorite_keys(root,owner)
    rows,next_rows,total,page=gallery_page(root,query,page,group,sort,favorites,saved)
    queue_previews(root,[*rows,*next_rows])
    def url(p=0,g=group,f=favorites):
        return "?"+urlencode({"q":query,"group":g,"sort":sort,"page":p,"favorites":int(f)})
    cards=[]
    for item in rows:
        key=item["key"]
        marked=key in saved
        group_label=" · ".join(GROUP_NAMES[g] for g in sorted(item["groups"])) or "미분류"
        original='<a rel="noreferrer" target="_blank" href="'+esc(item["source"],quote=True)+'">X 원문</a>' if item["source"] else '<small>원문 미확인</small>'
        pics=[]
        for i,path in enumerate(item["paths"]):
            src="image?path="+quote(path,safe="")
            small=esc(src+"&thumb=1&size=320",quote=True)
            large=esc(src+"&thumb=1&size=480",quote=True)
            priority=' loading="eager" fetchpriority="high"' if len(cards)==0 and i==0 else ' loading="lazy"'
            pics.append('<a href="'+esc(src,quote=True)+'" target="_blank" rel="noopener"><img'+priority+' decoding="async" src="'+large+'" srcset="'+small+' 320w, '+large+' 480w" sizes="(max-width: 359px) 300px, (max-width: 760px) 44vw, 480px" alt="팬아트 '+str(i+1)+' · 원본 보기"></a>')
        star='<form class="star" method="post" action="/fanart-archive/favorite"><input type="hidden" name="key" value="'+esc(key,quote=True)+'"><input type="hidden" name="enabled" value="'+("0" if marked else "1")+'"><input type="hidden" name="return" value="'+esc(url(page),quote=True)+'"><button type="submit" aria-label="'+("즐겨찾기 해제" if marked else "즐겨찾기 추가")+'" aria-pressed="'+str(marked).lower()+'">'+("★" if marked else "☆")+'</button></form>'
        color=next(iter(item["groups"])) if len(item["groups"])==1 else ""
        cards.append('<article class="'+color+'"><div class="cardhead"><div><strong>'+esc(item["artist"] or "작가 미확인")+'</strong><small>'+esc(group_label)+' · 사진 '+str(len(pics))+'장</small></div>'+star+'</div><div class="photos">'+''.join(pics)+'</div><div class="foot">'+original+'<small class="favorite-note"></small></div></article>')
    tabs=''.join('<a href="'+esc(url(g=g),quote=True)+'"'+(' aria-current="page"' if g==group else '')+'><span class="nav-icon '+cls+'" aria-hidden="true">'+icon+'</span>'+label+'</a>' for g,label,icon,cls in (("","전체 캐릭터","▦",""),("hanayo","하나요 히요리","●","hanayo-label"),("sakihane","사키하네 후야","●","sakihane-label"),("unknown","미분류","○","")))
    modes='<a href="'+esc(url(f=False),quote=True)+'"'+(' aria-current="page"' if not favorites else '')+'><span class="nav-icon" aria-hidden="true">▣</span>전체 게시글</a><a href="'+esc(url(f=True),quote=True)+'"'+(' aria-current="page"' if favorites else '')+'><span class="nav-icon" aria-hidden="true">★</span>내 즐겨찾기 (<span id="favorite-count">'+str(len(saved))+'</span>)</a>'
    options=''.join('<option value="'+v+'"'+(' selected' if v==sort else '')+'>'+label+'</option>' for v,label in (("new","최신순"),("artist","작가별")))
    pages=('<a href="'+esc(url(page-1),quote=True)+'">이전</a>' if page else '')+('<a id="gallery-next" href="'+esc(url(page+1),quote=True)+'">다음 게시글 불러오기</a>' if (page+1)*PAGE_SIZE<total else '')
    account=('<details><summary>내 보관함 · 기기 연동</summary><p>비밀 코드는 안전한 곳에 보관하세요. 코드를 가진 사람은 내 보관함을 사용할 수 있습니다.</p><input readonly aria-label="내 보관함 코드" value="'+esc(owner,quote=True)+'"><form method="post" action="/fanart-archive/owner"><input name="code" type="password" required minlength="43" maxlength="43" placeholder="기존 보관함 코드"><button>보관함 연결</button></form><p>연결하면 이 브라우저의 보관함이 전환됩니다. 기존 목록은 삭제되지 않습니다.</p></details>' if valid_owner(owner) else '')
    current=GROUP_NAMES.get(group,"미분류" if group=="unknown" else "전체 캐릭터")
    current=("즐겨찾기 · " if favorites else "")+current
    return """<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>MYSTIC · 팬아트</title><style>"""+GALLERY_CSS+"""</style></head><body><aside class="sidebar" id="gallery-sidebar" aria-label="팬아트 갤러리 메뉴"><button type="button" id="gallery-close" class="drawer-close" aria-label="메뉴 닫기">×</button><div class="brand">MYSTIC<small>PRIVATE GALLERY</small></div><div class="nav-group">보관함</div><nav aria-label="게시글 보기">"""+modes+"""</nav><div class="nav-group">캐릭터</div><nav aria-label="캐릭터 분류">"""+tabs+"""</nav><div class="sidebar-bottom">"""+account+"""<a class="back-link" href="https://114130lena.github.io/abyss-bot/">← MYSTIC</a><form method="post" action="/fanart-archive/logout"><button>로그아웃</button></form></div></aside><button type="button" class="drawer-backdrop" id="gallery-backdrop" aria-label="메뉴 닫기" tabindex="-1" hidden></button><main id="gallery-main"><header><button type="button" class="drawer-open" id="gallery-menu" aria-label="갤러리 메뉴 열기" aria-controls="gallery-sidebar" aria-expanded="false">☰</button><div class="header-title"><h1>팬아트 갤러리</h1><small>"""+esc(current)+"""</small></div><div class="header-actions"><button type="button" id="gallery-theme" aria-label="화면 색상 전환">라이트 모드</button></div></header><form class="search"><input type="search" name="q" aria-label="작가 · 원문 검색" placeholder="작가 · 원문 검색" value=""" + '"' + esc(query,quote=True)+'"><input type="hidden" name="group" value="'+esc(group,quote=True)+'"><input type="hidden" name="favorites" value="'+str(int(favorites))+'"><select name="sort" aria-label="정렬">'+options+'</select><button>검색</button></form><div class="results"><strong>'+str(total)+'개 게시글</strong><span>'+str(page+1)+' 페이지</span></div><div class="grid">'+(''.join(cards) or '<p>표시할 게시글이 없습니다.</p>')+'</div><nav id="gallery-pages" aria-label="게시글 페이지">'+pages+'</nav><div id="favorite-status" role="status" aria-live="polite"></div><script src="favorite.js" defer></script></main></body></html>'


# Fixed public channel statistics only. This cache contains no gallery data,
# credentials, request parameters, or server resource information.
LIVE_STATS_ORIGIN = "https://114130lena.github.io"
LIVE_STATS_LOCK = threading.Lock()
LIVE_STATS_BODY = b'{"version":1,"checked_at":null,"creators":{}}'

def live_state_token(root, creators):
    # Watch the bot's existing atomic state file only for status/session changes.
    # Do not publish its contents or change the notification worker.
    try:
        data=json.loads((root/"live_state.json").read_text())
        return tuple((str(data.get(cid,{}).get("status","")),str(data.get(cid,{}).get("live_id","")),str(data.get(cid,{}).get("open_date",""))) for cid,_ in creators.values())
    except (OSError,ValueError,TypeError,AttributeError):
        return None

def refresh_public_live_stats():
    try:
        from creator_public_metrics import collect, merge, CREATORS
    except ImportError:
        from scripts.creator_public_metrics import collect, merge, CREATORS
    global LIVE_STATS_BODY
    previous = {}
    while True:
        started = time.monotonic()
        token = live_state_token(ROOT, CREATORS)
        interval = 60
        try:
            data = merge(previous, collect())
            if any(row["status"]=="OPEN" and not row.get("thumbnail_url") for row in data["creators"].values()):
                interval = 15
            if token is not None and any(status in ("OPEN","CLOSE","CLOSED") and data["creators"][key]["status"] != ("OPEN" if status=="OPEN" else "CLOSED") for key,(status,_,_) in zip(CREATORS,token)):
                interval = 15
            # Only public metrics needed by the main dashboard; never send sample histories.
            for row in data["creators"].values():
                row.pop("samples", None)
                row.pop("average", None)
                row.pop("sample_count", None)
                row.pop("youtube", None)
                row.pop("youtube_at", None)
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            previous = data
            with LIVE_STATS_LOCK:
                LIVE_STATS_BODY = body
        except Exception as exc:
            logging.warning("PUBLIC_LIVE_STATS unavailable: %s", type(exc).__name__)
        # Keep ordinary traffic at the original rate. Recollect promptly when
        # the existing CHZZK bot detects a new session or broadcast ending.
        deadline = max(time.monotonic()+2, started+interval)
        while time.monotonic() < deadline:
            time.sleep(min(2, max(0, deadline-time.monotonic())))
            current = live_state_token(ROOT, CREATORS)
            if current is not None and current != token:
                break

UPLOAD_LOCK=threading.Lock()

class Handler(BaseHTTPRequestHandler):
    def allowed_host(self):
        return self.headers.get("Host","") in ("127.0.0.1:18765","localhost:18765")

    def cookie_token(self):
        try:
            jar=SimpleCookie(self.headers.get("Cookie",""))
            return jar[COOKIE].value if COOKIE in jar else ""
        except CookieError:
            return ""

    def owner_token(self):
        try:
            jar=SimpleCookie(self.headers.get("Cookie",""))
            token=jar[OWNER_COOKIE].value if OWNER_COOKIE in jar else ""
            return token if valid_owner(token) else ""
        except CookieError:
            return ""

    def owner_redirect(self,token):
        self.send_response(303)
        self.send_header("Location",PUBLIC_PATH)
        self.send_header("Cache-Control","no-store")
        self.send_header("Set-Cookie",f"{OWNER_COOKIE}={token}; Path={PUBLIC_PATH}; Max-Age={OWNER_SECONDS}; HttpOnly; Secure; SameSite=Lax")
        self.end_headers()

    def html_response(self,status,body):
        data=body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def redirect(self,token="",clear=False):
        self.send_response(303)
        self.send_header("Location",PUBLIC_PATH)
        self.send_header("Cache-Control","no-store")
        age=0 if clear else SESSION_SECONDS
        self.send_header("Set-Cookie",f"{COOKIE}={token}; Path={PUBLIC_PATH}; Max-Age={age}; HttpOnly; Secure; SameSite=Lax")
        self.end_headers()

    def upload_token(self):
        try:
            jar=SimpleCookie(self.headers.get("Cookie",""))
            return jar["abyss_image_admin"].value if "abyss_image_admin" in jar else ""
        except CookieError:
            return ""

    def upload_redirect(self, token=""):
        self.send_response(303)
        self.send_header("Location", PUBLIC_PATH+"uploads")
        self.send_header("Cache-Control","no-store")
        self.send_header("Set-Cookie", "abyss_image_admin="+token+"; Path="+PUBLIC_PATH+"uploads; HttpOnly; Secure; SameSite=Strict")
        self.end_headers()

    def upload_json(self,status,data):
        body=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def upload_route(self, route, query, post=False):
        import image_upload_ui as ui
        import manual_media as media
        config=auth_config()
        sessions=ROOT/"image_admin_sessions"
        def login(message=""):
            self.html_response(200,ui.LOGIN.replace("MESSAGE", "<p>"+html.escape(message)+"</p>" if message else ""))
        if not config:
            login("팬아트 아카이브 인증 설정을 확인해 주세요.");return
        if route=="/uploads/login" and post:
            try:
                length=int(self.headers.get("Content-Length","0"))
                if not 0<length<=2048 or self.headers.get_content_type()!="application/x-www-form-urlencoded":
                    raise ValueError()
                password=parse_qs(self.rfile.read(length).decode(),max_num_fields=2).get("password",[""])[0]
                ok=verify_password(password,config,login_client(self.client_address[0],self.headers.get("X-Forwarded-For","")))
                if not ok:
                    login("비밀번호가 올바르지 않거나 로그인 시도가 너무 많습니다.");return
                sessions.mkdir(mode=0o700,exist_ok=True)
                self.upload_redirect(create_session(sessions,config));return
            except (OSError,ValueError,sqlite3.Error):
                self.send_error(400);return
        if not valid_session(sessions,self.upload_token(),config):
            if route=="/uploads" and not post:
                login();return
            self.send_error(401);return
        if route=="/uploads" and not post:
            self.html_response(200,ui.PAGE);return
        if route=="/uploads/script.js" and not post:
            body=ui.SCRIPT.encode();self.send_response(200)
            self.send_header("Content-Type","text/javascript; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body);return
        if route=="/uploads/logout" and post:
            revoke_session(sessions,self.upload_token());self.upload_redirect();return
        group=query.get("group",[""])[0]
        kind=query.get("kind",[""])[0]
        base=ROOT/"creator_media"
        try:
            if group not in media.GROUPS:
                raise ValueError("invalid creator")
            if route=="/uploads/list" and not post:
                from community_dashboard import KST, _banner_group
                from datetime import datetime
                now=datetime.now(KST)
                day=now.date().isoformat()
                override=media.hub_override(base,day)
                if override:
                    selected=override[1] if override[0]==group else None
                else:
                    selected=media.hub_selected_id(base,group,day) if _banner_group(now)==group else None
                items={k:[meta for _,meta in media.entries(base,group,k)] for k in media.KINDS}
                items["hub"]=[{"sha256":media.HUB_ORIGINAL,"artist":"기존 대문","original":True},*items["hub"]]
                for item in items["hub"]:
                    item["current"]=item["sha256"]==selected
                self.upload_json(200,items);return
            if route=="/uploads/image" and not post:
                digest=query.get("id",[""])[0]
                mime="image/jpeg"
                if kind=="hub" and digest==media.HUB_ORIGINAL:
                    from resilience import _ERROR_IMAGES
                    _,filename,mime=_ERROR_IMAGES[group]
                    match=Path(__file__).with_name(filename)
                else:
                    match=next((path for path,meta in media.entries(base,group,kind) if meta["sha256"]==digest),None)
                if not match:
                    self.send_error(404);return
                body=match.read_bytes()
                self.send_response(200);self.send_header("Content-Type",mime)
                self.send_header("Cache-Control","private, no-store");self.send_header("Content-Length",str(len(body)))
                self.send_header("X-Content-Type-Options","nosniff");self.end_headers();self.wfile.write(body);return
            if route=="/uploads/add" and post:
                mode=query.get("mode",["plus"])[0]
                if mode not in ("plus","immediate") or (mode=="immediate" and kind!="hub"):
                    raise ValueError("invalid upload mode")
                length=int(self.headers.get("Content-Length","0"))
                if not 0<length<=media.MAX_UPLOAD or self.headers.get_content_type()!="application/octet-stream" or query.get("permission")!=["1"]:
                    raise ValueError("invalid upload")
                if not UPLOAD_LOCK.acquire(blocking=False):
                    self.upload_json(429,{"error":"다른 업로드 처리 중입니다. 잠시 후 다시 시도하세요."});return
                try:
                    self.connection.settimeout(25)
                    raw=self.rfile.read(length)
                    if len(raw)!=length:
                        raise ValueError("incomplete upload")
                    digest,added=media.store(base,group,kind,raw,query.get("artist",[""])[0],query.get("source",[""])[0])
                    if mode=="immediate":
                        from community_dashboard import KST
                        from datetime import datetime
                        media.set_hub_override(base,group,digest,datetime.now(KST).date().isoformat())
                finally:
                    UPLOAD_LOCK.release()
                self.upload_json(200,{"id":digest,"added":added,"mode":mode});return
            if route=="/uploads/delete" and post:
                with UPLOAD_LOCK:
                    media.remove(base,group,kind,query.get("id",[""])[0])
                self.upload_json(200,{"deleted":True});return
        except ValueError as exc:
            self.upload_json(400,{"error":str(exc)});return
        except (OSError,sqlite3.Error):
            self.upload_json(503,{"error":"이미지 저장소를 확인하세요."});return
        self.send_error(404)

    def do_POST(self):
        if not self.allowed_host() or self.headers.get("Origin")!=PUBLIC_ORIGIN:
            self.send_error(403);return
        url=urlsplit(self.path)
        route=url.path
        if route.startswith("/uploads/"):
            self.upload_route(route,parse_qs(url.query),post=True);return
        if route=="/owner":
            if not valid_session(ROOT,self.cookie_token(),auth_config()):
                self.send_error(401);return
            try:
                length=int(self.headers.get("Content-Length","0"))
                if not 0<length<=2048 or self.headers.get_content_type()!="application/x-www-form-urlencoded":
                    self.send_error(400);return
                code=parse_qs(self.rfile.read(length).decode("utf-8"),max_num_fields=2).get("code",[""])[0].strip()
                if not valid_owner(code):
                    self.send_error(400);return
            except (ValueError,UnicodeError):
                self.send_error(400);return
            self.owner_redirect(code);return
        if route=="/favorite":
            if not valid_session(ROOT,self.cookie_token(),auth_config()):
                self.send_error(401);return
            try:
                length=int(self.headers.get("Content-Length","0"))
                if not 0<length<=2048 or self.headers.get_content_type()!="application/x-www-form-urlencoded":
                    self.send_error(400);return
                data=parse_qs(self.rfile.read(length).decode("utf-8"),max_num_fields=4)
                key=data.get("key",[""])[0]
                enabled=data.get("enabled",[""])[0]
                if enabled not in ("0","1") or len(key)>80 or not set_favorite(ROOT,key,enabled=="1",self.owner_token()):
                    self.send_error(400);return
                back=data.get("return",[""])[0]
                if not back.startswith("?") or len(back)>1024 or any(ord(c)<32 or ord(c)>126 for c in back):
                    back=""
            except (ValueError,UnicodeError):
                self.send_error(400);return
            except (OSError,sqlite3.Error):
                self.send_error(503,"Favorite storage unavailable");return
            if self.headers.get("Accept")=="application/json":
                try:
                    saved=favorite_keys(ROOT,self.owner_token())
                    body=json.dumps({"saved":key in saved,"count":len(saved)}).encode()
                except (OSError,sqlite3.Error):
                    self.send_error(503,"Favorite storage unavailable");return
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)))
                self.send_header("Cache-Control","no-store")
                self.send_header("X-Content-Type-Options","nosniff")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(303)
            self.send_header("Location",PUBLIC_PATH+back)
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            return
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
        verified=verify_password(password,config,login_client(self.client_address[0],self.headers.get("X-Forwarded-For","")))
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
        if u.path=="/uploads" or u.path.startswith("/uploads/"):
            self.upload_route(u.path,q);return
        if u.path=="/creator-live.json" and not u.query:
            # Only fixed public channel and schedule fields are exposed; the gallery
            # authentication check remains mandatory for every other path.
            with LIVE_STATS_LOCK:
                data=json.loads(LIVE_STATS_BODY)
            # Read the small, atomic schedule state on demand, independently
            # of channel statistics and the slower GitHub Pages export.
            try:
                from creator_home_summary import project_schedule
            except ImportError:
                from scripts.creator_home_summary import project_schedule
            data["schedule_summary"]=project_schedule(ROOT, int(time.time()))
            body=json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type","application/json; charset=utf-8")
            self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-store")
            self.send_header("Access-Control-Allow-Origin",LIVE_STATS_ORIGIN)
            self.send_header("X-Content-Type-Options","nosniff")
            self.end_headers()
            self.wfile.write(body)
            return
        if not valid_session(ROOT,self.cookie_token(),auth_config()):
            if u.path=="/":
                self.html_response(200,login_page());return
            self.send_error(401);return
        if u.path=="/favorite.js":
            body=FAVORITE_SCRIPT.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type","text/javascript; charset=utf-8")
            self.send_header("Content-Length",str(len(body)))
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.end_headers()
            self.wfile.write(body)
            return
        if u.path=="/image":
            p=image_path(ROOT,q.get("path",[""])[0])
            if p is None: self.send_error(404);return
            fallback=False
            if q.get("thumb")==["1"]:
                # Sized gallery requests never stream the original. Legacy
                # clients retain their authenticated original fallback.
                size_arg=q.get("size",[""])[0]
                if size_arg not in ("","320","480"):
                    self.send_error(400);return
                size=int(size_arg or "480")
                try:
                    preview=thumbnail(ROOT,p,size) if size_arg else thumbnail(ROOT,p)
                    if preview is None and size_arg:
                        alternate=thumbnail_target(ROOT,p,480 if size==320 else 320)
                        if not alternate.parent.is_symlink() and not alternate.is_symlink() and alternate.is_file(): preview=alternate
                except OSError as exc:
                    logging.warning("GALLERY_THUMB_FAILED type=%s",type(exc).__name__)
                    preview=None
                if preview is not None:
                    p=preview
                elif size_arg:
                    queue_previews(ROOT,[{"paths":[q.get("path",[""])[0]]}])
                    self.send_response(503);self.send_header("Retry-After","3");self.send_header("Cache-Control","no-store");self.send_header("Content-Length","0");self.end_headers();return
                else:
                    fallback=True
                    logging.info("GALLERY_THUMB_ORIGINAL_FALLBACK")
            try:
                st=p.stat()
            except OSError: self.send_error(404);return
            etag='"'+hashlib.sha256(f"{p}:{st.st_mtime_ns}:{st.st_size}".encode()).hexdigest()+'"'
            if not fallback and self.headers.get("If-None-Match")==etag:
                self.send_response(304);self.send_header("ETag",etag);self.send_header("Cache-Control","private, no-cache");self.end_headers();return
            self.send_response(200);self.send_header("Content-Type",mimetypes.guess_type(p.name)[0] or "application/octet-stream");self.send_header("Content-Length",str(p.stat().st_size));self.send_header("X-Content-Type-Options","nosniff");self.send_header("Cache-Control","private, no-store" if fallback else "private, no-cache");self.send_header("ETag",etag);self.end_headers()
            import shutil
            with p.open("rb") as f: shutil.copyfileobj(f,self.wfile)
            return
        if u.path!="/": self.send_error(404);return
        owner=self.owner_token()
        if not owner:
            self.owner_redirect(secrets.token_urlsafe(32));return
        try: page=max(0,min(100000,int(q.get("page",["0"])[0])))
        except ValueError: page=0
        self.html_response(200,gallery(ROOT,q.get("q",[""])[0][:120],page,q.get("group",[""])[0],q.get("sort",["new"])[0],q.get("favorites",["0"])[0]=="1",owner))
    def log_message(self,*args): pass

if __name__=="__main__":
    threading.Thread(target=refresh_public_live_stats,name="public-live-stats",daemon=True).start()
    threading.Thread(target=warm_previews,name="gallery-preview-warm",daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1",18765),Handler).serve_forever()

