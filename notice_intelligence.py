"""Conservative schedule correlation and source health state, with no extra Discord messages."""
import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(os.getenv("BOT_DATA_DIR", "/home/ubuntu/chzzk-bot"))
SCHEDULE_FILE = ROOT / "notice_schedule_state.json"
HEALTH_FILE = ROOT / "source_health_state.json"
ALIASES = {
    "메리": ("메리",), "히요리": ("히요리", "하나요"), "후야": ("후야", "후유", "HUYA"),
    "나나": ("나나",), "시부키": ("시부키", "부키"), "시로": ("시로",),
    "리코": ("리코",), "린": ("린",), "랑이": ("랑이",),
}
COLLAB = re.compile(r"합방|콜라보|컬래버|함께\s*방송|같이\s*방송|[×Xx]\s*합방", re.I)
KST = ZoneInfo("Asia/Seoul")
_STATE_LOCK = threading.RLock()


def participants(title, body, creator=""):
    """Recognize explicit collaborators, not unrelated names in chatter."""
    source = str(title or "") + "\n" + str(body or "")
    result = []
    for line in source.splitlines():
        if not COLLAB.search(line):
            continue
        for canonical, names in ALIASES.items():
            if canonical in result or (creator and canonical == creator):
                continue
            for alias in names:
                pattern = (r"(?<![가-힣A-Za-z])" + re.escape(alias) +
                           r"(?:님)?(?=랑|하고|와|과|님|[\s,·×Xx]|$)")
                if re.search(pattern, line, re.I):
                    result.append(canonical)
                    break
    return result[:4]


def _read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def _event_key(title, body, published):
    """Resolve an explicit event date relative to the *post*, not current time.

    Supports yyyy-mm-dd, mm/dd, mm월dd일, today/tomorrow.
    Refuse conflicting dates and references to a past/cancelled schedule.
    """
    source = str(title or "") + "\n" + str(body or "")
    from discord_v2 import _parse_korean_datetime
    posted = _parse_korean_datetime(published)
    if posted is None:
        return None
    posted_day = posted.date()
    full = set(re.findall(r"(?<!\d)(20\d{2})[./-](\d{1,2})[./-](\d{1,2})(?!\d)", source))
    korean = set(re.findall(r"(?<!\d)(1[0-2]|[1-9])월\s*(3[01]|[12]\d|[1-9])일", source))
    # Full dates must not also be read as short month/day dates.
    without_full = re.sub(r"(?<!\d)20\d{2}[./-]\d{1,2}[./-]\d{1,2}(?!\d)", " ", source)
    numeric = set(re.findall(r"(?<![\d/])(1[0-2]|[1-9])[./-](3[01]|[12]\d|[1-9])(?!\d)", without_full))
    short = korean | numeric
    dates = set()
    try:
        for y, m, d in full:
            dates.add(datetime(int(y), int(m), int(d)).date())
        for m, d in short:
            candidates = [datetime(year, int(m), int(d)).date()
                          for year in (posted.year, posted.year + 1)]
            dates.update(day for day in candidates if 0 <= (day - posted_day).days <= 30)
    except (ValueError, TypeError):
        return None
    if not dates and (full or short):
        return None
    if not dates:
        # Only infer relative dates when the reference is explicit and there
        # are no contradictory absolute calendar dates in the text.
        if re.search(r"모레", source):
            dates.add(posted_day + timedelta(days=2))
        elif re.search(r"내일", source):
            dates.add(posted_day + timedelta(days=1))
        elif re.search(r"오늘|금일|이따(?:가|가요)?", source):
            dates.add(posted_day)
        else:
            # A named weekday is safe only when it matches the publication day.
            weekdays = ("월", "화", "수", "목", "금", "토", "일")
            mentioned = set(re.findall(r"(?<![가-힣])([월화수목금토일])요일", source))
            if mentioned == {weekdays[posted_day.weekday()]}:
                dates.add(posted_day)
    valid = {day for day in dates if 0 <= (day - posted_day).days <= 30}
    return next(iter(valid)).isoformat() if len(valid) == 1 else None


