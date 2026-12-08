"""Audit candidate files; reclaim only verified non-favorites under disk pressure.

Active artwork, source URLs, post metadata, delivery/rotation histories and
server banner candidates are never removed merely because they are seven days
old. Old backup scripts retired entire posts; this one does not.
"""
import argparse
import hashlib
import shutil
import sqlite3
import logging
from contextlib import closing
import fcntl
import json
import os
import time
from pathlib import Path
from fanart_discovery import BASE, QUEUE, read

CACHE = (BASE / "fanart_candidates").resolve()
WEEK = 7 * 86400
MAX_FILES = 200
MAX_BYTES = 512 * 1024 * 1024


def referenced_files():
    refs = set()
    for item in read(QUEUE).values():
        if not isinstance(item, dict):
            continue
        if item.get("review_status") == "blocked" or item.get("decision") == "blocked":
            continue
        for value in item.get("cached_files", []):
            if not isinstance(value, str):
                continue
            path = (BASE / value).resolve()
            if CACHE in path.parents:
                refs.add(path)
    return refs


def audit(now=None, dry_run=False):
    now = time.time() if now is None else now
    refs = referenced_files()
    removed = 0
    freed = 0
    examined = 0
    if CACHE.is_dir():
        for path in CACHE.rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            if path.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
                continue
            actual = path.resolve()
            if CACHE not in actual.parents:
                continue
            examined += 1
            if actual in refs or now - path.stat().st_mtime < WEEK:
                continue
            size = path.stat().st_size
            if removed >= MAX_FILES or freed + size > MAX_BYTES:
                break
            # Candidates can be archived even if discovery metadata is missing.
            # Never unlink them, including during concurrent favorite changes.
            removed += 1
            freed += size
    result = {"dry_run": dry_run, "examined": examined,
              "protected_references": len(refs),
              "deleted_or_would_delete": 0, "bytes": 0,
              "retained_unreferenced_files": removed, "retained_bytes": freed,
              "policy": "preserve_all_artwork",
              "metadata_preserved": len(read(QUEUE))}
    print("FANART_WEEKLY_CLEANUP " + json.dumps(result, ensure_ascii=False))
    return result


PRESSURE_PERCENT = 95
TARGET_PERCENT = 94
EXTS = (".jpg", ".jpeg", ".png", ".webp")

def disk_percent(path):
    usage = shutil.disk_usage(path)
    return 100 * usage.used / usage.total

