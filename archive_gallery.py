"""Private, read-only gallery. Bind loopback only; access via SSH tunnel."""
import html
import mimetypes
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs,quote
from pathlib import Path
from contextlib import closing
import json
import hashlib
from functools import lru_cache

@lru_cache(maxsize=8192)
def digest(path, size, mtime, ctime):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()
from archive_store import ROOT,connect
PAGE_SIZE=40

def images(root,query="",page=0,group="",sort="newest"):
    with closing(connect(root)) as db:
        rows=db.execute("SELECT relative_path,bytes,mtime_ns FROM images WHERE available=1 ORDER BY mtime_ns DESC").fetchall()
        # Build associations from actual recorded metadata; never guess artist.
        meta={}
        for payload, in db.execute("SELECT payload FROM records WHERE kind LIKE 'media:%'"):
            obj=json.loads(payload)
            items=obj if isinstance(obj,list) else [obj]
            for item in items:
                if not isinstance(item,dict): continue
                for p in [item.get("original_path"),item.get("banner_path"),item.get("profile_path"),*(item.get("cached_files") or [])]:
                    if isinstance(p,str): meta.setdefault(p,item)
        selected=[]
        for path,size,mtime in rows:
            m=meta.get(path,{})
            g=m.get("group","")
            if not g:
                parts=Path(path).parts
                g=next((v for v in parts if v in ("hanayo","sakihane")),"")
            artist=str(m.get("artist",""))
            source=str(m.get("post_url",""))
            if group and group!=g: continue
            if query.casefold() not in " ".join((path,artist,source,g)).casefold(): continue
            selected.append(dict(path=path,size=size,group=g,artist=artist,source=source,mtime=mtime))
        if sort == "oldest": selected.sort(key=lambda x:(x["mtime"],x["path"]))
        elif sort == "artist": selected.sort(key=lambda x:(not bool(x["artist"]),x["artist"].casefold(),-x["mtime"],x["path"]))
        sizes={}
        for item in selected: sizes[item["size"]]=sizes.get(item["size"],0)+1
        seen={}
        unique=[]
        base=(Path(root)/"creator_media").resolve()
        for item in selected:
            item["sources"]=[item["source"]] if item["source"] else []
            if sizes[item["size"]]>1:
                try:
                    p=(base/item["path"]).resolve()
                    if not p.is_relative_to(base): continue
                    st=p.stat()
                    key=(st.st_size,digest(str(p),st.st_size,st.st_mtime_ns,st.st_ctime_ns))
                    if key in seen:
                        prior=seen[key]
                        if item["source"] and item["source"] not in prior["sources"]: prior["sources"].append(item["source"])
                        continue
                    seen[key]=item
                except OSError: pass
            unique.append(item)
        return unique[page*PAGE_SIZE:(page+1)*PAGE_SIZE],len(unique)

def image_path(root,relative):
    base=(Path(root)/"creator_media").resolve()
    if not relative or Path(relative).is_absolute() or ".." in Path(relative).parts: return None
    path=(base/relative).resolve()
    if not path.is_relative_to(base) or not path.is_file() or path.suffix.lower() not in (".jpg",".jpeg",".png",".webp",".gif",".avif"): return None
    with closing(connect(root)) as db:
        if not db.execute("SELECT 1 FROM images WHERE relative_path=? AND available=1",(relative,)).fetchone(): return None
    return path

