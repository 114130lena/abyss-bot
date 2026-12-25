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

def observe(name,ok,root=ROOT,now=None,reason=None,route=None):
    if name not in SERVICES: raise ValueError("unknown service")
    root=Path(root); now=int(time.time() if now is None else now)
    with LOCK:
        try:
            state=_read(root)
            old=state.get(name,{})
            row={"status":"normal" if ok else "retrying","failures":0 if ok else min(100000,int(old.get("failures",0))+1),"checked_at":now,"last_success":now if ok else old.get("last_success"),"recovered":int(old.get("recovered",0))+int(ok and old.get("status")=="retrying")}
            if ok and old.get("status")=="retrying": row["last_recovered"]=now
            elif old.get("last_recovered"): row["last_recovered"]=old["last_recovered"]
            if reason in ("authentication","permission","rate_limit","upstream","network","unknown","backup_retry"): row["reason"]=reason
            if name=="youtube" and route in ("websub","rss","mixed"):
                row["route"]=route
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
def local_notice_status(root, resource):
    """Shared read-only status for the public center and operational audit."""
    try:
        from notice_ai import notice_mode
        from notice_intelligence import local_replay_quality
        mode = notice_mode()
    except Exception:
        return {"configured_mode": "unverified", "replay": {"status": "unverified"}}
    # Never start a replay during pressure or without current resource evidence.
    try:
        replay = (local_replay_quality(root) if resource.get("state") == "normal"
                  else {"status": "deferred"})
    except Exception:
        replay = {"status": "unverified"}
    return {"configured_mode": mode, "replay": replay}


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
        rows[name]["reason"]=raw.get("reason") if raw.get("reason") in ("authentication","permission","rate_limit","upstream","network","unknown","backup_retry") else None
        if name=="youtube" and raw.get("route") in ("websub","rss","mixed"):
            rows[name]["route"]=raw["route"]
        checked=rows[name]["checked_at"]
        if checked is None or not 0<=now-checked<=STALE_SECONDS[name]: rows[name]["status"]="unverified"
    disk=shutil.disk_usage(root)
    from resource_guard import memory_pressure, public_resource_state
    mem=memory_pressure()
    resource=public_resource_state(root)
    try:
        from notice_intelligence import public_analysis_quality,public_correction_quality
        schedule_quality=public_analysis_quality(root)
        schedule_quality['correction']=public_correction_quality(root)
    except Exception:
        schedule_quality={"status":"unverified"}
    schedule_quality["local_engine"] = local_notice_status(root, resource)

    try:
        worker_report=json.loads((root/"worker-health.json").read_text())
        if not isinstance(worker_report,dict) or not isinstance(worker_report.get("workers"),dict) or not 0<=now-int(worker_report["checked_at"])<=3600: worker_report={}
    except (OSError,ValueError,KeyError,TypeError): worker_report={}
    workers={name:{"status":row.get("status"),"age_seconds":row.get("age_seconds")} for name,row in worker_report.get("workers",{}).items() if name in WATCHED and isinstance(row,dict) and row.get("status") in ("responsive","stalled") and type(row.get("age_seconds")) is int}
    return {"delivery_evidence":public_delivery_evidence(root,now),"backup_evidence":public_backup_evidence(root,rows["backup"],now),"local_reliability":read_local_reliability(root,now),"schedule_quality":schedule_quality,"resource_control":resource,"workers":workers,"workers_checked_at":worker_report.get("checked_at"),"checked_at":now,"services":rows,"memory_percent":round(mem,1) if mem is not None else None,"disk_used_percent":round(100*disk.used/disk.total,1),"disk_free_bytes":disk.free}
def _valid_backup(path):
    if not path.is_file() or path.is_symlink(): return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as db:
            return db.execute("PRAGMA quick_check").fetchone()==("ok",)
    except (OSError,sqlite3.Error):
        return False

PRIVATE_JSON_BACKUPS = ("notice_ai_learning.json", "notice_ai_revisions.json",
                        "notice_schedule_state.json", "notice_analysis_evidence.json",
                        "discord_event_delivery_ledger.json", "x_repost_delivery_ledger.json")


