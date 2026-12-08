"""Cache discovered hashtag art media for review without auto-republishing.

Only HTTPS pbs.twimg.com media; images are stored under fanart_candidates
and never referenced by the public random banner pool.
"""
import hashlib,io,json,logging,os,tempfile,shutil,fcntl,sqlite3
from pathlib import Path
from urllib.parse import urlsplit
import requests
from PIL import Image,ImageOps
from fanart_discovery import BASE,QUEUE,read,write
CACHE=BASE/"fanart_candidates"
MAX_BYTES=12*1024*1024
MAX_PER_RUN=75
MAX_PIXELS=24_000_000
MIN_FREE_BYTES=1024**3

def retrieve(session,url):
    p=urlsplit(str(url))
    if p.scheme!="https" or p.hostname!="pbs.twimg.com" or not p.path.startswith("/media/"):
        raise ValueError("Not a verified X image URL")
    with tempfile.TemporaryFile() as raw, session.get(url,timeout=18,stream=True,allow_redirects=False) as response:
        response.raise_for_status()
        if not response.headers.get("Content-Type","").lower().startswith("image/"):
            raise ValueError("Not an image")
        size=0
        for part in response.iter_content(65536):
            size+=len(part)
            if size>MAX_BYTES:raise ValueError("Oversize image")
            raw.write(part)
        raw.seek(0)
        with Image.open(raw) as image:
            if image.width<160 or image.height<160 or image.width>8192 or image.height>8192 or image.width*image.height>MAX_PIXELS:
                raise ValueError("Image dimensions invalid")
            image.verify()
        raw.seek(0)
        with Image.open(raw) as image:
            with ImageOps.exif_transpose(image) as oriented, oriented.convert("RGB") as rgb, io.BytesIO() as dest:
                rgb.save(dest,format="JPEG",quality=93)
                data=dest.getvalue()
    return data,hashlib.sha256(data).hexdigest()

def run(session=None):
    if session is None:
        with requests.Session() as owned:
            return run(owned)
    from fanart_weekly_cleanup import retired_candidates, disk_percent, PRESSURE_PERCENT
    from archive_gallery import post_key
    BASE.mkdir(parents=True,exist_ok=True)
    fd=os.open(BASE/'.candidate_storage.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'a') as lock:
        try: fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return {'cached':0,'failed':0,'publicly_approved':0,'status':'storage_busy'}
        try: retired_paths,retired_posts=retired_candidates(BASE.parent)
        except (OSError,ValueError,sqlite3.Error): return {'cached':0,'failed':0,'publicly_approved':0,'status':'retirement_unverified'}
        return _run_locked(session,retired_paths,retired_posts)

def _run_locked(session,retired_paths,retired_posts):
    from fanart_weekly_cleanup import disk_percent, PRESSURE_PERCENT
    from archive_gallery import post_key
    queue=read(QUEUE)
    stored=0;failed=0;changed=False
    for key,item in queue.items():
        if stored>=MAX_PER_RUN:break
        if not isinstance(item,dict) or item.get("review_status")=="blocked" or item.get("cache_retired"):continue
        if item.get("group") not in ("hanayo","sakihane"):continue
        if post_key(str(item.get("post_url") or "")) in retired_posts: continue
        existing=item.get("cached_files",[])
        if existing and all((BASE/p).is_file() for p in existing if isinstance(p,str)):
            continue
        files=[p for p in existing if isinstance(p,str) and (BASE/p).is_file()]
        for url in item.get("image_urls",[])[:4]:
            try:
                if stored>=MAX_PER_RUN or shutil.disk_usage(BASE).free<MIN_FREE_BYTES or disk_percent(BASE)>=PRESSURE_PERCENT: break
                data,digest=retrieve(session,url)
                relative=Path("fanart_candidates")/item["group"]/(digest+".jpg")
                if str(relative) in retired_paths: continue
                destination=BASE/relative
                destination.parent.mkdir(parents=True,exist_ok=True)
                if not destination.is_file():
                    temp=destination.with_suffix(".tmp")
                    temp.write_bytes(data)
                    temp.replace(destination)
                if str(relative) not in files: files.append(str(relative))
                stored+=1
            except (ValueError,OSError,requests.RequestException) as exc:
                failed+=1
                logging.warning("Fanart image download failed for %s: %s",key,type(exc).__name__)
        if files:
            item["cached_files"]=files
            changed=True
    if changed:write(QUEUE,queue)
    result={"cached":stored,"failed":failed,"publicly_approved":0}
    print(json.dumps(result,ensure_ascii=False))
    return result

if __name__=="__main__":
    logging.basicConfig(level=logging.INFO)
    run()
