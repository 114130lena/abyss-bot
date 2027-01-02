"""Read-only projection of existing public creator records; never exports raw ledger or notice text."""
import argparse
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))
GROUPS = ("hanayo", "sakihane")
CAFE = {"431": "hanayo", "382": "sakihane"}
X = {"hanayohiyori": "hanayo", "sakihanehuya": "sakihane"}
YT = {"UCHAr9pWGS30akL4MQCQT4uQ": "hanayo", "UC0YQnenKBCu5sGb7H61n6HA": "sakihane"}


def read(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def cafe_url(value):
    return value if isinstance(value, str) and re.fullmatch(
        r"https://cafe\.naver\.com/f-e/cafes/29424353/articles/\d+(?:\?menuid=(?:431|382))?", value) else None


def schedule_url(value, group):
    url = cafe_url(value)
    if url:
        menu = re.search(r"\?menuid=(\d+)$", url)
        return url if not menu or CAFE.get(menu.group(1)) == group else None
    if isinstance(value, str):
        match = re.fullmatch(r"https://x\.com/([A-Za-z0-9_]+)/status/(\d{1,25})", value)
        if match and X.get(match.group(1).lower()) == group:
            return value
    return None


def project_schedule(root, now):
    """Read the same current schedule state as the Discord hub, with public fields only."""
    today = datetime.fromtimestamp(now, KST).date()
    revision = None
    try:
        with (root / "notice_schedule_state.json").open(encoding="utf-8") as stream:
            schedule = json.load(stream)
            revision = os.fstat(stream.fileno()).st_mtime_ns // 1_000_000
        if not isinstance(schedule,dict): schedule=None; revision=None
    except (OSError,ValueError): schedule=None
    events = {key: [] for key in GROUPS}
    for key, row in (schedule or {}).items():
        if not isinstance(row, dict):
            continue
        parts = key.split(":", 2)
        if len(parts) != 3 or parts[0] not in GROUPS:
            continue
        group, day, topic = parts
        try:
            date = datetime.strptime(day, "%Y-%m-%d").date()
        except ValueError:
            continue
        status = row.get("status")
        url = schedule_url(row.get("source"), group)
        if not today <= date <= today + timedelta(days=30) or status not in ("scheduled", "break", "cancelled", "space") or not url:
            continue
        clock = row.get("time")
        valid_time = isinstance(clock, str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock)
        note = row.get("time_note")
        # Only public event metadata, never stored notice body/evidence/receipt.
        events[group].append({"date": day, "status": status, "time": clock if valid_time else None,
                              "time_note": note[:60] if isinstance(note, str) and not valid_time else "",
                              "topic": "x_space" if topic == "x_space" else "broadcast",
                              "url": url, "changed_to_space": status == "cancelled" and row.get("kind") == "🔄 방송 → 스페이스 변경"})
    for group in GROUPS:
        events[group] = sorted(events[group], key=lambda row: (row["date"], row["time"] or "", row["status"]))[:12]
    return {"version": 1, "checked_at": now, "schedule_available": schedule is not None, "schedule_revision_at":revision, "schedule": events}


def moment(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return int(stamp.timestamp()) if stamp.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def broadcast_activity(root, now):
    """Only observed completed sessions and explicitly recorded schedules; no inferred rest days."""
    state = read(root / "community_live_sessions.json")
    schedule = read(root / "notice_schedule_state.json")
    cutoff = day_of(now - 120 * 86400)
    end = day_of(now + 30 * 86400)
    sessions, notices, seen = [], [], set()
    for row in ((state or {}).get("sessions") or []) if isinstance((state or {}).get("sessions"),list) else []:
        if not isinstance(row, dict) or row.get("group") not in GROUPS:
            continue
        start, lower, upper = (moment(row.get(k)) for k in ("started", "ended_after", "ended_before"))
        if not all(type(x) is int for x in (start, lower, upper)) or not start <= lower <= upper <= now or upper-lower > 300 or upper-start > 172800:
            continue
        day = day_of(start)
        if not cutoff <= day <= end:
            continue
        key = (row["group"], str(row.get("id") or ""), start)
        if key in seen:
            continue
        seen.add(key)
        sessions.append({"group":row["group"], "date":day, "started":start,
                         "ended_after":lower, "ended_before":upper,
                         "seconds_min":lower-start, "seconds_max":upper-start,
                         "start_exact":row.get("start_source")=="api_open_date"})
        for field in ("title","category"):
            value=row.get(field)
            if isinstance(value,str):
                sessions[-1][field]=" ".join(re.sub(r"https?://\S+","",value).split())[:120]
        obs=row.get("viewer_observations")
        if isinstance(obs,dict) and all(type(obs.get(k)) is int for k in ("count","sum","peak")) and 0<obs["count"]<=600 and 0<=obs["peak"]<=10**9 and obs["peak"]<=obs["sum"]<=obs["peak"]*obs["count"]:
            sessions[-1]["viewers"]={"count":obs["count"],"avg":round(obs["sum"]/obs["count"]),"peak":obs["peak"]}
    for key, row in (schedule or {}).items():
        if not isinstance(row, dict): continue
        parts=key.split(":",2)
        if len(parts)!=3 or parts[0] not in GROUPS: continue
        group, day, topic=parts
        try: datetime.strptime(day,"%Y-%m-%d")
        except ValueError: continue
        status=row.get("status"); url=schedule_url(row.get("source"),group)
        if not cutoff<=day<=end or status not in ("scheduled","break","cancelled","space") or not url: continue
        clock=row.get("time")
        notices.append({"group":group,"date":day,"status":status,"topic":"x_space" if topic=="x_space" else "broadcast",
                        "time":clock if isinstance(clock,str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",clock) else None,"url":url})
    return {"sessions_available":state is not None and isinstance(state.get("sessions"),list),
            "schedule_available":schedule is not None,"window_start":cutoff,"window_end":end,
            "sessions":sorted(sessions,key=lambda x:x["started"])[:2500],"notices":sorted(notices,key=lambda x:(x["date"],x["group"]))[:1000]}


def delivery_records(ledger, now):
    """Bounded public projection: no Discord message identifiers or private content."""
    owners={**CAFE,**X,**YT,"hanayo":"hanayo","sakihane":"sakihane","49d2c3cf8f0b2843d934ec15e82bb54c":"hanayo","36ddb9bb4f17593b60f1b63cec86611d":"sakihane"}
    allowed={"cafe","youtube","chzzk-live","chzzk-replay","x-original","x-repost","x-space"}
    rows=[]
    for key, row in (ledger or {}).items():
        if not isinstance(row,dict) or not isinstance(key,str):continue
        parts=key.split(":",2)
        if len(parts)!=3:continue
        platform, owner, external=parts
        group=owners.get(owner.lower()) or owners.get(owner)
        if platform not in allowed or group not in GROUPS:continue
        at=moment(row.get("at")); claim=moment(row.get("claimed_at")) or at
        if not isinstance(at,int) or not 0<=now-at<=30*86400:continue
        status=row.get("status")
        if status not in ("sent","pending","uncertain"):continue
        url=None
        if platform=="cafe" and owner in CAFE and re.fullmatch(r"\d{1,20}",external):
            url=f"https://cafe.naver.com/f-e/cafes/29424353/articles/{external}?menuid={owner}"
        elif platform=="x-original" and owner.lower() in X and re.fullmatch(r"\d{1,25}",external):
            url=f"https://x.com/{owner.lower()}/status/{external}"
        elif platform=="youtube" and owner in YT and re.fullmatch(r"[A-Za-z0-9_-]{11}",external):
            url=f"https://www.youtube.com/watch?v={external}"
        elif platform=="chzzk-replay" and re.fullmatch(r"\d{1,20}",external):
            url=f"https://chzzk.naver.com/video/{external}"
        title=row.get("public_title")
        title=" ".join(re.sub(r"https?://\S+","",title).split())[:120] if url and isinstance(title,str) else ""
        media=row.get("media_check")
        if not isinstance(media,dict) or type(media.get("expected")) is not int or not 0<=media["expected"]<=10 or (media.get("received") is not None and (type(media["received"]) is not int or not 0<=media["received"]<=10)):
            media=None
        else:
            media={"expected":media["expected"],"received":media.get("received"),"source_complete":media.get("source_complete") is True}
        rows.append({"group":group,"platform":platform,"at":at,"claimed_at":claim if claim<=at else None,"status":status,
                     "title":title,"url":url,"receipt":status=="sent" and isinstance(row.get("receipt"),dict) and all(isinstance(row["receipt"].get(k),str) and row["receipt"][k].isdigit() for k in ("id","channel_id","webhook_id")),"media":media})
    rows.sort(key=lambda r:r["at"],reverse=True)
    return {"available":ledger is not None,"rows":rows[:120],"count":len(rows)}


def project(root, now):
    result = project_schedule(root, now)
    ledger = read(root / "discord_event_delivery_ledger.json")
    activity = {key: {} for key in GROUPS}
    for key, row in (ledger or {}).items():
        if not isinstance(row, dict) or row.get("status") != "sent":
            continue
        parts = key.split(":", 2)
        if len(parts) != 3:
            continue
        platform, owner, id_ = parts
        group = None
        if platform == "cafe" and owner in CAFE and re.fullmatch(r"\d{1,20}", id_):
            group, url = CAFE[owner], f"https://cafe.naver.com/f-e/cafes/29424353/articles/{id_}?menuid={owner}"
        elif platform == "x-original" and owner in X and re.fullmatch(r"\d{1,25}", id_):
            group, url = X[owner], f"https://x.com/{owner}/status/{id_}"
        elif platform == "youtube" and owner in YT and re.fullmatch(r"[A-Za-z0-9_-]{11}", id_):
            group, url = YT[owner], f"https://www.youtube.com/watch?v={id_}"
        if not group:
            continue
        try:
            at = int(datetime.fromisoformat(row["at"]).timestamp())
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not 0 <= now - at <= 30 * 86400:
            continue
        current = activity[group].get(platform)
        if not current or at > current["at"]:
            activity[group][platform] = {"at": at, "url": url}
            # Only the explicit, bounded public headline attached to a sent event.
            # Never read private notice evidence, receipts or full message bodies.
            title = row.get("public_title")
            if isinstance(title, str) and title.strip():
                activity[group][platform]["title"] = " ".join(re.sub(r"https?://\S+", "", title).split())[:120]
    return {**result, "activity_available": ledger is not None, "activity": activity,
            "broadcast_activity":broadcast_activity(root,now), "delivery_records":delivery_records(ledger,now)}


def count(value):
    return value if type(value) is int and 0 < value <= 10**10 else None


def day_of(timestamp):
    try:
        return datetime.fromtimestamp(timestamp, KST).date().isoformat() if type(timestamp) is int else None
    except (ValueError, OverflowError, OSError):
        return None


def history(previous, creators, subscribers, kurve, now):
    today = day_of(now)
    cutoff = day_of(now - 31 * 86400)
    viewer_cutoff = day_of(now - 364 * 86400)
    output = {"version": 1, "checked_at": now, "creators": {}}
    for group in GROUPS:
        prior = previous.get("creators", {}).get(group, {})
        days = {}
        for day, row in prior.items():
            if not isinstance(day, str) or not viewer_cutoff <= day <= today or not isinstance(row, dict):
                continue
            if day >= cutoff:
                days[day] = dict(row)
            elif count(row.get("average_7d")) is not None:
                # Only viewer observations live for one year; subscriber and follower history
                # keep existing retention, no invented historical observations.
                days[day] = {"average_7d": row["average_7d"]}
        def put(day, field, value):
            if day and cutoff <= day <= today and count(value) is not None:
                days.setdefault(day, {})[field] = value
        row = creators.get("creators", {}).get(group, {})
        put(day_of(row.get("followers_at")), "followers", row.get("followers"))
        sub = subscribers.get("creators", {}).get(group, {})
        source_day = sub.get("source_date")
        if isinstance(source_day, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", source_day):
            put(source_day, "subscribers", sub.get("count"))
        p = kurve.get("periods", {}).get("7d", {})
        if kurve.get("status", {}).get("7d") == "ok":
            put(day_of(p.get("checked_at")), "average_7d", p.get("creators", {}).get(group, {}).get("average_estimate"))
        output["creators"][group] = days
    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("/home/ubuntu/chzzk-bot"))
    parser.add_argument("--history", type=Path)
    args = parser.parse_args()
    now = int(time.time())
    if args.history:
        path = args.history
        updated = history(read(path) or {}, read(Path("creator-metrics.json")) or {},
                          read(Path("subscriber-metrics.json")) or {}, read(Path("kurve-metrics.json")) or {}, now)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(updated, ensure_ascii=False) + "\n")
        temp.replace(path)
    else:
        print(json.dumps(project(args.root, now), ensure_ascii=False))


if __name__ == "__main__":
    main()