def _read_backup_json(path):
    if path.is_symlink():
        raise ValueError("backup symlink")
    raw = path.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("backup JSON")
    if path.name.startswith("notice_ai_learning.json") and (
            data.get("version") != 1 or not isinstance(data.get("examples"), list)):
        raise ValueError("learning format")
    return raw


def _backup_notice_json(root, dest):
    names = []
    for name in PRIVATE_JSON_BACKUPS:
        source = root / name
        if not source.exists():
            continue
        raw = _read_backup_json(source)
        latest, previous = dest/(name+".latest"), dest/(name+".previous")
        if latest.exists():
            try:
                prior = _read_backup_json(latest)
            except (OSError, ValueError):
                prior = None
            if prior is not None and prior != raw:
                _atomic_backup_bytes(dest, previous, prior)
        _atomic_backup_bytes(dest, latest, raw)
        names.append(name)
    return names


def _atomic_backup_bytes(directory, path, raw):
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".backup-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _verify_isolated_restore(dest, json_names):
    # Restore actual copies into an isolated temporary directory, never live paths.
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=dest) as tmp:
        target = Path(tmp)
        for name in ("archive_auth.sqlite3", "abyss_archive.sqlite3"):
            source = dest/(name+".latest")
            if not _valid_backup(source):
                return False
            with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True)) as src, closing(sqlite3.connect(target/name)) as dst:
                src.backup(dst)
            if not _valid_backup(target/name):
                return False
        for name in json_names:
            raw = _read_backup_json(dest/(name+".latest"))
            _atomic_backup_bytes(target, target/name, raw)
            if _read_backup_json(target/name) != raw:
                return False
    return True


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
            # Never displace the last verified previous generation with a
            # damaged latest file. Keep latest in place until the new copy is ready.
            with open(tmp,"rb") as verified:
                os.fsync(verified.fileno())
            if _valid_backup(current):
                fd,link=tempfile.mkstemp(dir=dest,prefix=".previous-")
                os.close(fd)
                os.unlink(link)
                try:
                    os.link(current,link,follow_symlinks=False)
                    os.replace(link,previous)
                finally:
                    if os.path.exists(link): os.unlink(link)
            os.replace(tmp,current)
            dirfd=os.open(dest,os.O_RDONLY|os.O_DIRECTORY)
            try: os.fsync(dirfd)
            finally: os.close(dirfd)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
    json_names = _backup_notice_json(root, dest)
    restored = _verify_isolated_restore(dest, json_names)
    _atomic_backup_bytes(dest, dest/"restore-evidence.json", json.dumps(
        {"checked_at": int(time.time()), "verified": restored, "notice_files": json_names}).encode())
    return restored
def run_backup_loop():
    def attempt():
        try:
            ok=backup_databases()
        except Exception:
            logging.warning("RECOVERY_BACKUP_FAILED")
            ok=False
        observe("backup",ok,reason=None if ok else "backup_retry")
        return ok
    while True:
        if not attempt():
            delay=backup_retry_delay()
            if delay is not None:
                time.sleep(delay)
                attempt()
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

