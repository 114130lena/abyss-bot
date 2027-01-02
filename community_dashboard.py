"""One persistent Discord Components V2 community hub.

Calendar: only validated cafe schedule events. Milestones: explicitly
configured verified dates. Broadcast analytics: sessions observed after this
feature was enabled, not all-time historical totals.

Never edit the banner card or clip card; publish one separate message.
"""
import json
import hashlib
import re
import logging
import os
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from creator_groups import chzzk_group
from resilience import load_json, save_json, _ERROR_IMAGES, _image_kind
from discord_message_sync import update_original

KST = ZoneInfo("Asia/Seoul")
ROOT = Path(os.getenv("BOT_DATA_DIR", "/home/ubuntu/chzzk-bot"))
STATE = ROOT / "community_dashboard_state.json"
SESSIONS = ROOT / "community_live_sessions.json"
MILESTONES = ROOT / "community_milestones.json"
SCHEDULE = ROOT / "notice_schedule_state.json"
LOCK = threading.RLock()
SYNC_LOCK = threading.Lock()
MARKER = "ABYSS · COMMUNITY HUB"
NAMES = {"hanayo": "하나요 히요리", "sakihane": "사키하네 후야"}
# Only enduring personal anniversaries: birthday, debut and 3D debut.
# Ordinary releases and content uploads are activity records, not anniversaries.
# Checked against official STELLIVE profiles and debut announcement.
# Huya debut additionally cross-checked against independent member archives.
VERIFIED_MILESTONES = (
    {"group": "hanayo", "title": "생일", "month_day": "03-31",
     "source": "https://stellive.me/hiyori/"},
    {"group": "hanayo", "title": "데뷔", "date": "2026-10-18",
     "source": "https://stellive.me/news/14633"},
    {"group": "sakihane", "title": "3D 데뷔", "date": "2026-09-18",
     "source": "https://www6.twstalker.com/StelLive_kr"},
    {"group": "sakihane", "title": "생일", "month_day": "07-07",
     "source": "https://stellive.me/huya"},
    {"group": "sakihane", "title": "데뷔", "date": "2025-09-20",
     "source": "https://recal.kr/ko/e/vt/stellive/UC0YQnenKBCu5sGb7H61n6HA"},
)



