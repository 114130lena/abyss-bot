"""Non-destructive SQLite archive index. Existing state remains authoritative."""
import hashlib
from contextlib import closing
import math
import logging
import queue
import threading
from datetime import timedelta
import json
import os
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

ROOT=Path(os.getenv("BOT_DATA_DIR","/home/ubuntu/chzzk-bot"))
def connect(root):
    root=Path(root)
    root.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(root/"abyss_archive.sqlite3",timeout=10)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=10000")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS records(
      kind TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL,
      updated_at TEXT NOT NULL, PRIMARY KEY(kind,id));
    CREATE TABLE IF NOT EXISTS quality_samples(
      id INTEGER PRIMARY KEY, platform TEXT NOT NULL,
      metric TEXT NOT NULL, value REAL NOT NULL, observed_at TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS quality_time ON quality_samples(platform,metric,observed_at);
    CREATE TABLE IF NOT EXISTS images(
      relative_path TEXT PRIMARY KEY, bytes INTEGER NOT NULL,
      mtime_ns INTEGER NOT NULL, available INTEGER NOT NULL DEFAULT 1);
    """)
    return db

def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError,ValueError):
        return None

def import_state(root=ROOT):
    """Idempotent, bounded metadata import; no image decoding or source deletion."""
    root=Path(root)
    stamp=datetime.now(timezone.utc).isoformat()
    counts={}
    with closing(connect(root)) as db, db:
        def add(kind,key,value):
            db.execute("""INSERT INTO records VALUES(?,?,?,?)
            ON CONFLICT(kind,id) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at
            WHERE records.payload<>excluded.payload""",(kind,str(key),json.dumps(value,ensure_ascii=False,sort_keys=True),stamp))
            counts[kind]=counts.get(kind,0)+1
        schedules=read(root/"notice_schedule_state.json")
        if isinstance(schedules,dict):
            for key,item in schedules.items():
                if isinstance(item,dict): add("schedule",key,item)
        sessions=read(root/"community_live_sessions.json")
        if isinstance(sessions,dict):
            for item in sessions.get("sessions",[]):
                if isinstance(item,dict) and item.get("channel") and item.get("id"):
                    add("broadcast",str(item["channel"])+":"+str(item["id"]),item)
        for filename in ("fanart_index.json","fanart_discovery.json","banner_bookmarks.json","guild_banner_rotation_state.json"):
            data=read(root/"creator_media"/filename)
            if isinstance(data,dict):
                for key,value in data.items():
                    add("media:"+filename,key,value)
        ledger=read(root/"discord_event_delivery_ledger.json")
        if isinstance(ledger,dict):
            for key,item in ledger.items():
                if isinstance(item,dict): add("delivery",key,item)
        for filename in ("discord_delivery_latency.json","discord_source_delivery_latency.json","source_health_state.json"):
            data=read(root/filename)
            if isinstance(data,dict): add("quality_snapshot",filename,data)
        media=root/"creator_media"
        if media.is_dir() and not media.is_symlink():
            db.execute("CREATE TEMP TABLE seen_images (relative_path TEXT PRIMARY KEY) WITHOUT ROWID")
            media_root=media.resolve()
            for path in media.rglob("*"):
                try:
                    if path.is_symlink() or not path.is_file() or path.suffix.lower() not in (".jpg",".jpeg",".png",".webp",".gif",".avif"): continue
                    if not path.resolve().is_relative_to(media_root): continue
                    stat=path.stat()
                    relative=str(path.relative_to(media))
                    db.execute("INSERT INTO seen_images VALUES(?)",(relative,))
                    db.execute("INSERT INTO images VALUES(?,?,?,1) ON CONFLICT(relative_path) DO UPDATE SET bytes=excluded.bytes,mtime_ns=excluded.mtime_ns,available=1 WHERE images.bytes<>excluded.bytes OR images.mtime_ns<>excluded.mtime_ns OR images.available<>1",(relative,stat.st_size,stat.st_mtime_ns))
                    counts["images"]=counts.get("images",0)+1
                except OSError:
                    continue
            db.execute("UPDATE images SET available=0 WHERE available=1 AND NOT EXISTS (SELECT 1 FROM seen_images WHERE seen_images.relative_path=images.relative_path)")
    return counts

def quality(platform,metric,value,root=ROOT,now=None):
    if metric not in ("source_lag","transport") or not 0<=float(value)<=604800:
        return
    stamp=(now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    with closing(connect(root)) as db, db:
        db.execute("INSERT INTO quality_samples(platform,metric,value,observed_at) VALUES(?,?,?,?)",(platform,metric,float(value),stamp))



def put_record(kind,key,payload,root=ROOT):
    stamp=datetime.now(timezone.utc).isoformat()
    with closing(connect(root)) as db, db:
        db.execute("INSERT INTO records VALUES(?,?,?,?) ON CONFLICT(kind,id) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at WHERE records.payload<>excluded.payload",(kind,str(key),json.dumps(payload,ensure_ascii=False,sort_keys=True),stamp))

def quality_summary(root=ROOT, days=30):
    cutoff=(datetime.now(timezone.utc)-timedelta(days=days)).isoformat()
    with closing(connect(root)) as db:
        groups=db.execute("SELECT platform,metric,count(*),avg(value),max(value) FROM quality_samples WHERE observed_at>=? GROUP BY platform,metric",(cutoff,)).fetchall()
        result=[]
        for p,m,n,mean,maximum in groups:
            targets={math.ceil(n*f)-1 for f in (.5,.95,.99)}
            values={}
            for i,(value,) in enumerate(db.execute("SELECT value FROM quality_samples WHERE platform=? AND metric=? AND observed_at>=? ORDER BY value",(p,m,cutoff))):
                if i in targets: values[i]=value
                if len(values)==len(targets): break
            result.append({"platform":p,"metric":m,"samples":n,"mean":round(mean,2),"p50":values[math.ceil(n*.5)-1],"p95":values[math.ceil(n*.95)-1],"p99":values[math.ceil(n*.99)-1],"max":maximum})
        return result

_quality_queue=queue.Queue(maxsize=2048)
_quality_thread=None
_quality_lock=threading.Lock()

def _quality_worker():
    while True:
        item=_quality_queue.get()
        try: quality(*item)
        except (OSError,sqlite3.Error,ValueError): logging.warning("ARCHIVE_QUALITY_WRITE_FAILED")
        finally: _quality_queue.task_done()

def safe_quality(platform,metric,value,root=ROOT,now=None):
    global _quality_thread
    with _quality_lock:
        if _quality_thread is None or not _quality_thread.is_alive():
            _quality_thread=threading.Thread(target=_quality_worker,daemon=True,name="archive-quality")
            _quality_thread.start()
    try: _quality_queue.put_nowait((platform,metric,value,root,now or datetime.now(timezone.utc)))
    except queue.Full: logging.warning("ARCHIVE_QUALITY_QUEUE_FULL")

def public_summary(root=ROOT):
    with closing(connect(root)) as db:
        counts=dict(db.execute("SELECT kind,count(*) FROM records GROUP BY kind"))
        images=db.execute("SELECT count(*) FROM images WHERE available=1").fetchone()[0]
        videos=[]
        for payload, in db.execute("SELECT payload FROM records WHERE kind='replay' ORDER BY updated_at DESC"):
            row=json.loads(payload)
            videos.append({k:row.get(k,"") for k in ("group","id","title","category","thumbnail","url","date","broadcast_date")})
    return {"checked_at":int(datetime.now(timezone.utc).timestamp()),"counts":{k:counts.get(k,0) for k in ("schedule","broadcast","replay","delivery")},"images":images,"quality":quality_summary(root),"replays":videos}

def refresh_replays(root=ROOT):
    """Read both public CHZZK channels, no Discord notifications."""
    from creator_groups import CHZZK_GROUPS
    from chzzk_replay_notifier import fetch_replays
    successful = True
    for channel,group in CHZZK_GROUPS.items():
        try:
            for video in fetch_replays(channel):
                put_record("replay",video["id"],dict(video,group=group),root)
        except Exception:
            successful = False
            logging.warning("ARCHIVE_REPLAY_REFRESH_FAILED group=%s",group)
    return successful

if __name__=="__main__":
    from resource_guard import guarded_optional
    result=guarded_optional(import_state)
    if result is not None:
        print(json.dumps(result,ensure_ascii=False))
    else:
        print("ARCHIVE_DEFERRED_RESOURCE_PRESSURE_OR_BUSY")