def _clock_result(source):
    """Pick an explicit KST clock. A bare '9시' has unknown AM/PM."""
    source = str(source or "")
    # Do not let old/cancelled values in change announcements override new time.
    lines = [line.strip() for line in source.splitlines() if line.strip()
             and not any(term in line for term in
                         ("변경 전", "기존 시간", "원래 시간", "이전 시간", "예정이었"))]
    clocks = set()
    uncertain = set()
    for line in lines:
        for h, minute in re.findall(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)", line):
            clocks.add(f"{int(h):02d}:{int(minute):02d}")
        for period, hour, minute in re.findall(
                r"(오전|오후|아침|저녁|밤)\s*(1[0-2]|[1-9])시\s*(반|[0-5]?\d분)?", line):
            h = int(hour) % 12 + (12 if period in ("오후", "저녁", "밤") else 0)
            m = 30 if minute == "반" else int(minute[:-1]) if minute else 0
            clocks.add(f"{h:02d}:{m:02d}")
        # Explicit 24-hour notation such as '21시' is unambiguous.
        for hour, minute in re.findall(
                r"(?<!\d)([01]?\d|2[0-3])시\s*(반|[0-5]?\d분)?", line):
            if 13 <= int(hour) <= 23:
                m = 30 if minute == "반" else int(minute[:-1]) if minute else 0
                clocks.add(f"{int(hour):02d}:{m:02d}")
        # Bare Korean clock notation should never silently become 09:00.
        for hour, minute in re.findall(
                r"(?<!\d)(1[0-2]|[1-9])시\s*(반|[0-5]?\d분)?", line):
            m = 30 if minute == "반" else int(minute[:-1]) if minute else 0
            uncertain.add(f"{int(hour)}시" + (f" {m:02d}분" if m else ""))
    if len(clocks) == 1:
        exact = next(iter(clocks))
        # "오후 8시 혹은 9시" is a choice, not a confirmed 20:00.
        numeric_hour = int(exact[:2]) % 12 or 12
        for bare in uncertain:
            matched = re.match(r"(1[0-2]|[1-9])시", bare)
            if matched and int(matched.group(1)) != numeric_hour:
                return None, ""
        return exact, ""
    if len(clocks) > 1:
        return None, ""
    if len(uncertain) == 1:
        return "", next(iter(uncertain)) + " (오전/오후 미확인)"
    return None, ""


def _clock_key(source):
    """Legacy helper: exact normalized clock or None (never a tuple)."""
    clock, _ = _clock_result(source)
    return clock or None


def _event_topic(title, body):
    """Never correlate two broadcasts solely because they share a calendar day."""
    source = str(title or "") + "\n" + str(body or "")
    game = re.findall(r"(?<![가-힣])(?:발헤임|아크\s*레이더스|마인크래프트|롤|리그\s*오브\s*레전드)(?![가-힣])", source, re.I)
    people = participants(title, body)
    topics = sorted(set(x.casefold().replace(" ", "") for x in game))
    if people:
        topics.extend("with:" + x for x in sorted(people))
    return "|".join(topics) or "unspecified"

