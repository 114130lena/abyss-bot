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
SERVICES=("cafe","x_hanayo","x_huya","archive","hub","backup","chzzk","youtube","bluebird")
STALE_SECONDS={"cafe":1800,"x_hanayo":1800,"x_huya":1800,"archive":2700,"hub":7200,"backup":43200,"chzzk":600,"youtube":3600,"bluebird":3600}
def _read(root):
    path=root/"recovery_state.json"
    if not path.exists(): return {}
    value=json.loads(path.read_text())
    if not isinstance(value,dict): raise ValueError("invalid recovery state")
    return value

def observe(name,ok,root=ROOT,now=None,reason=None):
    if name not in SERVICES: raise ValueError("unknown service")
    root=Path(root); now=int(time.time() if now is None else now)
    with LOCK:
        try:
            state=_read(root)
            old=state.get(name,{})
            row={"status":"normal" if ok else "retrying","failures":0 if ok else min(100000,int(old.get("failures",0))+1),"checked_at":now,"last_success":now if ok else old.get("last_success"),"recovered":int(old.get("recovered",0))+int(ok and old.get("status")=="retrying")}
            if ok and old.get("status")=="retrying": row["last_recovered"]=now
            elif old.get("last_recovered"): row["last_recovered"]=old["last_recovered"]
            if reason in ("authentication","permission","rate_limit","upstream","network","unknown"): row["reason"]=reason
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
        rows[name]["reason"]=raw.get("reason") if raw.get("reason") in ("authentication","permission","rate_limit","upstream","network","unknown") else None
        checked=rows[name]["checked_at"]
        if checked is None or not 0<=now-checked<=STALE_SECONDS[name]: rows[name]["status"]="unverified"
    disk=shutil.disk_usage(root)
    from resource_guard import memory_pressure
    mem=memory_pressure()
    try:
        worker_report=json.loads((root/"worker-health.json").read_text())
        if not isinstance(worker_report,dict) or not isinstance(worker_report.get("workers"),dict) or not 0<=now-int(worker_report["checked_at"])<=3600: worker_report={}
    except (OSError,ValueError,KeyError,TypeError): worker_report={}
    workers={name:{"status":row.get("status"),"age_seconds":row.get("age_seconds")} for name,row in worker_report.get("workers",{}).items() if name in WATCHED and isinstance(row,dict) and row.get("status") in ("responsive","stalled") and type(row.get("age_seconds")) is int}
    return {"workers":workers,"workers_checked_at":worker_report.get("checked_at"),"checked_at":now,"services":rows,"memory_percent":round(mem,1) if mem is not None else None,"disk_used_percent":round(100*disk.used/disk.total,1),"disk_free_bytes":disk.free}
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

# In-process liveness: a completed callback is NOT proof of source success.
# Keep this separate from the actual source results published above.
_worker_lock=threading.Lock()
_workers={}
WATCHED={"네이버 카페","X RSS","후야 X RSS","유튜브","치지직 다시보기","치지직","X 스페이스"}
STALL_SECONDS=900
def worker_event(name,phase,now=None):
    now=time.monotonic() if now is None else now
    with _worker_lock:
        row=_workers.setdefault(name,{})
        row[phase]=now

def worker_health(now=None):
    now=time.monotonic() if now is None else now
    with _worker_lock:
        return {name:{"status":("stalled" if row.get("start",0)>row.get("finish",-1) and now-row["start"]>STALL_SECONDS else "responsive"),
                      "age_seconds":int(max(0,now-max(row.values())))}
                for name,row in _workers.items()}

def classify_failure(exc):
    code=getattr(getattr(exc,"response",None),"status_code",None)
    if code==401: return "authentication"
    if code==403: return "permission"
    if code==429: return "rate_limit"
    if code is not None and code>=500: return "upstream"
    import requests
    if isinstance(exc,(TimeoutError,ConnectionError,requests.Timeout,requests.ConnectionError)): return "network"
    return "unknown"

def verify_backup_generations(root=ROOT):
    """Read-only validation. Never overwrite a live database."""
    root=Path(root)
    result={}
    for name in ("archive_auth.sqlite3","abyss_archive.sqlite3"):
        result[name]=False
        for generation in ("latest","previous"):
            path=root/"private_backups"/(name+"."+generation)
            if not path.is_file() or path.is_symlink(): continue
            try:
                with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
                    if db.execute("PRAGMA quick_check").fetchone()==("ok",):
                        result[name]=True
                        break
            except (OSError,sqlite3.Error): continue
    return result

def publish_worker_health(root=ROOT):
    root=Path(root)
    data={"checked_at":int(time.time()),"workers":worker_health()}
    fd,tmp=tempfile.mkstemp(dir=root,prefix=".worker-health-")
    try:
        with os.fdopen(fd,"w") as out: json.dump(data,out)
        os.replace(tmp,root/"worker-health.json")
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def watchdog_restart_needed(report,previous):
    """Two consecutive observations of the same critical stalled worker.
    Optional long-running media jobs must never restart the whole bot."""
    stalled={name for name,row in report.items() if name in WATCHED and row.get("status")=="stalled"}
    return bool(stalled & set(previous)),stalled

def guard_restart(root=ROOT,now=None):
    """Durable restart budget: three per 30 minutes, independent of PID."""
    root=Path(root); now=int(time.time() if now is None else now)
    path=root/"watchdog-restarts.json"
    try:
        history=json.loads(path.read_text()) if path.exists() else []
        if not isinstance(history,list) or any(type(x) is not int or x>now for x in history): return False
        history=[x for x in history if now-x<1800]
        if len(history)>=3 or (history and now-history[-1]<300): return False
        fd,tmp=tempfile.mkstemp(dir=root,prefix=".watchdog-")
        try:
            with os.fdopen(fd,"w") as f:
                json.dump(history+[now],f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp,path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        return True
    except (OSError,ValueError,TypeError):
        return False

def stage_verified_restore(name,root=ROOT):
    """Prepare a private recovery copy, never replace the current live DB.
    A stale backup can lose recent favorites; promotion requires offline review."""
    if name not in ("archive_auth.sqlite3","abyss_archive.sqlite3"): raise ValueError("unknown database")
    root=Path(root)
    directory=root/"private_backups"
    if not directory.is_dir() or directory.is_symlink(): return False
    target=directory/(name+".restore-ready")
    for suffix in ("latest","previous"):
        source=directory/(name+"."+suffix)
        if not source.is_file() or source.is_symlink(): continue
        if shutil.disk_usage(root).free<1024**3+source.stat().st_size: return False
        fd,tmp=tempfile.mkstemp(dir=directory,prefix=".restore-")
        os.close(fd)
        try:
            with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as src, closing(sqlite3.connect(tmp)) as dst:
                if src.execute("PRAGMA quick_check").fetchone()!=("ok",): continue
                src.backup(dst,pages=64,sleep=.05)
                if dst.execute("PRAGMA quick_check").fetchone()!=("ok",): continue
            os.replace(tmp,target)
            return True
        except (OSError,sqlite3.Error): continue
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    return False
