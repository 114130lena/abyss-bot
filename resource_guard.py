"""Lightweight Linux resource guard for optional work only."""
import time
import json
import logging
import os
import shutil
import tempfile
import fcntl
from contextlib import contextmanager
from pathlib import Path

ROOT=Path(os.getenv("BOT_DATA_DIR","/home/ubuntu/chzzk-bot"))
GIB=1024**3
HISTORY_LIMIT=2016
SERVICE_CGROUPS={"bot":"chzzk-bot.service","gallery":"abyss-private-gallery.service","log_power":"abyss-log-power.service","docker":"docker.service","caddy":"caddy.service","nginx":"nginx.service"}


def service_usage(base=Path('/sys/fs/cgroup'), previous=None, now=None):
    """Read fixed cgroup v2 counters; never expose process names, IDs or commands."""
    now=time.monotonic() if now is None else now
    previous=previous or {}
    counters={}
    rows={}
    parent=Path(base)/'system.slice'
    groups={key:[parent/name] for key,name in SERVICE_CGROUPS.items()}
    groups['containers']=list(parent.glob('docker-*.scope'))+list((Path(base)/'docker').glob('*'))
    for key,paths in groups.items():
        used=memory=0
        found=False
        for path in paths:
            try:
                cpu=int(dict(line.split() for line in (path/'cpu.stat').read_text().splitlines())['usage_usec'])
                ram=int((path/'memory.current').read_text())
                if cpu<0 or ram<0: continue
            except (OSError,ValueError,KeyError): continue
            used+=cpu; memory+=ram; found=True
        if not found: continue
        counters[key]=(now,used)
        prior=previous.get(key)
        percent=None
        if prior and now>prior[0] and used>=prior[1]:
            percent=round(min(100,100*(used-prior[1])/((now-prior[0])*1000000*max(1,os.cpu_count() or 1))),1)
        rows[key]={'cpu':percent,'memory_bytes':memory}
    return rows,counters


@contextmanager
def optional_slot(root=ROOT):
    """One optional heavy task across local processes; never gate alert delivery."""
    try:
        handle=open(Path(root)/'.optional-work.lock','a')
    except OSError:
        yield False
        return
    with handle:
        try: fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except (BlockingIOError,OSError):
            yield False
            return
        try: yield True
        finally: fcntl.flock(handle,fcntl.LOCK_UN)



def memory_pressure(path=Path("/proc/meminfo")):
    values={}
    try:
        for line in path.read_text().splitlines():
            key,value=line.split(":",1)
            values[key]=int(value.split()[0])
        total=values["MemTotal"]
        return 100*(1-values["MemAvailable"]/total) if total>0 else None
    except (OSError,ValueError,KeyError,IndexError):
        return None

def cpu_ticks(path=Path("/proc/stat")):
    try:
        v=[int(x) for x in path.read_text().splitlines()[0].split()[1:9]]
        return sum(v),v[3]+v[4]
    except (OSError,ValueError,IndexError):
        return None

def cpu_pressure(interval=1):
    a=cpu_ticks()
    time.sleep(interval)
    b=cpu_ticks()
    if not a or not b or b[0]<=a[0]:
        return None
    return max(0,min(100,100*(1-(b[1]-a[1])/(b[0]-a[0]))))

def allow_background():
    """Two samples; fail closed for optional work, never stop alert workers."""
    if defer_optional():
        return False
    try:
        disk=shutil.disk_usage(ROOT)
        if disk.free<GIB or disk.used/disk.total>=.92:
            return False
    except (OSError,ZeroDivisionError):
        return False
    for _ in range(2):
        memory=memory_pressure()
        cpu=cpu_pressure()
        if memory is None or cpu is None or memory>=85 or cpu>=80:
            return False
    return True

def _read(root):
    try:
        path=Path(root)/"resource-control.json"
        if path.stat().st_size>1000000: return {}
        value=json.loads(path.read_text())
        return value if isinstance(value,dict) and value.get("version")==1 else {}
    except (OSError,ValueError,TypeError):
        return {}

def sample(root=ROOT):
    try:
        mem={k:int(v.split()[0])*1024 for k,v in
             (line.split(":",1) for line in Path("/proc/meminfo").read_text().splitlines())
             if k in ("MemTotal","MemAvailable","SwapTotal","SwapFree")}
        disk=shutil.disk_usage(root)
        fs=os.statvfs(root)
        cpu=cpu_pressure()
        if cpu is None or not mem["MemTotal"] or not disk.total: return None
        return {"at":int(time.time()),"cpu":round(cpu,1),
                "memory":round(100*(1-mem["MemAvailable"]/mem["MemTotal"]),1),
                "memory_available":mem["MemAvailable"],
                "swap":round(100*(1-mem["SwapFree"]/mem["SwapTotal"]),1) if mem["SwapTotal"] else None,
                "disk":round(100*disk.used/disk.total,1),"disk_free":disk.free,
                "inode":round(100*(1-fs.f_favail/fs.f_files),1) if fs.f_files else None}
    except (OSError,ValueError,KeyError,IndexError,ZeroDivisionError):
        return None