def _analyze_primary(title, body, published, posted):
    from discord_v2 import _notice_type
    primary_key = _event_key(title, "", published)
    kind = _notice_type(title, body)
    # "휴방이 아닌 9시 방송" is a broadcast announcement, not a break.
    # Classification can be conservative but must not suppress this pattern.
    source = str(title or "") + "\n" + str(body or "")
    if re.search(r"휴방(?:은|이|은요)?\s*(?:아닌|아니고|아닙니다|아니에요)", source) and re.search(r"방송|라이브", source):
        kind = "📺 방송 예고"
    if not kind and re.search(r"방송|생방|라이브|합방", source):
        if not re.search(r"방송\s*(?:종료|없음)|방송\s*안\s*(?:해요|합니다)|지난\s*방송", source):
            kind = "📺 방송 예고"
    if not kind:
        return None
    key = _event_key(title, body, published)
    if kind not in ("🌙 휴방 안내", "🚫 방송 취소 안내"):
        from notice_analyzer import scheduled_day
        key = scheduled_day(title, body, posted, _event_key)
    # A dated title plus a local, undated break is authoritative once other
    # explicit schedule clauses have been separated. Personal dates are not events.
    if primary_key and kind == "🌙 휴방 안내" and re.search(r"휴방|방송을?\s*쉬", body):
        key = primary_key
    if key is None:
        return None
    status = "cancelled" if kind == "🚫 방송 취소 안내" else "break" if kind == "🌙 휴방 안내" else "scheduled"
    clock, time_note = _clock_result(source)
    from notice_time_roles import extract_times
    window = extract_times(source, posted, key == posted.date().isoformat()) if status == "scheduled" and posted else None
    if window:
        clock, end, joint = window
        time_note = "~" + end if end else ""
    # For an explicit same-day announcement posted after noon, "9시" cannot
    # mean 09:00 if that hour already passed. Do not infer otherwise.
    from discord_v2 import _parse_korean_datetime
    posted = _parse_korean_datetime(published)
    if (status == "scheduled" and clock == "" and time_note
            and posted and key == posted.date().isoformat()
            and (re.search(r"오늘|금일|이따", source)
                 or re.search(r"(?<![가-힣])" + ("월화수목금토일"[posted.weekday()]) + r"요일", source))):
        h = re.match(r"(1[0-2]|[1-9])시", time_note)
        if h and int(h.group(1)) < 12 and 12 <= posted.hour < int(h.group(1)) + 12:
            minute_match = re.search(r"\s(\d{2})분", time_note)
            minute = int(minute_match.group(1)) if minute_match else 0
            clock = f"{int(h.group(1)) + 12:02d}:{minute:02d}"
            time_note = ""
    # Colon clocks below 12 are ambiguous unless locally qualified.
    # Unrelated references such as "어제 아침에 방종" are not qualifiers.
    if status == "scheduled" and clock and int(clock[:2]) in range(1, 12):
        hour, minute = map(int, clock.split(":"))
        colon = re.search(r"(?<!\d)0?" + str(hour) + ":" + clock[3:] + r"(?!\d)", source)
        if colon:
            prefix = source[max(0, colon.start()-12):colon.start()]
            qualifier = re.search(r"(오전|오후|아침|저녁|밤|새벽)\s*$", prefix)
            if qualifier:
                if qualifier.group(1) in ("오후", "저녁", "밤"):
                    clock = f"{hour+12:02d}:{minute:02d}"
            elif key == posted.date().isoformat() and re.search(r"오늘|금일|이따|곧|요일", source):
                pm = posted.replace(hour=hour+12, minute=minute, second=0, microsecond=0)
                if posted.hour >= 12 and pm > posted:
                    clock = f"{hour+12:02d}:{minute:02d}"
                else:
                    clock, time_note = "", f"{hour}시 {minute:02d}분 (오전/오후 미확인)"
            else:
                clock, time_note = "", f"{hour}시 {minute:02d}분 (오전/오후 미확인)"
    if clock is None and status == "scheduled":
        # Only explicit dated broadcast notices with no clock at all may be time-TBD.
        if not (primary_key and re.search(r"방송\s*(?:일정|공지|예정)", str(title or ""))
                and not re.search(r"\d{1,2}\s*시|\d{1,2}:\d{2}", source)):
            return None
        clock, time_note = "", "시간 미정"
    if status != "scheduled":
        clock, time_note = "", ""
    topic = _event_topic(title, body)
    from notice_analyzer import content_details, approximate_clock
    if status == "scheduled" and clock and not window and approximate_clock(body):
        time_note = "전후"
    details = content_details(body) if status == "scheduled" else {}
    if window and joint:
        people = participants(title, body)
        label = "합방" if COLLAB.search(source) else "콘텐츠 시작"
        details["content"] = joint + " " + (", ".join(people) + "와 " if people else "") + label
    if status == "scheduled" and re.search(r"짧방|짧은 방송", body):
        details["play_type"] = "짧은 방송"
    return {"date": key, "kind": kind, "status": status, "time": clock or "",
            "time_note": time_note, "topic": topic, **details}


