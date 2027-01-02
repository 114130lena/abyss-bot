"""Persistent exact-event Discord notification idempotency across all workers.

An event key is a PLATFORM:OWNER:EXTERNAL_ID, independent from the
image selection and content. Claims are written BEFORE the webhook request.
If Discord may have accepted a send whose acknowledgement was lost, block
automatic retries and expose the pending state for operator reconciliation.
"""
import fcntl
import json
import logging
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from discord_v2 import X_PLATFORM_LABEL, X_PLATFORM_LABELS

BASE = Path(os.getenv("BOT_DATA_DIR", "/home/ubuntu/chzzk-bot"))
LEDGER = BASE / "discord_event_delivery_ledger.json"
LOCK = BASE / "discord_event_delivery_ledger.lock"
PATTERN = re.compile(r"^[a-z][a-z0-9_-]{1,25}:[A-Za-z0-9_-]{1,90}:[A-Za-z0-9_.:-]{1,160}$")
RETENTION_DAYS = 365


def _read():
    try:
        state = json.loads(LEDGER.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError("Event delivery journal unreadable; notifications blocked to prevent replay") from exc
    if not isinstance(state, dict) or any(not isinstance(v, dict) for v in state.values()):
        raise ValueError("Invalid event delivery journal; delivery blocked")
    return state


def _write(state):
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".discord_event_", dir=str(LEDGER.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, LEDGER)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _locked(operation):
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with LOCK.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            return operation()
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def claim(key, now=None):
    if not isinstance(key, str) or not PATTERN.fullmatch(key):
        raise ValueError("Invalid notification event identity")
    now = now or datetime.now(timezone.utc)
    def action():
        history = _read()
        if key in history:
            logging.warning("DISCORD_EVENT_DUPLICATE_SUPPRESSED key=%s status=%s",
                            key, history[key].get("status", "unknown"))
            return False
        cutoff = (now - timedelta(days=RETENTION_DAYS)).isoformat()
        # Pending/uncertain requests are never silently forgotten.
        history = {k:v for k,v in history.items()
                   if v.get("status") != "sent" or v.get("at", "") >= cutoff}
        history[key] = {"at": now.isoformat(), "status": "pending"}
        _write(history)
        return True
    return _locked(action)


def release_preconnect(key):
    """Only release a claim when transport proves no connection was established."""
    if not isinstance(key, str) or not PATTERN.fullmatch(key):
        raise ValueError("Invalid notification event identity")
    def action():
        history = _read()
        if history.get(key, {}).get("status") != "pending":
            return False
        del history[key]
        _write(history)
        logging.info("DISCORD_PRECONNECT_CLAIM_RELEASED key=%s", key)
        return True
    return _locked(action)


def public_activity_title(key, title):
    """Bounded display-only metadata for the two official creators."""
    if not isinstance(title, str) or not re.fullmatch(
        r"(?:cafe:(?:431|382):\d{1,20}|x-original:(?:hanayohiyori|sakihanehuya):\d{1,25}|youtube:(?:UCHAr9pWGS30akL4MQCQT4uQ|UC0YQnenKBCu5sGb7H61n6HA):[A-Za-z0-9_-]{11})", key
    ):
        return ""
    title = re.sub(r"https?://\S+", "", title)
    title = " ".join(title.split())
    return title[:120]


def update(key, status, now=None, receipt=None, public_title=None, media_check=None):
    if status not in ("sent", "uncertain"):
        raise ValueError("Unsupported event delivery status")
    now = now or datetime.now(timezone.utc)
    def action():
        history = _read()
        if key not in history:
            raise ValueError("Event delivery claim missing")
        previous = history[key]
        if previous.get("status")=="sent" and status=="uncertain":
            return
        row={**previous, "at": now.isoformat(), "status": status,
             "claimed_at": previous.get("claimed_at", previous.get("at", now.isoformat()))}
        if status=="sent":
            preview=public_activity_title(key, public_title)
            if preview:
                row["public_title"]=preview
        if status=="sent" and isinstance(receipt,dict):
            fields=("id","channel_id","webhook_id")
            if all(isinstance(receipt.get(k),str) and receipt[k].isdigit() for k in fields):
                row["receipt"]={k:receipt[k] for k in fields}
        if status=="sent" and isinstance(media_check,dict):
            expected,received=media_check.get("expected"),media_check.get("received")
            if type(expected) is int and 0<=expected<=10 and (received is None or type(received) is int and 0<=received<=10):
                row["media_check"]={"expected":expected,"received":received,"source_complete":media_check.get("source_complete") is True}
        history[key]=row
        _write(history)
    _locked(action)


def get_status(key):
    """Read one event's durable receipt without exposing its message body."""
    if not isinstance(key, str) or not PATTERN.fullmatch(key):
        raise ValueError("Invalid notification event identity")
    return _locked(lambda: _read().get(key, {}).get("status"))

def get_receipt(key):
    if not isinstance(key,str) or not PATTERN.fullmatch(key) or not key.startswith("cafe:"):
        return None
    def action():
        row=_read().get(key,{})
        receipt=row.get("receipt")
        if row.get("status")!="sent" or not isinstance(receipt,dict): return None
        if not all(isinstance(receipt.get(k),str) and receipt[k].isdigit()
                   for k in ("id","channel_id","webhook_id")): return None
        return dict(receipt)
    return _locked(action)

def remember_receipt(key,receipt):
    """Only attach a verified historical receipt to an already sent event."""
    if not isinstance(key,str) or not PATTERN.fullmatch(key) or not key.startswith("cafe:"): return False
    if not isinstance(receipt,dict) or not all(isinstance(receipt.get(k),str) and receipt[k].isdigit()
            for k in ("id","channel_id","webhook_id")): return False
    def action():
        state=_read()
        row=state.get(key,{})
        if row.get("status")!="sent": return False
        new={k:receipt[k] for k in ("id","channel_id","webhook_id")}
        if row.get("receipt") and row["receipt"]!=new: return False
        if row.get("receipt")==new: return True
        row["receipt"]=new
        _write(state)
        return True
    return _locked(action)


def reconcile_receipt(key, expected, receipt, delivered_at):
    """Compare-and-set a proven receipt; never re-open or resend an event."""
    if not PATTERN.fullmatch(key) or expected.get("status") not in ("pending", "uncertain"):
        return False
    fields = ("id", "channel_id", "webhook_id")
    if not isinstance(receipt,dict) or not all(str(receipt.get(k,"")).isdigit() for k in fields):
        return False
    if not isinstance(delivered_at,datetime) or delivered_at.tzinfo is None:
        return False
    def action():
        state = _read()
        if state.get(key) != expected:
            return False
        state[key] = {**expected, "status":"sent", "at":delivered_at.isoformat(),
                      "claimed_at":expected.get("claimed_at",expected.get("at")),
                      "reconciled_at":datetime.now(timezone.utc).isoformat(),
                      "reconciliation":"verified_history_receipt",
                      "receipt":{k:str(receipt[k]) for k in fields}}
        _write(state)
        return True
    return _locked(action)


def _official_source(key):
    """Only unambiguous official source URLs; never match a channel-only live link."""
    parts=key.split(":")
    if len(parts)!=3: return None
    platform,owner,external=parts
    creators={"hanayohiyori":"하나요 히요리","sakihanehuya":"사키하네 후야",
              "431":"하나요 히요리","382":"사키하네 후야",
              "UCHAr9pWGS30akL4MQCQT4uQ":"하나요 히요리","UC0YQnenKBCu5sGb7H61n6HA":"사키하네 후야"}
    if owner not in creators: return None
    if platform=="x-original" and owner in ("hanayohiyori","sakihanehuya") and external.isdigit():
        return creators[owner],"**"+X_PLATFORM_LABEL+"**",r"https://(?:www\.)?(?:x\.com|twitter\.com)/"+owner+"/status/"+external,r"X 원문 보기"
    if platform=="cafe" and owner in ("431","382") and external.isdigit():
        return creators[owner],"**🟢 NAVER CAFE**",r"https://cafe\.naver\.com/f-e/cafes/29424353/articles/"+external+r"\?menuid="+owner,r"게시글 전체 보기"
    if platform=="youtube" and owner.startswith("UC") and re.fullmatch(r"[A-Za-z0-9_-]{11}",external):
        return creators[owner],"**🔴 YOUTUBE**",r"https://www\.youtube\.com/watch\?v="+re.escape(external),r"영상 보기"
    return None


def _receipt_matches(message, spec, wid, channel):
    if str(message.get("webhook_id"))!=wid or str(message.get("channel_id"))!=channel: return False
    creator,tag,source,button=spec
    def walk(node):
        if isinstance(node,dict):
            yield node
            for value in node.values(): yield from walk(value)
        elif isinstance(node,list):
            for value in node: yield from walk(value)
    nodes=list(walk(message.get("components",[])))
    texts=[n.get("content","") for n in nodes if n.get("type")==10 and isinstance(n.get("content"),str)]
    is_x = tag in tuple("**"+label+"**" for label in X_PLATFORM_LABELS)
    accepted_tags = tuple("**"+label+"**" for label in X_PLATFORM_LABELS) if is_x else (tag,)
    if not any(t.startswith("## "+creator) for t in texts) or not any(t.startswith(accepted_tags) for t in texts): return False
    for t in texts:
        lines = t.split("\n")
        headline = lines[1] if len(lines)>1 and lines[0] in accepted_tags else lines[0]
        if headline.startswith("## ["):
            for url in re.findall(r"\]\((https://[^)\s]+)\)",headline):
                if re.fullmatch(source,url,re.I if is_x else 0): return True
    return any(n.get("type")==2 and n.get("label")==button and re.fullmatch(source,str(n.get("url","")),re.I if is_x else 0) for n in nodes)


_reconcile_checked={}
def reconcile_one(*,get=None,now=None,sleep=None):
    """Bounded read-only Discord lookup for an aged claim. No automatic POST.
    Unknown/missing history is not proof of a failed delivery.
    """
    import time
    import requests
    from discord_message_sync import cafe_webhook_identity
    get=get or requests.get
    sleep=sleep or time.sleep
    now=now or datetime.now(timezone.utc)
    token=os.getenv("DISCORD_BOT_TOKEN","")
    if not token: return False
    state=_locked(_read)
    candidates=[]
    for key,row in state.items():
        if row.get("status") not in ("pending","uncertain") or not _official_source(key): continue
        try: at=datetime.fromisoformat(row.get("claimed_at") or row["at"])
        except (ValueError,KeyError,TypeError): continue
        if at.tzinfo is None or (now-at).total_seconds()<900: continue
        candidates.append((key,row,at))
    for k in list(_reconcile_checked):
        if k not in {x[0] for x in candidates}: _reconcile_checked.pop(k,None)
    eligible=[x for x in candidates if now.timestamp()-_reconcile_checked.get(x[0],0)>=1800]
    if not eligible: return False
    key,row,at=min(eligible,key=lambda x:(_reconcile_checked.get(x[0],0),x[2]))
    _reconcile_checked[key]=now.timestamp()
    try:
        url=os.getenv("DISCORD_WEBHOOK_URL","")
        if key.startswith("youtube:"):
            from youtube_notifier import youtube_thread_webhook_url
            url=youtube_thread_webhook_url()
        identity=cafe_webhook_identity(url)
        if not identity: return False
        wid,base,thread=identity
        def read(url,**kw):
            response=get(url,timeout=8,**kw)
            if response.status_code!=200: raise ValueError("history read unavailable")
            return response.json()
        webhook=read(base)
        channel=thread or str(webhook.get("channel_id",""))
        if str(webhook.get("id"))!=wid or not channel.isdigit(): return False
        def snow(t): return (int(t.timestamp()*1000)-1420070400000)<<22
        upper=snow(at+timedelta(minutes=15));lower=snow(at-timedelta(minutes=5))
        path="https://discord.com/api/v10/channels/"+channel+"/messages"
        rows=read(path,params={"limit":100,"before":str(upper)},headers={"Authorization":"Bot "+token})
        if not isinstance(rows,list) or not all(isinstance(m,dict) and str(m.get("id","")).isdigit() for m in rows): return False
        if len(rows)==100 and min(int(m["id"]) for m in rows)>lower: return False
        own=[m for m in rows if lower<=int(m["id"])<upper and str(m.get("webhook_id"))==wid]
        if len(own)>30: return False
        matches=[]
        spec=_official_source(key)
        for message in own:
            if not message.get("components"):
                message=read(base+"/messages/"+message["id"],params={"thread_id":thread} if thread else {})
                sleep(.7)
            if _receipt_matches(message,spec,wid,channel): matches.append(message)
        if len(matches)!=1: return False
        mid=matches[0]["id"]
        verified=read(base+"/messages/"+mid,params={"thread_id":thread} if thread else {})
        if str(verified.get("id"))!=mid or not _receipt_matches(verified,spec,wid,channel): return False
        delivered=datetime.fromisoformat(verified["timestamp"].replace("Z","+00:00"))
        if delivered.tzinfo is None or not lower<=snow(delivered)<upper: return False
        if reconcile_receipt(key,row,verified,delivered):
            logging.info("DISCORD_EVENT_RECONCILED key=%s",key)
            return True
    except (requests.RequestException,ValueError,TypeError,KeyError,AttributeError,OSError):
        logging.info("DISCORD_EVENT_RECONCILIATION_DEFERRED key=%s",key)
    return False
