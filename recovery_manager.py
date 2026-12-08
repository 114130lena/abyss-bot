"""Bounded, local recovery telemetry and consistent private SQLite backups."""
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from contextlib import closing

ROOT=Path(os.getenv("BOT_DATA_DIR","/home/ubuntu/chzzk-bot"))
LOCK=threading.Lock()
SERVICES=("cafe","x_hanayo","x_huya","archive","hub","backup")
STALE_SECONDS={"cafe":1800,"x_hanayo":1800,"x_huya":1800,"archive":2700,"hub":7200,"backup":43200}
def _read(root):
    path=root/"recovery_state.json"
    if not path.exists(): return {}
    value=json.loads(path.read_text())
    if not isinstance(value,dict): raise ValueError("invalid recovery state")
    return value

def observe(name,ok,root=ROOT,now=None):
    if name not in SERVICES: raise ValueError("unknown service")
    root=Path(root); now=int(time.time() if now is None else now)
    with LOCK:
        try:
            state=_read(root)
            old=state.get(name,{})
            row={"status":"normal" if ok else "retrying","failures":0 if ok else min(100000,int(old.get("failures",0))+1),"checked_at":now,"last_success":now if ok else old.get("last_success"),"recovered":int(old.get("recovered",0))+int(ok and old.get("status")=="retrying")}
            if ok and old.get("status")=="retrying": row["last_recovered"]=now
            elif old.get("last_recovered"): row["last_recovered"]=old["last_recovered"]
            state[name]=row
            root.mkdir(parents=True,exist_ok=True)
            fd,tmp=tempfile.mkstemp(dir=root,prefix=".recovery-")
            try:
                with os.fdopen(fd,"w") as out: json.dump(state,out)
                os.replace(tmp,root/"recovery_state.json")
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
        except (OSError,ValueError,TypeError):
            logging.warning("RECOVERY_TELEMETRY_UNAVAILABLE")
def public_status(root=ROOT):
    root=Path(root)
    try: data=_read(root)
    except (OSError,ValueError,TypeError): data={}
    now=int(time.time())
    rows={}
    for name in SERVICES:
        raw=data.get(name,{})
        if not isinstance(raw,dict): raw={}
        rows[name]={k:raw.get(k) if type(raw.get(k)) is int else None for k in ("failures","checked_at","last_success","recovered","last_recovered")}
        rows[name]["status"]=raw.get("status") if raw.get("status") in ("normal","retrying") else "unverified"
        checked=rows[name]["checked_at"]
        if checked is None or not 0<=now-checked<=STALE_SECONDS[name]: rows[name]["status"]="unverified"
    disk=shutil.disk_usage(root)
    from resource_guard import memory_pressure
    mem=memory_pressure()
    return {"checked_at":now,"services":rows,"memory_percent":round(mem,1) if mem is not None else None,"disk_used_percent":round(100*disk.used/disk.total,1),"disk_free_bytes":disk.free}
def backup_databases(root=ROOT):
    """Keep two verified generations; never delete source DBs or artwork."""
    root=Path(root)
    sources=[root/"archive_auth.sqlite3",root/"abyss_archive.sqlite3"]
    existing=[p for p in sources if p.is_file() and not p.is_symlink()]
    if len(existing)!=len(sources): return False
    if shutil.disk_usage(root).free < 1024**3+sum(p.stat().st_size for p in existing)*3: return False
    dest=root/"private_backups"
    dest.mkdir(mode=0o700,exist_ok=True)
    if dest.is_symlink(): raise ValueError("backup symlink")
    os.chmod(dest,0o700)
    for source in existing:
        fd,tmp=tempfile.mkstemp(dir=dest,prefix=".sqlite-")
        os.close(fd)
        try:
            with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as src, closing(sqlite3.connect(tmp)) as dst:
                src.backup(dst,pages=64,sleep=.05)
                if dst.execute("PRAGMA quick_check").fetchone()!=("ok",): raise ValueError("backup integrity")
            current=dest/(source.name+".latest")
            previous=dest/(source.name+".previous")
            if current.is_file(): os.replace(current,previous)
            os.replace(tmp,current)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    return True
def run_backup_loop():
    while True:
        try: observe("backup",backup_databases())
        except Exception:
            logging.exception("RECOVERY_BACKUP_FAILED")
            observe("backup",False)
        time.sleep(21600)