def analyze_schedule(title, body, published, group=None, diagnostics=None):
    """Read-only structured analysis shared by Cafe cards and hub storage."""
    from discord_v2 import _parse_korean_datetime
    from notice_analyzer import analyze_notice, rest_range
    from notice_context import contextual_events, schedule_frames, merge_schedule_frames
    from notice_validator import validate_events
    if diagnostics is not None:
        diagnostics.clear()
        diagnostics.update({"engine":2,"legacy":[],"frame_candidates":[],"conflicting_days":[],"cross_conflicts":[]})
    posted = _parse_korean_datetime(published)
    if not posted:
        if diagnostics is not None: diagnostics["missing_publication"]=True
        return []
    title_interval = rest_range(title, posted)
    primary_title = title if title_interval is None else ""
    analysis = analyze_notice(primary_title, body, posted, _event_key)
    events = []
    if analysis.space_only:
        events.append({"date": posted.date().isoformat(), "kind": "🌙 휴방 안내",
                       "status": "break", "time": "", "time_note": "", "topic": "unspecified"})
        # A Space is a separate platform event, not the time of the CHZZK break.
        from notice_analyzer import space_events
        events.extend(space_events(title, body, posted, _event_key, _clock_result))
        result=validate_events(events, posted)
        if diagnostics is not None: diagnostics["legacy"]=[dict(e) for e in result]
        return result
    context = contextual_events(title, body, posted, _event_key)
    primary = (_analyze_primary(primary_title, analysis.primary_body, published, posted)
               if analysis.primary_body.strip() or (title_interval is None and not analysis.secondary_broadcasts) else None)
    if primary:
        events.append(primary)
    # A dated rest title is stronger than an unrelated future reference.
    title_day = _event_key(title, "", published)
    if title_interval is None and title_day and re.search(r"휴방", title) and not re.search(r"휴방\s*(?:이|은|가)?\s*아니", title):
        events = [e for e in events if e["status"] != "break"]
        events.append({"date": title_day, "status": "break", "kind": "🌙 휴방 안내", "topic": "unspecified", "time": "", "time_note": "", "confidence": "explicit", "evidence": title})
    for day in title_interval or ():
        events.append({"date": day, "kind": "🌙 휴방 안내", "status": "break", "time": "", "time_note": "", "topic": "unspecified", "confidence": "explicit", "evidence": title})
    for day in analysis.secondary_breaks:
        events.append({"date": day, "kind": "🌙 휴방 안내", "status": "break",
                       "time": "", "time_note": "", "topic": "unspecified"})
    for day, line in analysis.secondary_broadcasts:
        event = _analyze_primary(day + " 방송 일정", line, published, posted)
        if event:
            events.append(event)
    from notice_analyzer import space_events
    events.extend(space_events(title, body, posted, _event_key, _clock_result))
    events.extend(context)
    if diagnostics is not None:
        diagnostics["legacy"]=[dict(e) for e in validate_events(events,posted)]
    frames = schedule_frames(title, body, posted, _event_key, group=group)
    events = merge_schedule_frames(events, frames, published, posted, _analyze_primary, diagnostics=diagnostics)
    for event in events:
        event.setdefault("confidence", "rule")
        event.setdefault("evidence", "")
    return validate_events(events, posted)


def record_schedule(group, title, body, published, url, events=None, diagnostics=None):
    """Persist the same analysis used by the Cafe notification."""
    if events is None:
        diagnostics={}
        events = analyze_schedule(title, body, published, group=group, diagnostics=diagnostics)
    with _STATE_LOCK:
        state = _read(SCHEDULE_FILE)
        if not events:
            _record_analysis_evidence(group,title,body,published,url,events,diagnostics,state,state)
            return None
        valid_keys = {str(group) + ":" + event["date"] + ":" + event["topic"] for event in events}
        cleaned = {k: v for k, v in state.items()
                   if not (k.startswith(str(group) + ":") and
                           k not in valid_keys and
                           isinstance(v, dict) and v.get("source") == url)}
        if cleaned != state:
            _save(SCHEDULE_FILE, cleaned)
        results = []
        for event in events:
            result = _record_schedule_state(
                group, event["date"], event["kind"], event["status"], event["time"],
                event["topic"], url, time_note=event["time_note"], published=published,
                content=event.get("content", ""), play_type=event.get("play_type", ""),
                confidence=event.get("confidence", "rule"), evidence=event.get("evidence", ""))
            if result:
                results.append(result)
        _record_analysis_evidence(group,title,body,published,url,events,diagnostics,state,_read(SCHEDULE_FILE))
        return results[0] if results else None


def _record_schedule_state(group, key, kind, status, clock, topic, url, time_note="", published="", content="", play_type="", confidence="rule", evidence=""):
    state = _read(SCHEDULE_FILE)
    identifier = str(group) + ":" + key + ":" + topic
    previous = state.get(identifier) or {}
    from discord_v2 import _parse_korean_datetime
    incoming = _parse_korean_datetime(published)
    previous_post = _parse_korean_datetime(previous.get("published_at"))
    if incoming and previous_post and incoming < previous_post:
        return None
    # An unspecified event cannot safely be associated with an already named event.
    if topic == "unspecified" and any(
            k.startswith(str(group) + ":" + key + ":") and k != identifier and not k.endswith(":x_space")
            for k in state):
        return None
    new = {"status": status, "time": clock or "", "time_note": time_note,
           "source": url, "kind": kind,
           "confidence": confidence, "evidence": evidence, "topic": topic, "platform": "x" if topic == "x_space" else "chzzk", "content": content, "play_type": play_type, "published_at": incoming.isoformat() if incoming else ""}
    if previous and previous.get("source") != url and not (incoming and (not previous_post or incoming > previous_post)) and previous.get("time") != new["time"] and kind not in (
            "🔄 일정 변경 안내", "🚫 방송 취소 안내", "🌙 휴방 안내"):
        return None
    if previous and (previous.get("status"), previous.get("time")) != (status, new["time"]):
        logging.warning("일정 변경 감지: %s 이전=%s 현재=%s 원문=%s",
                        identifier, previous.get("time") or previous.get("status"),
                        new["time"] or status, url)
    if previous == new:
        return previous
    state[identifier] = new
    if len(state) > 300:
        state = dict(sorted(state.items())[-300:])
    _save(SCHEDULE_FILE, state)
    return new