# A policy decision is evidence-based, not proof that a recovery ran.
# Fixed identifiers/actions only: no raw errors, commands, secrets or dynamic code.
INCIDENT_LABELS={"cafe":"네이버 카페","x_hanayo":"히요리 X 알림","x_huya":"후야 X 알림","archive":"방송 다시보기","hub":"정보 패널","backup":"DB 백업","chzzk":"치지직","youtube":"유튜브","bridge":"Bluebird 원본 수집","disk":"저장 공간","memory":"메모리","cpu":"CPU","inode":"디스크 파일 수용량"}
INCIDENT_ACTIONS={
    "authentication":("인증 오류","로그인 상태 확인 및 필요시 관리자 인증 갱신","review"),
    "permission":("권한 오류","기존 권한 확인 및 관리자 수정","review"),
    "rate_limit":("호출 제한","서버가 지정한 제한 시간 준수, 기존 보조 경로 유지","automatic"),
    "upstream":("원본 서버 오류","기존 제한 재시도 및 보조 경로 유지","automatic"),
    "network":("연결 오류","기존 제한 재시도, DNS·HTTPS 연결 점검","automatic"),
    "unknown":("원인 미확인","실제 요청의 HTTP 상태, 예외 및 응답 형식 확인","diagnose"),
    "unavailable":("원본 수집 실패","라이브러리 버전, 실제 HTTP 응답 및 수집 예외 점검","diagnose"),
    "compatibility":("라이브러리 또는 응답 호환성 오류","실제 설치 버전 및 공식 수정 내역 확인; 격리 검증 전 자동 업데이트 금지","diagnose"),
    "stale":("집계 갱신 지연","최근 실행 기록과 작업 상태 확인; 정상으로 간주하지 않음","diagnose"),
    "resource":("자원 부족","선택적 작업 제한 여부 및 여유 공간 확인, 원본 자동 삭제 금지","review"),
    "resource_protect":("자원 보호 작동","선택 작업 제한, 안정 수치 3회 연속 확인 후 재개","automatic"),
    "backup_retry":("백업 실패","안전한 백업 재시도 1회; 원본 DB 변경 금지","automatic"),
}
def incident_plan(report, previous=None, now=None):
    """Return only redacted, fixed-policy diagnoses; stale/missing is not failure."""
    now=int(time.time() if now is None else now)
    previous=previous if isinstance(previous,dict) else {}
    report=report if isinstance(report,dict) else {}
    stamp=report.get("checked_at")
    fresh=type(stamp) is int and -60<=now-stamp<=2700
    result={"version":1,"checked_at":stamp if fresh else None,"incidents":[],"verified_normal":[]}
    if not fresh: return result
    prior={x.get("key"):x for x in previous.get("incidents",[]) if isinstance(x,dict)}
    def add(key,reason,evidence,confirmed=True,failures=1):
        reason=reason if reason in INCIDENT_ACTIONS else "unknown"
        cause,action,mode=INCIDENT_ACTIONS[reason]
        old=prior.get(key,{})
        prev_stamp=old.get("evidence_at")
        consecutive=confirmed and old.get("confirmed") is True and type(prev_stamp) is int and 0<=stamp-prev_stamp<=2700
        repeated=consecutive and stamp>prev_stamp
        old_count=old.get("observations",1)
        old_count=old_count if type(old_count) is int and 1<=old_count<=10000 else 1
        count=min(10000,old_count+int(repeated)) if consecutive else 1
        result["incidents"].append({"key":key,"label":INCIDENT_LABELS[key],"reason":reason,"cause":cause,"action":action,"mode":mode,"evidence":evidence,"confirmed":confirmed,"observations":count,"persistent":confirmed and (failures>=3 or count>=2),"evidence_at":stamp})
    services=report.get("services") or {}
    for key in ("cafe","x_hanayo","x_huya","archive","hub","backup","chzzk","youtube"):
        v=services.get(key) or {}
        checked=v.get("checked_at")
        valid=type(checked) is int and 0<=now-checked<=STALE_SECONDS[key]
        if valid and v.get("status")=="normal" and type(v.get("last_success")) is int and 0<=now-v["last_success"]<=STALE_SECONDS[key]:
            result["verified_normal"].append(key)
        elif valid and v.get("status")=="retrying":
            count=v.get("failures")
            count=count if type(count) is int and count>0 else 1
            reason=v.get("reason") or ("backup_retry" if key=="backup" else "unknown")
            add(key,reason,"실제 작업 연속 실패 "+str(count)+"회",True,count)
        else:
            add(key,"stale","최근 실제 성공 또는 실패 기록 부족",False)
    b=report.get("bluebird_bridge") or {}
    accounts=b.get("accounts") or {}
    values=[accounts.get(k) or {} for k in ("hanayohiyori","sakihanehuya")]
    if b.get("status")=="fresh" and all(v.get("status")=="normal" and type(v.get("last_success")) is int and 0<=now-v["last_success"]<=2400 for v in values):
        result["verified_normal"].append("bridge")
    elif b.get("status") in ("failed","degraded"):
        failed=[v for v in values if v.get("status") in ("failed","partial")]
        reasons={v.get("reason") for v in failed}
        reason=next(iter(reasons)) if len(reasons)==1 else "unavailable"
        add("bridge",reason or "unavailable","원본 계정 "+str(len(failed))+"개 수집 실패 또는 일부 수집",bool(failed))
    elif b.get("status")!="disabled":
        add("bridge","stale","원본 수집 성공 여부 미검증",False)
    resource=report.get("resource_control") or {}
    sample=resource.get("sample") or {}
    guard_stamp=resource.get("checked_at")
    guard_fresh=(resource.get("state") in ("normal","warning","limited","critical")
                 and type(guard_stamp) is int and 0<=now-guard_stamp<=180)
    if guard_fresh:
        for key in ("cpu","memory","disk","inode"):
            value=sample.get(key)
            if type(value) not in (int,float) or not 0<=value<=100: continue
            if key in (resource.get("reasons") or []):
                guarded=resource["state"] in ("limited","critical")
                add(key,"resource_protect" if guarded else "resource",
                    "사용률 "+str(value)+"% · "+("선택 작업 제한" if guarded else "연속 관측"),
                    True,3 if guarded else 1)
            elif resource["state"]=="normal":
                result["verified_normal"].append(key)
    else:
        for key,field,limit in (("disk","disk_used_percent",80),("memory","memory_percent",85)):
            value=report.get(field)
            if type(value) in (float,int) and 0<=value<=100:
                if value>=limit: add(key,"resource","사용률 "+str(round(value,1))+"%",True)
                # Without the absolute-free-space/available-RAM sample a low
                # percentage alone cannot close a previously observed incident.
    result["incidents"].sort(key=lambda x:(not x["confirmed"],not x["persistent"],x["key"]))
    return result

