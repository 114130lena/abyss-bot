"""Non-destructive SQLite archive index. Existing state remains authoritative."""
import hashlib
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
    with connect(root) as db:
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
        for filename in ("discord_delivery_latency.json","discord_source_delivery_latency.json","source_health_state.json"):
            data=read(root/filename)
            if isinstance(data,dict): add("quality_snapshot",filename,data)
        media=root/"creator_media"
        if media.is_dir() and not media.is_symlink():
            db.execute("UPDATE images SET available=0")
            for path in media.rglob("*"):
                try:
                    if path.is_symlink() or not path.is_file() or path.suffix.lower() not in (".jpg",".jpeg",".png",".webp",".gif",".avif"): continue
                    if not path.resolve().is_relative_to(media.resolve()): continue
                    stat=path.stat()
                    db.execute("INSERT INTO images VALUES(?,?,?,1) ON CONFLICT(relative_path) DO UPDATE SET bytes=excluded.bytes,mtime_ns=excluded.mtime_ns,available=1",(str(path.relative_to(media)),stat.st_size,stat.st_mtime_ns))
                    counts["images"]=counts.get("images",0)+1
                except OSError:
                    continue
    return counts

def quality(platform,metric,value,root=ROOT,now=None):
    if metric not in ("source_lag","transport") or not 0<=float(value)<=604800:
        return
    stamp=(now or datetime.now(timezone.utc)).isoformat()
    with connect(root) as db:
        db.execute("INSERT INTO quality_samples(platform,metric,value,observed_at) VALUES(?,?,?,?)",(platform,metric,float(value),stamp))

if __name__=="__main__":
    print(json.dumps(import_state(),ensure_ascii=False))