def reconcile_recent_cafe_schedules(now=None):
    """Read recent public Cafe notices only; never send Discord alerts.

    Existing entries can be repaired even when the notifier already marked an
    article as seen. Limit detail requests to avoid affecting live polling.
    """
    from cafe_notifier import BOARDS, article_detail, get_articles
    from discord_v2 import _parse_korean_datetime
    now = (now or datetime.now(KST)).astimezone(KST)
    inserted = 0
    for board in BOARDS:
        try:
            articles = get_articles(board["menu_id"])
        except Exception as exc:
            logging.warning("COMMUNITY_CAFE_SCHEDULE_LIST_FAILURE board=%s error=%s",
                            board["menu_id"], type(exc).__name__)
            continue
        examined = 0
        for article in sorted(articles[:12], key=lambda a: _parse_korean_datetime(a.get("date")) or datetime.min.replace(tzinfo=KST)):
            published = _parse_korean_datetime(article.get("date"))
            if (published is None or published > now + timedelta(minutes=5)
                    or now - published > timedelta(days=7)):
                continue
            # Bound recovery to the latest twelve public posts.
            if examined >= 12:
                break
            examined += 1
            try:
                summary, _ = article_detail(article)
                result = record_schedule(board["group"], article.get("title", ""),
                                         summary, article.get("date"), article.get("url", ""))
                if result is not None:
                    inserted += 1
            except Exception as exc:
                logging.warning("COMMUNITY_CAFE_SCHEDULE_PARSE_FAILURE board=%s error=%s",
                                board["menu_id"], type(exc).__name__)
    logging.info("COMMUNITY_CAFE_SCHEDULE_RECONCILED records=%d", inserted)
    return inserted


def report_source(name, ok, reason=""):
    """Operational diagnostics only; no user-facing Discord notification spam."""
    now = datetime.now(KST).isoformat(timespec="seconds")
    with _STATE_LOCK:
        _report_source_state(name, ok, reason, now)
    from recovery_manager import observe
    service = {'네이버 카페':'cafe','히요리 X':'x_hanayo','후야 X':'x_huya'}.get(name)
    if service:
        observe(service, ok, root=HEALTH_FILE.parent)


def _report_source_state(name, ok, reason, now):
    state = _read(HEALTH_FILE)
    previous = state.get(name, {})
    entry = dict(previous)
    entry["last_check"] = now
    if ok:
        entry["last_success"] = now
        entry["consecutive_failures"] = 0
    else:
        entry["consecutive_failures"] = int(entry.get("consecutive_failures", 0)) + 1
        if entry["consecutive_failures"] in (3, 10, 30):
            logging.warning("수집 상태 경고: %s 실패 %s회 (%s)",
                            name, entry["consecutive_failures"], str(reason)[:120])
    state[name] = entry
    _save(HEALTH_FILE, state)
    # One notification on sustained failure; one when the source recovers.
    previous_failures = int(previous.get("consecutive_failures", 0))
    announce = ok and previous_failures >= 3
    if announce:
        try:
            from resilience import ADMIN_WEBHOOK, send_webhook
            if ADMIN_WEBHOOK.startswith("https://"):
                label = "복구됨" if ok else "연속 수집 실패"
                send_webhook(ADMIN_WEBHOOK, {
                    "username": "어비스봇 상태 알림",
                    "embeds": [{"title": name + " · " + label,
                                "description": ("수집이 다시 정상화되었습니다." if ok else
                                                "3회 연속 수집 실패. RSS 및 네트워크 상태를 확인하세요."),
                                "color": 0x2ECC71 if ok else 0xE67E22}],
                    "allowed_mentions": {"parse": []},
                }, attempts=2)
        except Exception:
            logging.exception("운영자 수집 상태 알림 전송 실패")

if __name__ == "__main__":
    # Run on the bot host: python notice_intelligence.py
    # No webhook tokens or post contents are printed.
    state = _read(HEALTH_FILE)
    for name in ("네이버 카페", "히요리 X", "후야 X"):
        item = state.get(name) or {}
        print(f"{name}: last_success={item.get('last_success', '없음')} "
              f"last_check={item.get('last_check', '없음')} "
              f"failures={item.get('consecutive_failures', 0)}")