def backup_retry_delay(root=ROOT):
    """One bounded retry after a failed backup; never retry under low disk pressure."""
    try:
        return 900 if shutil.disk_usage(root).free>=1024**3 else None
    except OSError:
        return None

def incident_history(plan,previous=None,now=None):
    """Record observed transitions only; unknown cannot close an incident."""
    now=int(time.time() if now is None else now)
    previous=previous or {}
    states=dict(previous.get("active",{}))
    events=[x for x in previous.get("events",[]) if isinstance(x,dict)
            and type(x.get("at")) is int and 0<=now-x["at"]<=7*86400][-300:]
    stamp=plan.get("checked_at")
    if type(stamp) is int and -60<=now-stamp<=2700:
        for row in plan.get("incidents",[]):
            if not row.get("confirmed"): continue
            key=row["key"]; old=states.get(key)
            if not old or old.get("reason")!=row["reason"]:
                events.append({"at":stamp,"key":key,"kind":"detected" if not old else "changed","reason":row["reason"]})
                states[key]={"since":old["since"] if old else stamp,"reason":row["reason"]}
        for key in plan.get("verified_normal",[]):
            if key in states:
                old=states.pop(key)
                events.append({"at":stamp,"key":key,"kind":"recovered","duration":max(0,stamp-old["since"])})
    return {"active":states,"events":events[-300:]}