def gallery(root,query="",page=0,group="",sort="newest"):
    esc=html.escape
    rows,total=images(root,query,page,group,sort)
    def url(p): return "?q="+quote(query)+"&group="+quote(group)+"&sort="+quote(sort)+"&page="+str(p)
    cards=[]
    last_artist=None
    for item in rows:
        if sort=="artist" and item["artist"].casefold()!=last_artist:
            last_artist=item["artist"].casefold()
            cards.append('<h2 style="grid-column:1/-1">'+esc(item["artist"] or "작가 미확인")+'</h2>')
        src="/image?path="+quote(item["path"],safe="")
        original="".join('<a rel="noreferrer" target="_blank" href="'+esc(source,quote=True)+'">원문</a>' if source.startswith(("https://x.com/","https://twitter.com/")) else "" for source in item["sources"])
        cards.append('<article><a href="'+esc(src,quote=True)+'"><img loading="lazy" src="'+esc(src,quote=True)+'" alt=""></a><p>'+esc(item["artist"] or "작가 미확인")+' · '+esc(item["group"] or "미분류")+'</p>'+original+'</article>')
    return """<!doctype html><html lang=ko><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>ABYSS · Private Gallery</title><style>
*{box-sizing:border-box}body{font:15px system-ui;background:#f4f6fb;color:#18243a;margin:0}main{max-width:1400px;margin:auto;padding:24px}header{background:linear-gradient(125deg,#24365e,#6b4cb0);color:white;padding:28px;border-radius:20px}form{display:flex;gap:10px;flex-wrap:wrap;margin:24px 0}input,select,button{font:inherit;padding:12px;border:1px solid #d3dae7;border-radius:10px;background:white}input{flex:1;min-width:160px}button{background:#5545ad;color:white}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:14px}article{background:white;border:1px solid #e0e5ef;border-radius:14px;overflow:hidden;padding:8px}img{width:100%;aspect-ratio:4/5;object-fit:contain;background:#edf0f5;border-radius:8px}p{overflow-wrap:anywhere}a{color:#5545ad}nav{margin:22px 0;display:flex;gap:20px}</style><main><header><small>ABYSS / PRIVATE COLLECTION</small><h1>팬아트 갤러리</h1><p>서버 보관 이미지 · 비공개 읽기 전용</p></header>"""+'<form><input name=q placeholder="작가 · 파일 · 원문 검색" value="'+esc(query,quote=True)+'"><select name=group>'+''.join('<option value="'+v+'"'+(' selected' if v==group else '')+'>'+label+'</option>' for v,label in (("","전체"),("hanayo","히요리"),("sakihane","후야")))+'</select><select name=sort>'+''.join('<option value="'+v+'"'+(' selected' if v==sort else '')+'>'+label+'</option>' for v,label in (("newest","최신순"),("oldest","오래된순"),("artist","작가별")))+'</select><button>검색</button></form><p>'+str(total)+'개 파일 · '+str(page+1)+' 페이지</p><div class=grid>'+''.join(cards)+'</div><nav>'+('<a href="'+esc(url(page-1),quote=True)+'">이전</a>' if page else '')+('<a href="'+esc(url(page+1),quote=True)+'">다음</a>' if (page+1)*PAGE_SIZE<total else '')+'</nav></main></html>'

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host","") not in ("127.0.0.1:18765","localhost:18765"):
            self.send_error(403);return
        u=urlsplit(self.path); q=parse_qs(u.query)
        if u.path=="/image":
            p=image_path(ROOT,q.get("path",[""])[0])
            if p is None: self.send_error(404);return
            self.send_response(200);self.send_header("Content-Type",mimetypes.guess_type(p.name)[0] or "application/octet-stream");self.send_header("Content-Length",str(p.stat().st_size));self.send_header("X-Content-Type-Options","nosniff");self.end_headers()
            import shutil
            with p.open("rb") as f: shutil.copyfileobj(f,self.wfile)
            return
        if u.path!="/": self.send_error(404);return
        try: page=max(0,min(100000,int(q.get("page",["0"])[0])))
        except ValueError: page=0
        body=gallery(ROOT,q.get("q",[""])[0][:120],page,q.get("group",[""])[0],q.get("sort",["newest"])[0]).encode()
        self.send_response(200);self.send_header("Content-Type","text/html; charset=utf-8");self.send_header("Cache-Control","no-store");self.send_header("Content-Security-Policy","default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'");self.end_headers();self.wfile.write(body)
    def log_message(self,*args): pass

if __name__=="__main__":
    ThreadingHTTPServer(("127.0.0.1",18765),Handler).serve_forever()