def _read_strict(path, required=False):
    if not path.exists() and not required:
        return {}
    if path.is_symlink():
        raise ValueError("metadata symlink")
    data = json.loads(path.read_text("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid metadata")
    return data

def _ro(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError("missing or unsafe database")
    return sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=5)

def retired_candidates(root):
    """Read retirement markers, without creating or replacing the auth database."""
    root = Path(root)
    path = root / "archive_auth.sqlite3"
    if not path.exists():
        return set(), set()
    with closing(_ro(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='retired_candidate_files'").fetchone():
            return set(), set()
        rows = db.execute("SELECT relative_path,post_key FROM retired_candidate_files")
        paths, posts = set(), set()
        for relative, key in rows:
            paths.add(relative)
            posts.add(key)
        return paths, posts

def _mappings(base, archive):
    """Use both current metadata and historical archive records; never guess IDs."""
    from archive_gallery import post_key
    by_key, by_path = {}, {}
    def walk(value):
        if isinstance(value, list):
            for item in value: walk(item)
        elif isinstance(value, dict):
            source = value.get("post_url")
            key = post_key(source) if isinstance(source, str) else ""
            cached = value.get("cached_files")
            paths = [value.get(k) for k in ("original_path","banner_path","profile_path","path")]
            paths += cached if isinstance(cached,list) else []
            if key:
                for p in paths:
                    if isinstance(p,str):
                        by_key.setdefault(key,set()).add(p)
                        by_path.setdefault(p,set()).add(key)
            for child in value.values():
                if isinstance(child,(dict,list)): walk(child)
    queue = _read_strict(base/"fanart_discovery.json", required=True)
    walk(queue)
    walk(_read_strict(base/"fanart_index.json"))
    for payload, in archive.execute("SELECT payload FROM records WHERE kind LIKE 'media:%'"):
        walk(json.loads(payload))
    indexed = set()
    for relative, in archive.execute("SELECT relative_path FROM images WHERE available=1"):
        indexed.add(relative)
        key="file:"+hashlib.sha256(relative.encode()).hexdigest()
        by_key.setdefault(key,set()).add(relative)
    return by_key,by_path,indexed

def reclaim_under_pressure(root, dry_run=False, now=None):
    """The only destructive path: indexed downloaded copies, never curated originals."""
    root=Path(root); base=root/"creator_media"; cache=base/"fanart_candidates"
    result={"policy":"disk_pressure","deleted_or_would_delete":0,"bytes":0,"dry_run":dry_run}
    if not cache.is_dir() or cache.is_symlink() or base.is_symlink():
        return dict(result,status="no_cache")
    if disk_percent(cache)<PRESSURE_PERCENT:
        return dict(result,status="below_threshold")
    now=time.time() if now is None else now
    # Cross-process coordination with candidate downloads, not public reads.
    lockpath=base/".candidate_storage.lock"
    try:
        fd=os.open(lockpath,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"a") as lock:
            try: fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError: return dict(result,status="download_busy")
            from banner_bookmarks import LOCK as bookmark_lock
            with bookmark_lock:
                return _reclaim_locked(root,base,cache,result,now)
    except (OSError,ValueError,TypeError,sqlite3.Error,ImportError) as exc:
        logging.warning("FANART_PRESSURE_PROTECTION_UNVERIFIED type=%s",type(exc).__name__)
        return dict(result,status="protection_unverified")

def _reclaim_locked(root,base,cache,result,now):
    from archive_gallery import post_key
    auth=root/"archive_auth.sqlite3"
    if not auth.is_file() or auth.is_symlink():
        return dict(result,status="protection_unverified")
    with closing(sqlite3.connect(auth,timeout=5)) as db, db, closing(_ro(root/"abyss_archive.sqlite3")) as archive:
        # Same write lock used by gallery set_favorite. A concurrent favorite
        # either commits before this scan or sees that the file no longer exists.
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA quick_check").fetchone()!=("ok",):
            raise ValueError("favorite integrity")
        favorites={k for k, in db.execute("SELECT post_key FROM favorites UNION SELECT post_key FROM personal_favorites")}
        by_key,by_path,indexed=_mappings(base,archive)
        if any(not isinstance(k,str) or k not in by_key for k in favorites):
            return dict(result,status="unresolved_favorite")
        protected=set()
        for key in favorites:
            protected.update(by_key[key])
            for relative in by_key[key]:
                for linked in by_path.get(relative,()): protected.update(by_key[linked])
        if any(not any((base/p).is_file() for p in by_key[key]) for key in favorites):
            return dict(result,status="unresolved_favorite")
        # Also protect current guild artwork and explicit banner bookmarks.
        state=_read_strict(base/"guild_banner_rotation_state.json")
        bookmarks=_read_strict(base/"banner_bookmarks.json")
        pending=_read_strict(base/"guild_banner_pending_slot.json")
        if pending: return dict(result,status="banner_pending")
        entries=bookmarks.get("items",[])
        if not isinstance(entries,list) or any(not isinstance(x,dict) for x in entries):
            raise ValueError("invalid bookmarks")
        hashes={Path(p).stem.lower() for p in protected if len(Path(p).stem)==64}
        if os.getenv("SERVER_BANNER_ENABLED","0")=="1" and not state:
            return dict(result,status="banner_unverified")
        for item in [state,*entries]:
            source=item.get("post_url")
            key=post_key(source) if isinstance(source,str) else ""
            if key: protected.update(by_key.get(key,set()))
            for field in ("sha256","last_sha256"):
                if isinstance(item.get(field),str) and item[field]: hashes.add(item[field].lower())
        # Only delete known, indexed downloaded photos; unknown or manual files
        # cannot be proven safe. Shared files are protected by any favorite key.
        candidates=[]
        for relative in indexed:
            p=Path(relative)
            if p.is_absolute() or ".." in p.parts or len(p.parts)!=3 or p.parts[0]!="fanart_candidates" or p.parts[1] not in ("hanayo","sakihane") or p.suffix.lower() not in EXTS:
                continue
            if relative in protected or not by_path.get(relative) or p.stem.lower() in hashes:
                continue
            path=base/p
            try:
                if path.is_symlink() or path.resolve()!=path.absolute() or not path.is_file(): continue
                st=path.stat()
                if st.st_nlink!=1 or now-st.st_mtime<WEEK: continue
                candidates.append((st.st_mtime_ns,relative,st.st_size,st.st_ino,st.st_dev))
            except OSError: continue
        candidates.sort()
        result["protected_references"]=len(protected)
        result["eligible"]=len(candidates)
        if not result["dry_run"]:
            db.execute("CREATE TABLE IF NOT EXISTS retired_candidate_files(relative_path TEXT NOT NULL,post_key TEXT NOT NULL,retired_at INTEGER NOT NULL,PRIMARY KEY(relative_path,post_key))")
        for stamp,relative,size,ino,dev in candidates:
            if result["deleted_or_would_delete"]>=MAX_FILES or result["bytes"]+size>MAX_BYTES:
                break
            if not result["dry_run"] and disk_percent(cache)<TARGET_PERCENT:
                break
            path=base/relative
            try:
                st=path.stat()
                if path.is_symlink() or path.resolve()!=path.absolute() or (st.st_mtime_ns,st.st_size,st.st_ino,st.st_dev)!=(stamp,size,ino,dev):
                    continue
                if not result["dry_run"]:
                    # Persist retirement and remove only this image, not metadata.
                    db.executemany("INSERT OR IGNORE INTO retired_candidate_files VALUES(?,?,?)",[(relative,k,int(now)) for k in by_path[relative]])
                    path.unlink()
                result["deleted_or_would_delete"]+=1
                result["bytes"]+=size
            except OSError:
                logging.warning("FANART_PRESSURE_FILE_SKIPPED")
        return dict(result,status="completed")

def check_storage():
    """Cheap hourly guard; full audit is manual unless pressure is high."""
    if not CACHE.is_dir() or disk_percent(CACHE)<PRESSURE_PERCENT:
        return {"status":"below_threshold","deleted_or_would_delete":0,"bytes":0}
    return cleanup()

def cleanup(now=None, dry_run=False):
    if CACHE.is_dir() and disk_percent(CACHE)>=PRESSURE_PERCENT:
        result=reclaim_under_pressure(BASE.parent,dry_run=dry_run,now=now)
        print("FANART_PRESSURE_CLEANUP "+json.dumps(result,ensure_ascii=False))
        return result
    return audit(now,dry_run)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    cleanup(dry_run=args.dry_run)