# One observation per 15-minute UTC bucket; 30-day bounded history.
# Counts are observation outcomes, never a claim of continuous uptime.
RELIABILITY_KEYS=("bridge","cafe","x_hanayo","x_huya","archive","hub","backup","chzzk","youtube")
def reliability_history(plan, previous=None, now=None):
    now=int(time.time() if now is None else now)
    previous=previous if isinstance(previous,dict) else {}
    current=now//900
    floor=current-30*96+1
    days={}
    for raw_day,row in (previous.get("days") or {}).items():
        if not isinstance(row,dict) or not str(raw_day).isdigit(): continue
        day=int(raw_day)
        if floor//96<=day<=current//96:
            days[str(day)]=row
    last=previous.get("last_slot")
    first=previous.get("first_slot")
    stamp=plan.get("checked_at")
    if type(stamp) is int and -60<=now-stamp<=2700:
        slot=stamp//900
        if slot<=current and (type(last) is not int or slot>last):
            day=str(slot//96)
            row=days.setdefault(day,{"slots":0,"counts":{}})
            row["slots"]+=1
            verified=set(plan.get("verified_normal",[]))
            failed={i.get("key") for i in plan.get("incidents",[]) if i.get("confirmed")}
            for key in RELIABILITY_KEYS:
                counts=row["counts"].setdefault(key,{"normal":0,"failed":0,"unknown":0})
                status="failed" if key in failed else "normal" if key in verified else "unknown"
                counts[status]+=1
            last=slot
            if type(first) is not int: first=slot
    result={"version":1,"first_slot":first,"last_slot":last,"days":days}
    # Use seven UTC calendar days, from first actual observation if newer.
    # Missing collection slots remain separate from observed unknown outcomes.
    if type(first) is int and type(last) is int and last>=first:
        start=max(first,(current//96-6)*96)
        expected=max(0,current-start+1)
        rows=[v for k,v in days.items() if int(k)>=current//96-6]
        slots=sum(v["slots"] for v in rows)
        summary={}
        for key in RELIABILITY_KEYS:
            summary[key]={status:sum(v["counts"].get(key,{}).get(status,0) for v in rows)
                          for status in ("normal","failed","unknown")}
        result["week"]={"expected":expected,"observed":slots,"missing":max(0,expected-slots),"services":summary}
    return result


# Local sampling is independent of GitHub Actions schedule/SSH/publication.
# It reads existing telemetry only, never performs a network check or retries
# a service. One actual observation per 15-minute slot.
def _local_bridge_status(now,path=None):
    if os.getenv("X_BLUEBIRD_BRIDGE_ENABLED","1").strip().lower() in ("0","false","off","no"):
        return {"status":"disabled"}
    path=Path(path or os.getenv("X_BLUEBIRD_BRIDGE_PATH","/home/ubuntu/bluebird-shadow/data/bluebird_bridge_events.json"))
    result={"status":"unverified"}
    try:
        if path.stat().st_size>1500000: return result
        raw=json.loads(path.read_text())
        stamp=raw.get("updated_at")
        if raw.get("version")!=1 or type(stamp) is not int or not 0<=now-stamp<=240:
            return result
        users=raw.get("users")
        health=raw.get("health")
        if not isinstance(users,dict) or not isinstance(health,dict): return result
        accounts={}
        for key in ("hanayohiyori","sakihanehuya"):
            if not isinstance(users.get(key),list): return result
            h=health.get(key) or {}
            checked=h.get("checked_at")
            success=h.get("last_success")
            status=h.get("status")
            if type(checked) is not int or not 0<=now-checked<=240 or status not in ("normal","failed","partial"):
                status="unknown"
            if status=="normal" and (type(success) is not int or not 0<=now-success<=240):
                status="unknown"
            accounts[key]={"status":status,"last_success":success if type(success) is int else None,
                           "reason":h.get("reason") if h.get("reason") in INCIDENT_ACTIONS else None}
        statuses=[h["status"] for h in accounts.values()]
        result["accounts"]=accounts
        result["status"]="fresh" if all(v=="normal" for v in statuses) else "failed" if all(v=="failed" for v in statuses) else "degraded" if any(v in ("failed","partial") for v in statuses) else "unverified"
    except (OSError,ValueError,TypeError,AttributeError,KeyError):
        pass
    return result

def _local_reliability_path(root):
    return Path(root)/"reliability-local.json"

def read_local_reliability(root=ROOT,now=None):
    now=int(time.time() if now is None else now)
    try:
        previous=json.loads(_local_reliability_path(root).read_text())
        if previous.get("source")!="server_local" or previous.get("version")!=1:
            return None
        last=previous.get("last_slot")
        if type(last) is not int or last>now//900: return None
        # Recompute gaps to the actual current time without inventing samples.
        result=reliability_history({},previous,now=now)
        result["source"]="server_local"
        result["last_observed_at"]=previous.get("last_observed_at")
        return result
    except (OSError,ValueError,TypeError,AttributeError,KeyError):
        return None

def record_local_reliability(root=ROOT,now=None,bridge_path=None):
    root=Path(root)
    now=int(time.time() if now is None else now)
    previous=read_local_reliability(root,now)
    if previous and previous.get("last_slot")==now//900: return False
    # No old public snapshot can supply current evidence.
    try: services=_read(root)
    except (OSError,ValueError,TypeError): services={}
    plan=incident_plan({"checked_at":now,"services":services,
                        "bluebird_bridge":_local_bridge_status(now,bridge_path)},now=now)
    result=reliability_history(plan,previous,now=now)
    result["source"]="server_local"
    result["last_observed_at"]=now
    fd,tmp=tempfile.mkstemp(dir=root,prefix=".reliability-")
    try:
        with os.fdopen(fd,"w") as out:
            json.dump(result,out,separators=(",",":"))
        os.replace(tmp,_local_reliability_path(root))
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
    return True

def publication_reliability(data,previous,now=None):
    """Do not double-count overlapping server/publication observations."""
    now=int(time.time() if now is None else now)
    local=data.pop("local_reliability",None)
    old=previous.get("reliability") or {}
    if isinstance(local,dict) and local.get("source")=="server_local":
        # Retain the pre-migration summary separately for audit, not as local
        # observations. No invented backfill of missing slots.
        if old.get("source")!="server_local" and old.get("week"):
            data["reliability_before_local"]=old["week"]
        elif previous.get("reliability_before_local"):
            data["reliability_before_local"]=previous["reliability_before_local"]
        return local
    if old.get("source")=="server_local":
        result=reliability_history({},old,now=now)
        result["source"]="server_local"
        result["last_observed_at"]=old.get("last_observed_at")
        if previous.get("reliability_before_local"):
            data["reliability_before_local"]=previous["reliability_before_local"]
        return result
    result=reliability_history(data.get("diagnosis",{}),old,now=now)
    result["source"]="publication"
    return result


# Measurement only: independent observation of eligible newly discovered Cafe
# items before delivery, not a new delivery queue or replay mechanism.
_EXPECTED_LOCK=threading.Lock()
_EXPECTED_LIMIT=4000

def observe_cafe_expected(menu,articles,root=ROOT,now=None):
    root=Path(root)
    now=int(time.time() if now is None else now)
    menu=str(menu)
    if not menu.isdigit(): return
    keys={"cafe:"+menu+":"+str(a.get("id","")) for a in articles
          if isinstance(a,dict) and str(a.get("id","")).isdigit()}
    if not keys: return
    path=root/"cafe-delivery-observed.json"
    with _EXPECTED_LOCK:
        try:
            try: old=json.loads(path.read_text())
            except FileNotFoundError: old={"version":1,"items":{},"started_at":now}
            if old.get("version")!=1 or not isinstance(old.get("items"),dict):
                raise ValueError("invalid observation journal")
            items={k:v for k,v in old["items"].items() if type(v) is int and 0<=now-v<=30*86400}
            for key in keys: items.setdefault(key,now)
            overflow=old.get("overflow_at")
            if len(items)>_EXPECTED_LIMIT: overflow=now
            items=dict(sorted(items.items(),key=lambda x:x[1])[-_EXPECTED_LIMIT:])
            out={"version":1,"started_at":old.get("started_at",now),"items":items,"overflow_at":overflow}
            if out==old: return
            fd,tmp=tempfile.mkstemp(dir=root,prefix=".cafe-observed-")
            try:
                with os.fdopen(fd,"w") as stream: json.dump(out,stream,separators=(",",":"))
                os.replace(tmp,path)
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
        except (OSError,ValueError,TypeError,AttributeError):
            logging.warning("CAFE_DELIVERY_OBSERVATION_UNAVAILABLE")

def public_delivery_evidence(root=ROOT,now=None):
    """Aggregate exact-event receipts, not the total number of source posts."""
    from datetime import datetime,timezone
    root=Path(root)
    now=int(time.time() if now is None else now)
    cutoff=now-7*86400
    result={"status":"unverified","source_omission_rate":None,"window_days":7,
            "cafe_observed":{"status":"unverified"}}
    path=root/"discord_event_delivery_ledger.json"
    try:
        if path.stat().st_size>16*1024*1024: return result
        ledger=json.loads(path.read_text())
        if not isinstance(ledger,dict): return result
        counts={"sent":0,"pending":0,"uncertain":0,"unknown":0}
        platforms={}
        outstanding=0
        for key,row in ledger.items():
            if not isinstance(row,dict): return result
            try:
                dt=datetime.fromisoformat(row["at"].replace("Z","+00:00"))
                if dt.tzinfo is None: return result
                at=int(dt.timestamp())
            except (KeyError,ValueError,TypeError,AttributeError,OverflowError,OSError): return result
            status=row.get("status")
            if status not in ("sent","pending","uncertain"): status="unknown"
            if status in ("pending","uncertain") and at<=now-900: outstanding+=1
            if not cutoff<=at<=now: continue
            counts[status]+=1
            platform=key.split(":",1)[0]
            if platform not in ("cafe","youtube","chzzk-live","chzzk-replay","x-original","x-repost","x-space"):
                platform="other"
            bucket=platforms.setdefault(platform,{"sent":0,"pending":0,"uncertain":0,"unknown":0})
            bucket[status]+=1
        result.update(status="observed",receipts=counts,platforms=platforms,
                      outstanding_over_15min=outstanding)
        p=root/"cafe-delivery-observed.json"
        if p.stat().st_size>2*1024*1024: return result
        observed=json.loads(p.read_text())
        if observed.get("version")!=1 or not isinstance(observed.get("items"),dict): return result
        # Give normal delivery a 15-minute grace interval; exclude newly
        # discovered events from the rate denominator until that expires.
        rows={k:v for k,v in observed["items"].items() if type(v) is int and cutoff<=v<=now}
        matured=[k for k,v in rows.items() if v<=now-900]
        accepted=sum(ledger.get(k,{}).get("status")=="sent" for k in matured)
        overflow=observed.get("overflow_at")
        limited=type(overflow) is int and overflow>=cutoff
        result["cafe_observed"]={"status":"limited" if limited else "observed",
             "discovered":len(rows),"matured":len(matured),"acknowledged":accepted,
             "unconfirmed":len(matured)-accepted,"within_grace":len(rows)-len(matured),
             "since":observed.get("started_at"),
             "unconfirmed_percent":round(100*(len(matured)-accepted)/len(matured),2) if matured and not limited else None}
    except (OSError,ValueError,TypeError,AttributeError,KeyError,OverflowError):
        pass
    return result

def public_backup_evidence(root,service,now=None):
    """Last completed integrity-checked backup plus file availability.
    Presence is not a new integrity check or an off-host restore test.
    """
    now=int(time.time() if now is None else now)
    dest=Path(root)/"private_backups"
    latest=previous=0
    if not dest.is_symlink():
        for name in ("archive_auth.sqlite3","abyss_archive.sqlite3"):
            for generation in ("latest","previous"):
                p=dest/(name+"."+generation)
                try: exists=not p.is_symlink() and p.is_file() and p.stat().st_size>0
                except OSError: exists=False
                if exists:
                    if generation=="latest": latest+=1
                    else: previous+=1
    last=service.get("last_success")
    age=now-last if type(last) is int and 0<=last<=now else None
    try:
        proof = json.loads((dest/"restore-evidence.json").read_text())
        restored = proof.get("verified") is True and 0 <= now-int(proof["checked_at"]) <= 43200
        notice_files = sum((dest/(name+".latest")).is_file() for name in PRIVATE_JSON_BACKUPS)
    except (OSError, ValueError, TypeError, KeyError):
        restored, notice_files = False, 0
    return {"latest_present":latest,"previous_present":previous,"expected_databases":2,
            "notice_files_present":notice_files,
            "last_verified_backup_at":last if age is not None else None,
            "age_seconds":age,"status":"observed" if age is not None else "unverified",
            "offsite_verified":False,"restore_verified":restored}

def operational_indicators(data,now=None):
    """Observed incident transitions, not exact downtime or fault-free uptime."""
    now=int(time.time() if now is None else now)
    hist=data.get("incident_history") or {}
    resource={"cpu","memory","disk","inode"}
    groups={}
    for label,is_resource in (("service",False),("resource",True)):
        events=[e for e in hist.get("events",[]) if isinstance(e,dict)
                and type(e.get("at")) is int and 0<=now-e["at"]<=7*86400
                and (e.get("key") in resource)==is_resource]
        durations=sorted(e["duration"] for e in events if e.get("kind")=="recovered"
                         and type(e.get("duration")) is int and e["duration"]>=0)
        groups[label]={"detected":sum(e.get("kind")=="detected" for e in events),
                       "recovered":len(durations),
                       "active":sum((key in resource)==is_resource for key in hist.get("active",{})),
                       "mean_observed_recovery_seconds":round(sum(durations)/len(durations),1) if durations else None,
                       "max_observed_recovery_seconds":max(durations) if durations else None}
    return {"window_days":7,"incidents":groups}


