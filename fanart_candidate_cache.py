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
            with ImageOps.exif_transpose(image) as oriented:
                alpha = "A" in oriented.getbands() or "transparency" in oriented.info
                with oriented.convert("RGBA" if alpha else "RGB") as pixels:
                    with io.BytesIO() as dest:
                        pixels.save(dest,format="PNG" if alpha else "JPEG",**({} if alpha else {"quality":93}))
                        data=dest.getvalue()
                    try:
                        with io.BytesIO() as dest:
                            pixels.save(dest,format="WEBP",quality=90,method=3)
                            webp=dest.getvalue()
                        if len(webp)<len(data):
                            with Image.open(io.BytesIO(webp)) as check:
                                check.load()
                                if check.size==pixels.size and (not alpha or "A" in check.getbands() or pixels.getextrema()[-1]==(255,255)):
                                    data=webp
                    except (OSError,ValueError,KeyError):
                        logging.warning("FANART_WEBP_FALLBACK")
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

def _verified_cache_path(relative, group):
    if not isinstance(relative,str):
        return False
    try:
        rel=Path(relative)
        if len(rel.parts)!=3 or rel.parts[:2]!=("fanart_candidates",group):
            return False
        path=BASE/rel
        root=(BASE/"fanart_candidates"/group).resolve()
        if BASE.resolve() not in root.parents or path.is_symlink() or path.resolve().parent!=root or not 0<path.stat().st_size<=MAX_BYTES:
            return False
        return path.is_file()
    except (OSError,ValueError,TypeError):
        return False


def _cache_evidence(item, mapping):
    """Check each source-image identity, not just whether one cached file exists."""
    urls=list(dict.fromkeys(u for u in item.get("image_urls",[])[:4] if isinstance(u,str)))
    confirmed=sum(_verified_cache_path(mapping.get(url),item["group"]) for url in urls)
    return {"expected":len(urls),"verified":confirmed}


def _new_artist_evidence(item,mapping):
    evidence=_cache_evidence(item,mapping)
    prior=item.get("cache_evidence") or {}
    if evidence["expected"] and evidence["verified"]==evidence["expected"]:
        if prior.get("content_verified") is True and all(prior.get(k)==v for k,v in evidence.items()):
            evidence["content_verified"]=True
            return evidence
        try:
            for url in dict.fromkeys(item.get("image_urls",[])[:4]):
                path=BASE/mapping[url]
                with path.open("rb") as stream:
                    hash_value=hashlib.sha256()
                    for chunk in iter(lambda:stream.read(65536),b""):
                        hash_value.update(chunk)
                    digest=hash_value.hexdigest()
                if digest!=path.stem:
                    raise ValueError("cache digest mismatch")
            evidence["content_verified"]=True
        except (OSError,ValueError,KeyError,TypeError):
            evidence["content_verified"]=False
    else:
        evidence["content_verified"]=False
    return evidence


def _run_locked(session,retired_paths,retired_posts):
    from fanart_weekly_cleanup import disk_percent, PRESSURE_PERCENT
    from archive_gallery import post_key
    from fanart_usage import KNOWN_CHARACTER_MISMATCH_POST_IDS
    excluded_posts=set(retired_posts) | {"x:"+pid for pid in KNOWN_CHARACTER_MISMATCH_POST_IDS}
    queue=read(QUEUE)
    stored=0;failed=0;changed=False
    for key,item in queue.items():
        if stored>=MAX_PER_RUN:break
        if not isinstance(item,dict) or item.get("review_status")=="blocked" or item.get("cache_retired"):continue
        if item.get("group") not in ("hanayo","sakihane"):continue
        if post_key(str(item.get("post_url") or "")) in excluded_posts: continue
        trace_artist = item.get("new_artist_at_import") or item.get("source")=="bluebird_hashtag_search"
        existing=item.get("cached_files",[])
        files=[p for p in existing if _verified_cache_path(p,item["group"])]
        old_mapping=item.get("cached_media")
        mapping={u:p for u,p in old_mapping.items() if p in files} if isinstance(old_mapping,dict) else {}
        evidence=_cache_evidence(item,mapping)
        # Old caches without per-URL mapping are retained; don't redownload the
        # entire historical archive just to manufacture evidence.
        if files and not old_mapping and not trace_artist and len(files)==len(existing):
            continue
        if evidence["expected"] and evidence["verified"]==evidence["expected"]:
            if trace_artist:
                evidence=_new_artist_evidence(item,mapping)
                if item.get("cache_evidence")!=evidence:
                    item["cache_evidence"]=evidence
                    changed=True
            continue
        for url in item.get("image_urls",[])[:4]:
            if url in mapping:
                continue
            try:
                if stored>=MAX_PER_RUN or shutil.disk_usage(BASE).free<MIN_FREE_BYTES or disk_percent(BASE)>=PRESSURE_PERCENT: break
                data,digest=retrieve(session,url)
                extension=".webp" if data[:4]==b"RIFF" and data[8:12]==b"WEBP" else ".png" if data.startswith(b"\x89PNG") else ".jpg"
                relative=Path("fanart_candidates")/item["group"]/(digest+extension)
                if str(relative) in retired_paths: continue
                destination=BASE/relative
                destination.parent.mkdir(parents=True,exist_ok=True)
                if not destination.is_file():
                    temp=destination.with_suffix(".tmp")
                    temp.write_bytes(data)
                    temp.replace(destination)
                if str(relative) not in files: files.append(str(relative))
                mapping[url]=str(relative)
                stored+=1
            except (ValueError,OSError,requests.RequestException) as exc:
                failed+=1
                logging.warning("Fanart image download failed for %s: %s",key,type(exc).__name__)
        if trace_artist:
            evidence=_new_artist_evidence(item,mapping)
            if item.get("cache_evidence")!=evidence:
                item["cache_evidence"]=evidence
                changed=True
        if files:
            item["cached_files"]=files
            if mapping: item["cached_media"]=mapping
            changed=True
    if changed:write(QUEUE,queue)
    result={"cached":stored,"failed":failed,"publicly_approved":0}
    print(json.dumps(result,ensure_ascii=False))
    return result

if __name__=="__main__":
    logging.basicConfig(level=logging.INFO)
    run()