def _read(path):
    try:
        value = load_json(path, {})
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _when(value):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return moment.astimezone(KST) if moment.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _api_start(value, now):
    """Parse CHZZK live openDate (naive times are KST), never publication time."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        dt = dt.replace(tzinfo=KST) if dt.tzinfo is None else dt.astimezone(KST)
        return dt if now - timedelta(days=2) <= dt <= now else None
    except (ValueError, OverflowError):
        return None


def record_transition(channel_id, previous, current, now=None):
    """Track real API start time and bounded end observation, not fake exact end.

    End time is between last confirmed-live poll and first confirmed-offline
    poll. Suppress sessions after prolonged blind spots; never infer downtime.
    """
    now = (now or datetime.now(KST)).astimezone(KST)
    if not isinstance(current, dict):
        return
    group = chzzk_group(channel_id)
    current_open = current.get("status") == "OPEN"
    if current.get("status") not in ("OPEN", "CLOSE"):
        # Unknown status must not end a confirmed broadcast.
        return
    with LOCK:
        state = _read(SESSIONS)
        sessions = state.get("sessions")
        sessions = sessions if isinstance(sessions, list) else []
        active = state.get("active")
        active = active if isinstance(active, dict) else {}
        key = str(channel_id)
        existing = active.get(key) if isinstance(active.get(key), dict) else None
        current_id = str(current.get("live_id") or current.get("open_date") or "")
        start_at = _api_start(current.get("open_date"), now) if current_open else None
        if current_open:
            if not current_id:
                return
            if existing and str(existing.get("id")) == current_id:
                existing["last_live_seen"] = now.isoformat()
                if start_at and existing.get("source") != "api_open_date":
                    existing["started"] = start_at.isoformat()
                    existing["source"] = "api_open_date"
            else:
                # On restart, use CHZZK's original live opening timestamp.
                # If unavailable, mark first observation as approximate.
                if existing:
                    logging.warning("COMMUNITY_LIVE_SESSION_SWITCH_UNCERTAIN channel=%s", key)
                active[key] = {
                    "id": current_id,
                    "started": (start_at or now).isoformat(),
                    "source": "api_open_date" if start_at else "first_live_poll",
                    "last_live_seen": now.isoformat(),
                }
            target=active[key]
            for field in ("title","category"):
                value=current.get(field)
                if isinstance(value,str) and value.strip():
                    target[field]=" ".join(value.split())[:120]
            # Existing live poll only, one viewer observation per five-minute bucket.
            viewers=current.get("viewers")
            if type(viewers) is int and 0<=viewers<=10**9:
                target=active[key]
                obs=target.get("viewer_observations")
                if not isinstance(obs,dict) or any(type(obs.get(k)) is not int for k in ("count","sum","peak","last_slot")):
                    obs={"count":0,"sum":0,"peak":0,"last_slot":-1}
                slot=int(now.timestamp())//300
                if slot>obs.get("last_slot",-1) and 0<=obs.get("count",0)<600:
                    obs={"count":obs["count"]+1,"sum":obs["sum"]+viewers,
                         "peak":max(obs["peak"],viewers),"last_slot":slot}
                    target["viewer_observations"]=obs
        else:
            if existing:
                active.pop(key, None)
                started = _when(existing.get("started"))
                last_live = _when(existing.get("last_live_seen"))
                # Don't turn a long outage into fictitious streaming time.
                gap = (now - last_live).total_seconds() if last_live else float("inf")
                if (started and last_live and started <= last_live <= now
                        and 0 <= gap <= 300 and (now - started).total_seconds() <= 172800):
                    lower = max(0, int((last_live - started).total_seconds()))
                    upper = max(lower, int((now - started).total_seconds()))
                    if upper > 0 and not any(
                        row.get("id") == existing["id"] and row.get("channel") == key
                        for row in sessions if isinstance(row, dict)
                    ):
                        sessions.append({
                            "id": existing["id"], "channel": key, "group": group,
                            "started": started.isoformat(),
                            "start_source": existing.get("source", "first_live_poll"),
                            "ended_after": last_live.isoformat(),
                            "ended_before": now.isoformat(),
                            "seconds_min": lower,
                            "seconds_max": upper,
                            "seconds": (lower + upper) // 2,
                            "uncertainty_seconds": (upper - lower + 1) // 2,
                        })
                        for field in ("title","category"):
                            if isinstance(existing.get(field),str):
                                sessions[-1][field]=existing[field][:120]
                        obs=existing.get("viewer_observations")
                        if isinstance(obs,dict) and type(obs.get("count")) is int and 0<obs["count"]<=600:
                            sessions[-1]["viewer_observations"]={k:obs[k] for k in ("count","sum","peak")}
                else:
                    logging.warning("COMMUNITY_LIVE_DURATION_UNVERIFIED channel=%s", key)
        cutoff = now - timedelta(days=400)
        state["sessions"] = [
            row for row in sessions if isinstance(row, dict)
            and (_when(row.get("ended_before") or row.get("ended")) or cutoff) >= cutoff
        ][-2500:]
        state["active"] = active
        save_json(SESSIONS, state)


def _events(now):
    rows = []
    for key, data in _read(SCHEDULE).items():
        if not isinstance(data, dict):
            continue
        pieces = str(key).split(":", 2)
        if len(pieces) != 3 or pieces[0] not in NAMES:
            continue
        day = pieces[1]
        clock = str(data.get("time") or "")
        try:
            dt = datetime.fromisoformat(day + "T" + (clock if len(clock) == 5 else "00:00")).replace(tzinfo=KST)
        except ValueError:
            continue
        # Hide calendar dates before today; retain today even when its clock
        # has passed, because an announcement is not proof of broadcast end.
        if not (now.date() <= dt.date() <= (now + timedelta(days=30)).date()):
            continue
        status = data.get("status")
        if status not in ("scheduled", "break", "cancelled", "space"):
            continue
        url = str(data.get("source") or "")
        if not url.startswith("https://"):
            url = ""
        note = str(data.get("time_note") or "").strip()[:60]
        rows.append((dt, pieces[0], status, url, pieces[2], bool(clock), note))
    return sorted(rows, key=lambda x: x[0])[:12]


def _milestones(now):
    """Combine verified built-ins with optional manually validated records."""
    entries = list(VERIFIED_MILESTONES)
    custom = _read(MILESTONES).get("events")
    if isinstance(custom, list):
        entries.extend(item for item in custom if isinstance(item, dict))
    result, seen = [], set()
    for item in entries:
        group = item.get("group")
        title = str(item.get("title") or "").strip()
        if group not in NAMES or not title or (group, title) in seen:
            continue
        source = str(item.get("source") or "")
        if source and not source.startswith("https://"):
            source = ""
        try:
            if item.get("month_day"):
                month, day_value = map(int, str(item["month_day"]).split("-"))
                first_year = None
            else:
                born = datetime.strptime(str(item.get("date") or ""), "%Y-%m-%d").date()
                month, day_value, first_year = born.month, born.day, born.year
            for year in (now.year, now.year + 1, now.year + 2):
                try:
                    next_day = datetime(year, month, day_value).date()
                except ValueError:
                    if (month, day_value) != (2, 29):
                        raise
                    next_day = datetime(year, 2, 28).date()
                if next_day >= now.date():
                    break
            if first_year is not None and next_day.year < first_year:
                continue
        except (ValueError, TypeError):
            continue
        seen.add((group, title))
        years = next_day.year - first_year if first_year else None
        result.append(((next_day - now.date()).days, group, title[:90],
                       next_day.strftime("%m/%d"), years, source))
    return sorted(result)


def _stats(now):
    rows = _read(SESSIONS).get("sessions")
    rows = rows if isinstance(rows, list) else []
    start_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    result = {key: {"count": 0, "seconds": 0, "seconds_min": 0,
                    "seconds_max": 0, "recent": []} for key in NAMES}
    for row in rows:
        if not isinstance(row, dict) or row.get("group") not in result:
            continue
        started = _when(row.get("started"))
        if started is None or not (start_month <= started <= now):
            continue
        bucket = result[row["group"]]
        bucket["count"] += 1
        seconds = max(0, min(int(row.get("seconds") or 0), 172800))
        bucket["seconds"] += seconds
        bucket["seconds_min"] += max(0, int(row.get("seconds_min", seconds)))
        bucket["seconds_max"] += max(0, int(row.get("seconds_max", seconds)))
        bucket["recent"].append(row)
    for bucket in result.values():
        bucket["recent"].sort(key=lambda x: str(x.get("started") or ""), reverse=True)
        bucket["recent"] = bucket["recent"][:3]
    return result


def _clean(value):
    return str(value).replace("\n", " ").replace("]", " ").replace("[", " ")[:90]


def _banner_group(now=None):
    """Alternate one full-width picture each KST calendar day."""
    today = (now or datetime.now(KST)).astimezone(KST).date()
    return "hanayo" if (today - date(2026, 12, 30)).days % 2 == 0 else "sakihane"


def _banner_uploads(now=None):
    """Select one cover daily from the original plus accumulated uploads."""
    now = (now or datetime.now(KST)).astimezone(KST)
    group = _banner_group(now)
    from manual_media import hub_image, hub_override
    base = ROOT / "creator_media"
    day = now.date().isoformat()
    override = hub_override(base, day)
    if override:
        group, _, custom = override
    else:
        custom = hub_image(base, group, day)
    _, filename, mime = _ERROR_IMAGES[group]
    if custom:
        filename, mime = "community_" + group + ".jpg", "image/jpeg"
    raw = (custom or Path(__file__).with_name(filename)).read_bytes()
    if not 0 < len(raw) <= 2_000_000 or _image_kind(raw)[1] != mime:
        raise ValueError("Invalid community banner image")
    return {"files[0]": (filename, raw, mime)}


def render(now=None, *, banner=True, banner_filename=None, banner_group=None):
    now = (now or datetime.now(KST)).astimezone(KST)
    calendar = _events(now)
    schedule_details = _read(SCHEDULE)
    milestones = _milestones(now)
    stats = _stats(now)
    icons = {"hanayo": "🌸", "sakihane": "🐲"}
    def text(content):
        return {"type": 10, "content": content}
    def divider():
        return {"type": 14, "divider": True, "spacing": 1}
    def card(color, *parts):
        return {"type": 17, "accent_color": color, "components": list(parts)}
    def details_for(event):
        dt, group, _, _, topic, _, _ = event
        return schedule_details.get(group + ":" + dt.date().isoformat() + ":" + topic, {})

    def replacement_for(event):
        dt, group, status, url, _, _, _ = event
        if status != "space" or not url:
            return None
        return next((other for other in calendar
                     if other[1] == group and other[0].date() == dt.date()
                     and other[2] == "cancelled" and other[3] == url
                     and details_for(other).get("kind") == "🔄 방송 → 스페이스 변경"), None)

    merged = {replacement_for(event) for event in calendar} - {None}

    def event_line(event):
        dt, group, status, url, topic, precise, note = event
        details = details_for(event)
        icon, status_label = {"scheduled": ("📺", "방송 예정"), "break": ("🌙", "휴방"),
                              "cancelled": ("🚫", "취소"), "space": ("🎙️", "X 스페이스")}[status]
        if status == "cancelled" and topic == "x_space":
            status_label = "X 스페이스 취소"
        if status == "cancelled" and details.get("kind") == "🔄 방송 → 스페이스 변경":
            icon, status_label = "🔄", "방송→스페이스 변경"
        date_label = "**" + dt.strftime("%m/%d") + " (" + "월화수목금토일"[dt.weekday()] + ")**"
        if url:
            date_label = "[" + date_label + "](" + url + ")"
        label = icon + " " + date_label + " · " + status_label
        extra = []
        if replacement_for(event):
            extra.append("기존 방송에서 스페이스로 변경")
        if status not in ("break", "cancelled"):
            if precise:
                clock = dt.strftime("%H:%M")
                if note == "전후":
                    clock += " 전후"
                elif re.fullmatch(r"~[0-2]\d:[0-5]\d", note):
                    clock += note + " KST"
                label += " · **" + clock + "**"
            else:
                ambiguous = re.fullmatch(r"(.+?) \(오전/오후 미확인\)", note)
                if ambiguous:
                    label += " · **" + ambiguous.group(1) + "**"
                    extra.append("오전·오후 미확정")
                else:
                    label += " · " + (note or "시간 미정")
        description = " · ".join(_clean(details.get(key)) for key in ("content", "play_type") if details.get(key))
        if description:
            extra.append(description)
        elif topic not in ("unspecified", "x_space"):
            extra.append(_clean(topic).replace("|", ", "))
        if extra:
            label += "\n-# 　　" + " · ".join(extra)
        return label
    parts = [text("## 커뮤니티 허브\n-# " + MARKER +
                  " · 방송 일정 · 기념일 · 활동 통계\n"
                  "-# 마지막 갱신 <t:" + str(int(now.timestamp())) + ":f> · 정보 변경 시 자동 갱신")]
    for group, name in NAMES.items():
        events = [e for e in calendar if e[1] == group and e not in merged][:6]
        lines = [event_line(event) for event in events]
        parts.extend([divider(), text("### " + name + " · 방송 일정\n" +
                     ("\n".join(lines) if lines else "-# 확인된 향후 일정이 없습니다. (공지 기반)"))])
    anniversary_lines = []
    for group, name in NAMES.items():
        anniversary_lines.append("**" + name + "**")
        entries = [item for item in milestones if item[1] == group][:8]
        if not entries:
            anniversary_lines.append("-# 확인된 기념일이 없습니다.")
        for days, _, title, month_day, years, source in entries:
            label = "· " + _clean(title)
            if years is not None:
                label += " " + str(years) + "주년"
            label += " (" + month_day + ") · **" + ("오늘" if days == 0 else "D-" + str(days)) + "**"
            if source:
                label += " · [출처](" + source + ")"
            anniversary_lines.append("- " + label)
        anniversary_lines.append("")
    parts.extend([divider(), text("### 🎉 기념일 · 주요 기록\n" +
                                  "\n".join(anniversary_lines).strip())])
    statlines = []
    for group, name in NAMES.items():
        data = stats[group]
        mins = data["seconds"] // 60
        statlines.append("- **" + icons[group] + " " + name + "** · " + str(data["count"]) +
                         "회 방송 · 약 " + str(mins // 60) + "시간 " + str(mins % 60) + "분")
    parts.extend([divider(), text("### 📊 방송 활동 통계 · " + now.strftime("%Y년 %m월") + "\n" +
                                  "\n".join(statlines) +
                                  "\n-# 수집된 종료 방송 기준 · 누적 시간은 추정값"
                                  "\n-# 방송 일정은 카페 공지 기준 · 실제 시작 시각과 다를 수 있습니다."
                                  "\n-# 기념일: 검증 자료 · 방송: 치지직 상태 기록")])
    if banner:
        group = banner_group or _banner_group(now)
        parts.insert(0, {"type": 12, "items": [
            {"media": {"url": "attachment://" + (banner_filename or _ERROR_IMAGES[group][1])},
             "description": NAMES[group]}]})
    return {"flags": 32768, "components": [card(0x8391BB, *parts)], "allowed_mentions": {"parse": []}}


def _fingerprint(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    raw = re.sub(r"마지막 갱신 <t:[0-9]+:f>", "마지막 갱신", raw)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def sync_once(now=None, get=None, post=None, patch=None, force=True):
    """Edit only the existing clip card; commit fingerprint after success."""
    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    channel = os.getenv("COMMUNITY_DASHBOARD_CHANNEL_ID", "").strip()
    message_id = os.getenv("COMMUNITY_DASHBOARD_MESSAGE_ID", "").strip()
    if (not token or not channel.isdigit() or not message_id.isdigit()
            or channel != os.getenv("CHZZK_CLIP_CHANNEL_ID", "").strip()
            or message_id != os.getenv("CHZZK_CLIP_MESSAGE_ID", "").strip()
            or os.getenv("CHZZK_CLIP_ENABLED", "0") != "0"):
        return {"status": "not_configured_or_clip_active"}
    now = now or datetime.now(KST)
    with SYNC_LOCK:
        try:
            files = _banner_uploads(now)
        except (OSError, ValueError, SyntaxError):
            logging.warning("COMMUNITY_BANNER_UNAVAILABLE")
            files = {}
        filename = next(iter(files.values()))[0] if files else None
        # A manual cover can feature either creator until midnight. The
        # attachment name identifies the actual group selected by this pass.
        actual_group = next((group for group in NAMES if filename == "community_" + group + ".jpg"), None)
        body = render(now, banner=bool(files), banner_filename=filename, banner_group=actual_group)
        # Re-upload only on a normal content change/periodic refresh, and include
        # a digest of the selected picture so image replacements also trigger a refresh.
        if files:
            body["attachments"] = [{"id": index, "filename": item[0]}
                                   for index, item in enumerate(files.values())]
        digest = _fingerprint(body)
        if files:
            digest = hashlib.sha256((digest + "".join(
                hashlib.sha256(item[1]).hexdigest() for item in files.values()
            )).encode()).hexdigest()
        state = _read(STATE)
        if (not force and state.get("message_id") == message_id
                and state.get("fingerprint") == digest):
            return {"status": "up_to_date", "message_id": message_id}
        status = update_original(channel, message_id, body, token,
                                 get=get or requests.get,
                                 patch=patch or requests.patch, files=files or None)
        if status != "updated":
            return {"status": "update_failed", "reason": status}
        save_json(STATE, {"message_id": message_id, "fingerprint": digest,
                          "updated_at": now.isoformat()})
        return {"status": "updated", "message_id": message_id}


def _reconcile_loop():
    """Slow Cafe recovery must not delay the fast panel worker."""
    while True:
        try:
            from notice_intelligence import reconcile_recent_cafe_schedules
            reconcile_recent_cafe_schedules()
        except Exception:
            logging.exception("COMMUNITY_DASHBOARD_CAFE_RECONCILE_FAILED")
        time.sleep(3600)


def _archive_loop():
    failures = 0
    while True:
        try:
            from resource_guard import guarded_optional
            from archive_store import import_state, refresh_replays
            # Small network/SQLite replay refresh is independent of heavy media indexing.
            from recovery_manager import observe
            ok = refresh_replays()
            observe('archive', ok)
            failures = 0 if ok else failures+1
            try:
                guarded_optional(import_state)
            except Exception:
                logging.exception('ARCHIVE_OPTIONAL_INDEX_FAILED')
        except Exception:
            logging.exception('ARCHIVE_REFRESH_FAILED')
            from recovery_manager import observe
            observe('archive', False)
            failures += 1
        time.sleep(min(900, 30*2**min(failures-1,5)) if failures else 900)


def run_scheduler():
    """Check visible content every five seconds; PATCH only on change."""
    threading.Thread(target=_reconcile_loop, name="community-cafe-recovery",
                     daemon=True).start()
    threading.Thread(target=_archive_loop, name="archive-refresh", daemon=True).start()
    next_full = 0
    while True:
        delay = 5
        try:
            result = sync_once(force=time.monotonic() >= next_full)
            status = result.get("status")
            from recovery_manager import observe
            if status != "up_to_date":
                observe("hub", status == "updated")
            if status == "updated":
                next_full = time.monotonic() + 3600
                logging.info("COMMUNITY_DASHBOARD %s", result)
            elif status != "up_to_date":
                delay = 30
                logging.warning("COMMUNITY_DASHBOARD %s", result)
        except Exception:
            delay = 30
            logging.exception("COMMUNITY_DASHBOARD_FAILED")
            from recovery_manager import observe
            observe("hub", False)
        time.sleep(delay)