def evaluate(point,previous=None):
    """Two consecutive high samples, three healthy samples to resume."""
    old=previous or {}
    reasons=[k for k,v in (("cpu",80),("memory",85),("disk",85),("inode",85))
             if type(point.get(k)) in (int,float) and point[k]>=v]
    if point["disk_free"]<2*GIB and "disk" not in reasons: reasons.append("disk")
    if point["memory_available"]<128*1024**2 and "memory" not in reasons: reasons.append("memory")
    critical=(point["memory"]>=95 or point["memory_available"]<128*1024**2
              or point["disk"]>=95 or point["disk_free"]<GIB
              or (point.get("inode") is not None and point["inode"]>=95))
    stamp=old.get("checked_at")
    continuous=type(stamp) is int and 0<point["at"]-stamp<=180
    prior=old.get("state") if continuous else "normal"
    count=(old.get("pressure_count",0) if continuous else 0)+1 if reasons else 0
    cpu_high=(old.get("cpu_high",0) if continuous else 0)+1 if point["cpu"]>=95 else 0
    safe=(point["cpu"]<70 and point["memory"]<78 and point["disk"]<82
          and point["disk_free"]>=2*GIB and point["memory_available"]>=256*1024**2
          and (point.get("inode") is None or point["inode"]<80))
    good=(old.get("healthy_count",0) if continuous else 0)+1 if safe else 0
    if critical or cpu_high>=2: state="critical"
    elif prior in ("limited","critical") and good<3: state=prior
    elif count>=2: state="limited"
    elif reasons: state="warning"
    else: state="normal"
    if state in ("limited","critical") and not reasons: reasons=list(old.get("reasons",[]))
    return {"version":1,"checked_at":point["at"],"state":state,"reasons":reasons,
            "pressure_count":min(10000,count),"cpu_high":min(10000,cpu_high),
            "healthy_count":min(10000,good),"sample":point,
            "changed_at":old.get("changed_at",point["at"]) if prior==state else point["at"]}

def _valid_point(p,now):
    return (isinstance(p,dict) and type(p.get("at")) is int and 0<=now-p["at"]<=7*86400
            and all(type(p.get(k)) in (int,float) and 0<=p[k]<=100 for k in ("cpu","memory","disk"))
            and type(p.get("disk_free")) is int and p["disk_free"]>=0)

def append_history(history,point):
    rows=[p for p in history if _valid_point(p,point["at"])]
    if not rows or point["at"]-rows[-1]["at"]>=300:
        rows.append({k:point[k] for k in ("at","cpu","memory","disk","disk_free")})
    return rows[-HISTORY_LIMIT:]

def _write(root,report):
    root=Path(root)
    fd,tmp=tempfile.mkstemp(dir=root,prefix=".resource-control-")
    try:
        with os.fdopen(fd,"w") as out: json.dump(report,out,separators=(",",":"))
        os.replace(tmp,root/"resource-control.json")
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def cpu_pressure_evidence(previous, point, usage):
    """Keep bounded service-counter samples from pressure periods, not guessed causes."""
    at = point["at"]
    rows = [r for r in (previous if isinstance(previous,list) else []) if isinstance(r,dict)
            and type(r.get("at")) is int and 0 <= at-r["at"] <= 7*86400]
    if point["cpu"] >= 80:
        services = {name: round(value["cpu"],1) for name,value in usage.items()
                    if name in (*SERVICE_CGROUPS, "containers") and isinstance(value,dict)
                    and type(value.get("cpu")) in (int,float) and 0 <= value["cpu"] <= 100}
        rows.append({"at":at,"cpu":point["cpu"],"service_cpu":services,
                     "status":"observed" if services else "unverified"})
    return rows[-168:]


def monitor(root=ROOT):
    """One independent low-cost sampler; no extra requests or content scans."""
    previous=_read(root)
    counters={}
    while True:
        started=time.monotonic()
        try:
            point=sample(root)
            if point:
                report=evaluate(point,previous)
                report["service_usage"],counters=service_usage(previous=counters)
                report["history"]=append_history(previous.get("history",[]),point)
                report["cpu_pressure_evidence"]=cpu_pressure_evidence(previous.get("cpu_pressure_evidence",[]),point,report["service_usage"])
                if report["state"]!=previous.get("state"):
                    logging.info("RESOURCE_GUARD_STATE state=%s reasons=%s",report["state"],",".join(report["reasons"]))
                _write(root,report)
                previous=report
        except Exception as exc:
            logging.warning("RESOURCE_GUARD_UNAVAILABLE type=%s",type(exc).__name__)
        try:
            from recovery_manager import record_local_reliability
            record_local_reliability(root)
        except Exception as exc:
            logging.warning("LOCAL_RELIABILITY_UNAVAILABLE type=%s",type(exc).__name__)
        time.sleep(max(1,60-(time.monotonic()-started)))

def public_resource_state(root=ROOT,now=None):
    now=int(time.time() if now is None else now)
    r=_read(root)
    at=r.get("checked_at")
    if type(at) is not int or not 0<=now-at<=180 or r.get("state") not in ("normal","warning","limited","critical"):
        return {"state":"unverified","checked_at":None}
    if not _valid_point(r.get("sample"),now):
        return {"state":"unverified","checked_at":None}
    return {k:r.get(k) for k in ("version","checked_at","state","reasons","sample","changed_at","history","service_usage","cpu_pressure_evidence")}

def defer_optional(root=ROOT):
    """Only confirmed pressure defers optional discovery; unknown is not overload."""
    return public_resource_state(root).get("state") in ("limited","critical")

def guarded_optional(callback):
    if not allow_background():
        logging.info("RESOURCE_OPTIONAL_TASK_DEFERRED")
        return None
    with optional_slot() as acquired:
        if not acquired:
            logging.info("RESOURCE_OPTIONAL_TASK_BUSY")
            return None
        return callback()
