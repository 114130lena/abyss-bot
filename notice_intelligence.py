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
    from notice_time_roles import extract_times, scoped_return_clock
    window = extract_times(source, posted, key == posted.date().isoformat()) if status == "scheduled" and posted else None
    if window:
        clock, end, joint = window
        time_note = "~" + end if end else ""
    # A dated same-day broadcast title and a direct future return promise
    # can resolve a single bare clock locally, even if unrelated past-content
    # remarks make whole-notice time-role extraction unsafe.
    if (status=="scheduled" and clock=="" and time_note
            and primary_key==key==posted.date().isoformat()
            and re.search(r"방송\s*(?:일정|공지|예정)",str(title or ""))):
        resolved=scoped_return_clock(body,posted)
        if resolved:
            clock,time_note=resolved,""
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


_NEGATIVE_ACTION = re.compile(
    r"(방송|생방|라이브|스페이스|스페)(?:은|는|을|이|가|를)?\s*"
    r"(?:취소|안\s*(?:합니|해|하겠|할|함)|하지\s*않|없(?:습니|어|음)|못\s*(?:합니|해|하겠|함))")


def negative_schedule_action(text):
    m = _NEGATIVE_ACTION.search(str(text or ""))
    return ("space" if m.group(1).startswith("스페") else "broadcast") if m else None


def _apply_negative_actions(events, title, body, published, posted):
    # Only remove/replace the explicit date/platform of the negative clause.
    # Never let a negative clause turn a separate positive date into a cancellation.
    from notice_normalizer import clauses
    for line in clauses(str(title or "") + "\n" + str(body or "")):
        kind = negative_schedule_action(line)
        if not kind:
            continue
        day = _event_key(line, "", published) or _event_key(title, "", published)
        if not day:
            continue
        topic = "x_space" if kind == "space" else "unspecified"
        # A generic broadcast-schedule heading must not transform a cancelled
        # Space's clock into a broadcast when the body has no broadcast at all.
        space_only = kind == "space" and not re.search(r"방송|생방|라이브", str(body or ""))
        events = [e for e in events if not (e["date"] == day and
                  ((e.get("topic") == "x_space") == (topic == "x_space")
                   or (space_only and e.get("status") == "scheduled")))]
        events.append({"date": day, "topic": topic, "status": "cancelled",
                       "kind": "🚫 스페이스 취소 안내" if kind == "space" else "🚫 방송 취소 안내",
                       "time": "", "time_note": "", "confidence": "explicit", "evidence": line})
    return events


def analyze_schedule(title, body, published, group=None, diagnostics=None):
    """Read-only structured analysis shared by Cafe cards and hub storage."""
    from discord_v2 import _parse_korean_datetime
    from notice_analyzer import analyze_notice, rest_range, retrospective_only, retrospective_broadcast_clause
    from notice_context import contextual_events, schedule_frames, merge_schedule_frames, scoped_clock_correction
    from notice_validator import validate_events
    if diagnostics is not None:
        diagnostics.clear()
        diagnostics.update({"engine":2,"legacy":[],"frame_candidates":[],"conflicting_days":[],"cross_conflicts":[]})
    posted = _parse_korean_datetime(published)
    if not posted:
        if diagnostics is not None: diagnostics["missing_publication"]=True
        return []
    if retrospective_only(title, body):
        if diagnostics is not None:
            diagnostics["retrospective_only"] = True
        return []
    from notice_normalizer import clauses
    if any(retrospective_broadcast_clause(line) for line in clauses(body)):
        body = "\n".join(line for line in clauses(body) if not retrospective_broadcast_clause(line))
    from notice_analyzer import replacement_space_and_return
    replacement = replacement_space_and_return(title, body, posted, _clock_result)
    if replacement is not None:
        result = validate_events(_apply_negative_actions(replacement,title,body,published,posted), posted)
        if diagnostics is not None:
            diagnostics["legacy"] = [dict(e) for e in result]
        return result
    correction = scoped_clock_correction(title, body, posted, _event_key)
    if correction:
        body = correction["body"]
        if diagnostics is not None:
            diagnostics["clock_correction"] = {k:v for k,v in correction.items() if k != "body"}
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
        result=validate_events(_apply_negative_actions(events,title,body,published,posted), posted)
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
        if (correction and event["date"] == correction["date"]
                and event["status"] == "scheduled" and event["time"] == correction["time"]):
            event["kind"] = "🔄 일정 변경 안내"
            event["confidence"] = "explicit"
            event["evidence"] = correction["evidence"]
        event.setdefault("confidence", "rule")
        event.setdefault("evidence", "")
    return validate_events(_apply_negative_actions(events,title,body,published,posted), posted)


def _midnight_schedule_context(group, title, body, published, url, events, state, *, corpus=None):
    """Corroborate a sleep-boundary 'tomorrow' against an explicit weekly plan.

    Never shift all overnight posts. Only a clockless return announcement with
    a sleep cue, an exclusive verified Cafe plan for today, and no competing
    date/change evidence qualifies. Publication timestamps remain untouched.
    """
    from discord_v2 import _parse_korean_datetime
    from notice_analyzer import weekly_only_days
    from notice_normalizer import clauses
    from urllib.parse import urlsplit
    posted = _parse_korean_datetime(published)
    owner = {"hanayo": "hanayohiyori", "sakihane": "sakihanehuya"}.get(group)
    parsed = urlsplit(str(url or ""))
    if not owner or parsed.hostname != "x.com" or not parsed.path.casefold().startswith("/" + owner + "/status/"):
        return events
    if not posted or posted.hour >= 2 or len(events) != 1:
        return events
    event = events[0]
    today, tomorrow = posted.date().isoformat(), (posted.date() + timedelta(days=1)).isoformat()
    if (event.get("date"), event.get("status"), event.get("topic"), bool(event.get("time"))) != (tomorrow, "scheduled", "unspecified", False):
        return events
    source = str(title or "") + "\n" + str(body or "")
    if (not re.search(r"내일\s*(?:은|는)?\s*(?:방송|생방|라이브)(?:도|을|이)?\s*(?:하는|할)\s*날", source)
            or not re.search(r"잠이\s*안\s*(?:와|오)|아직\s*(?:안\s*잤|못\s*잤)|잠을?\s*못\s*자", source)
            or re.search(r"오늘|금일|모레|다음\s*날|변경|연기|취소|휴방|[월화수목금토일]요일|\d{1,2}\s*(?:월|일)|\d{1,2}[./]\d{1,2}", source)):
        return events
    for key, row in state.items():
        if not isinstance(row, dict) or not key.startswith(str(group) + ":") or key.endswith(":x_space"):
            continue
        if key.startswith(str(group) + ":" + today + ":") and row.get("status") in ("break", "cancelled"):
            return events
        if key.startswith(str(group) + ":" + tomorrow + ":") and row.get("source") != url:
            return events
    evidence = _read(_analysis_path(SCHEDULE_FILE)) if corpus is None else corpus
    prior_rows = [r for r in evidence.get("notices", []) if isinstance(r, dict)
                  and r.get("group") == group
                  and urlsplit(str(r.get("source") or "")).hostname == "cafe.naver.com"]
    for prior in sorted(prior_rows, key=lambda r: str(r.get("published", "")), reverse=True):
        stamp = _parse_korean_datetime(prior.get("published"))
        if not stamp or not timedelta(0) < posted-stamp <= timedelta(days=7) or prior.get("truncated"):
            continue
        for line in clauses(prior.get("body", "")):
            days = weekly_only_days(line, stamp, _event_key)
            if days is None:
                continue
            if today not in days or tomorrow in days:
                return events
            corrected = dict(event, date=today, confidence="contextual",
                             evidence="자정 이후 수면 문맥 · 기존 카페 주간 일정 " + str(prior.get("source", "")))
            return [corrected]
        # A later explicit conflicting schedule supersedes an older weekly plan.
        if any(isinstance(e, dict) and e.get("date") in (today, tomorrow)
               and (e.get("status") in ("break", "cancelled") or e.get("date") == tomorrow)
               for e in prior.get("final", [])):
            return events
    return events


def _notice_revision(group, title, body, published, url):
    import hashlib
    from discord_v2 import _parse_korean_datetime
    stamp = _parse_korean_datetime(published)
    return hashlib.sha256(json.dumps([group, url, stamp.isoformat() if stamp else str(published),
                                     title, body], ensure_ascii=False).encode()).hexdigest()


def _revision_path():
    return SCHEDULE_FILE.with_name("notice_ai_revisions.json")


def _revision_key(group, url):
    return str(group) + "|" + str(url)


def _current_revision(group, url):
    return _read(_revision_path()).get(_revision_key(group, url), {})


def _remember_revision(group, url, digest, events):
    path = _revision_path()
    rows = _read(path)
    previous = rows.get(_revision_key(group, url), {})
    if previous.get("digest") == digest and previous.get("events") == events:
        return
    rows.pop(_revision_key(group, url), None)
    rows[_revision_key(group, url)] = {"digest": digest, "events": events,
                                      "observed": datetime.now(KST).isoformat()}
    cutoff = (datetime.now(KST) - timedelta(days=35)).isoformat()
    rows = {k: v for k, v in rows.items() if v.get("observed", "") >= cutoff}
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_private_evidence(path, rows)


def accepted_notice_events(group, title, body, published, url, events):
    """Only reuse accepted AI facts from the exact current source revision."""
    digest = _notice_revision(group, title, body, published, url)
    with _STATE_LOCK:
        latest = _current_revision(group, url)
        if latest.get("digest") == digest:
            return latest.get("events", events)
        return events


def record_schedule(group, title, body, published, url, events=None, diagnostics=None, ai_revision=None):
    """Persist the same analysis used by the Cafe notification."""
    if events is None:
        diagnostics={}
        events = analyze_schedule(title, body, published, group=group, diagnostics=diagnostics)
    with _STATE_LOCK:
        state = _read(SCHEDULE_FILE)
        diag=diagnostics or {}
        is_cafe = str(url).startswith("https://cafe.naver.com/")
        digest = _notice_revision(group, title, body, published, url) if is_cafe else None
        latest = _current_revision(group, url) if is_cafe else {}
        if ai_revision is not None and (digest != ai_revision or latest.get("digest") != ai_revision):
            return None
        conflict = any(diag.get(k) for k in ("conflicting_days","cross_conflicts","missing_publication","analysis_exception"))
        from notice_analyzer import retrospective_only
        from discord_v2 import _parse_korean_datetime
        if is_cafe and not conflict and _parse_korean_datetime(published) and retrospective_only(title, body):
            if ai_revision is not None:
                return None
            # Remove only records created from this exact post, never a
            # separate source's valid schedule or an ambiguous empty parse.
            cleaned = {k: v for k, v in state.items()
                       if not (k.startswith(str(group) + ":") and isinstance(v, dict)
                               and v.get("source") == url)}
            if cleaned != state:
                _save(SCHEDULE_FILE, cleaned)
            _remember_revision(group, url, digest, [])
            _record_analysis_evidence(group,title,body,published,url,[],diagnostics,state,cleaned)
            return None
        if is_cafe and ai_revision is None and latest.get("digest") == digest and not conflict:
            from notice_validator import validate_events
            from discord_v2 import _parse_korean_datetime
            keys = {(e["date"], e["topic"]) for e in events}
            additions = [e for e in latest.get("events", []) if e.get("confidence") == "ai_verified"
                         and (e["date"], e["topic"]) not in keys]
            merged = validate_events(list(events) + additions, _parse_korean_datetime(published))
            if len(merged) == len(events) + len(additions):
                events = merged
        if not events or conflict:
            # Observe even an unresolved edit so an older in-flight AI result cannot win.
            if is_cafe:
                _remember_revision(group, url, digest, [])
            # A partial parse containing a conflict must not erase a prior
            # valid calendar entry or diverge from the message correction.
            _record_analysis_evidence(group,title,body,published,url,events,diagnostics,state,state)
            return None
        original_events = events
        events = _midnight_schedule_context(group, title, body, published, url, events, state)
        midnight_corrected = events != original_events
        valid_keys = {str(group) + ":" + event["date"] + ":" + event["topic"] for event in events}
        cleaned = {k: v for k, v in state.items()
                   if not (k.startswith(str(group) + ":") and
                           k not in valid_keys and
                           isinstance(v, dict) and v.get("source") == url)}
        if cleaned != state:
            _save(SCHEDULE_FILE, cleaned)
        results = []
        for event in events:
            if midnight_corrected:
                # Keep a previously confirmed same-day schedule, including its
                # original source and clock, rather than replacing it with TBD.
                prior = next((v for k, v in cleaned.items()
                              if k.startswith(str(group) + ":" + event["date"] + ":")
                              and not k.endswith(":x_space") and isinstance(v, dict)
                              and v.get("status") == "scheduled" and v.get("source") != url), None)
                if prior:
                    results.append(prior)
                    continue
            result = _record_schedule_state(
                group, event["date"], event["kind"], event["status"], event["time"],
                event["topic"], url, time_note=event["time_note"], published=published,
                content=event.get("content", ""), play_type=event.get("play_type", ""),
                confidence=event.get("confidence", "rule"), evidence=event.get("evidence", ""))
            if result:
                results.append(result)
                if diag.get("clock_correction") and event.get("kind") == "🔄 일정 변경 안내":
                    try:
                        from notice_ai import _remember_verified
                        _remember_verified(title, body, published, event, source=url, group=group)
                    except Exception:
                        logging.warning("NOTICE_AI_LEARNING_UNAVAILABLE")
        after = _read(SCHEDULE_FILE)
        if is_cafe:
            accepted = [e for e in events if e.get("confidence") != "ai_verified" or (
                after.get(str(group)+":"+e["date"]+":"+e["topic"], {}).get("source") == url
                and after.get(str(group)+":"+e["date"]+":"+e["topic"], {}).get("evidence") == e.get("evidence"))]
            _remember_revision(group, url, digest, accepted)
        _record_analysis_evidence(group,title,body,published,url,events,diagnostics,state,after)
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


def _saved_cafe_notice_body(group, article):
    """Replay the original delivered notice when the public detail API is unavailable.

    Refuse preview-only or truncated records; use the bounded, already-recorded
    source text and publication timestamp, without inventing schedule details.
    """
    from discord_v2 import _parse_korean_datetime
    source = str(article.get("url") or "")
    published = _parse_korean_datetime(article.get("date"))
    if not source.startswith("https://cafe.naver.com/") or published is None:
        return ""
    for row in reversed(_read(_analysis_path(SCHEDULE_FILE)).get("notices", [])):
        if not isinstance(row, dict) or row.get("source") != source or row.get("group") != group or row.get("truncated"):
            continue
        recorded = _parse_korean_datetime(row.get("published"))
        body = str(row.get("body") or "")
        if recorded and abs((published - recorded).total_seconds()) <= 300 and body.strip():
            return body
    return ""


def reconcile_recent_cafe_schedules(now=None):
    """Reanalyze complete recent public Cafe notices; never POST replacement alerts.

    Existing entries can be repaired even when the notifier already marked an
    article as seen. Limit detail requests to avoid affecting live polling.
    """
    from cafe_notifier import BOARDS, article_detail, get_articles
    from discord_v2 import _parse_korean_datetime
    now = (now or datetime.now(KST)).astimezone(KST)
    inserted = 0
    history_cache={}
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
                try:
                    summary, _ = article_detail(article, require_full=True)
                except ValueError:
                    summary = _saved_cafe_notice_body(board["group"], article)
                    if not summary:
                        logging.warning("COMMUNITY_CAFE_SCHEDULE_FULL_TEXT_UNAVAILABLE board=%s article=%s",
                                        board["menu_id"], article.get("id"))
                        continue
                    # An archived copy is not a fresh source revision. Never let
                    # it undo a newer accepted edit when the Cafe detail fails.
                    with _STATE_LOCK:
                        previous = _current_revision(board["group"], article.get("url", ""))
                    if previous and previous.get("digest") != _notice_revision(
                            board["group"], " ".join(str(article.get("title", "")).split())[:300],
                            summary, article.get("date"), article.get("url", "")):
                        logging.info("COMMUNITY_CAFE_STALE_SAVED_TEXT_SKIPPED board=%s article=%s",
                                     board["menu_id"], article.get("id"))
                        continue
                    logging.info("COMMUNITY_CAFE_SCHEDULE_SAVED_TEXT_REPLAY board=%s article=%s",
                                 board["menu_id"], article.get("id"))
                title=" ".join(str(article.get("title","")).split())[:300]
                diag={}
                events=analyze_schedule(title,summary,article.get("date"),group=board["group"],diagnostics=diag)
                result = record_schedule(board["group"],title,summary,article.get("date"),
                                         article.get("url",""),events=events,diagnostics=diag)
                # Retrospective recovery may request an optional, bounded
                # AI check without blocking the existing poll or Discord alert.
                if str(board["menu_id"]) in ("431", "382"):
                    from notice_ai import maybe_enqueue
                    maybe_enqueue(board["group"],title,summary,article.get("date"),
                                  article.get("url",""),events,diag)
                events = accepted_notice_events(board["group"],title,summary,article.get("date"),article.get("url",""),events)
                reconcile_cafe_message(board,article,title,summary,events,diag,history_cache,now)
                if result is not None:
                    inserted += 1
            except Exception as exc:
                logging.warning("COMMUNITY_CAFE_SCHEDULE_PARSE_FAILURE board=%s error=%s",
                                board["menu_id"], type(exc).__name__)
    inserted += reconcile_midnight_x_schedules(now)
    logging.info("COMMUNITY_CAFE_SCHEDULE_RECONCILED records=%d", inserted)
    return inserted


def reconcile_midnight_x_schedules(now=None):
    """Repair already-seen, still-visible X dates from the bounded local corpus."""
    from discord_v2 import _parse_korean_datetime
    now = (now or datetime.now(KST)).astimezone(KST)
    state = _read(SCHEDULE_FILE)
    urls = {v.get("source") for k, v in state.items() if isinstance(v, dict)
            and v.get("status") == "scheduled" and str(v.get("source", "")).startswith("https://x.com/")
            and k.split(":")[1:2] == [(now.date() + timedelta(days=1)).isoformat()]}
    count = 0
    for row in _read(_analysis_path(SCHEDULE_FILE)).get("notices", []):
        if not isinstance(row, dict) or row.get("source") not in urls or row.get("truncated"):
            continue
        stamp = _parse_korean_datetime(row.get("published"))
        if not stamp or stamp.date() != now.date() or stamp.hour >= 2:
            continue
        group, title, body, url = row.get("group"), row.get("title", ""), row.get("body", ""), row["source"]
        diag = {}
        events = analyze_schedule(title, body, stamp.isoformat(), group=group, diagnostics=diag)
        if _midnight_schedule_context(group, title, body, stamp.isoformat(), url, events, state) != events:
            if record_schedule(group, title, body, stamp.isoformat(), url, events=events, diagnostics=diag):
                count += 1
                urls.discard(url)
    return count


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


# Private, bounded corpus of *unreviewed* observations, not training labels.
# Only aggregate counts leave the host. Neither analysis nor publication can
# be altered by a recorded candidate, a manual review label or a live result.
_ANALYSIS_ENGINE=2
_EVIDENCE_LIMIT=240
_HISTORY_LIMIT=480

def _analysis_path(schedule_path):
    return Path(schedule_path).with_name("notice_analysis_evidence.json")

def _event_signature(event):
    return tuple(str(event.get(k,"")) for k in ("date","status","topic","time","time_note"))

def _compact_event(event):
    return {k:str(event.get(k,""))[:360] for k in
            ("date","status","topic","time","time_note","confidence","evidence","kind")}

def _write_private_evidence(path,data):
    import tempfile
    fd,name=tempfile.mkstemp(prefix=".notice-evidence-",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as out:
            json.dump(data,out,ensure_ascii=False,separators=(",",":"))
        os.replace(name,path)
    finally:
        if os.path.exists(name): os.unlink(name)

def _record_analysis_evidence(group,title,body,published,url,events,diagnostics,before,after):
    """Collect a bounded regression corpus, provenance and accepted transitions.
    Called under the schedule lock; must not interrupt notifications or writes.
    """
    if group not in ("hanayo","sakihane"): return
    try:
        import hashlib
        from discord_v2 import _parse_korean_datetime
        posted=_parse_korean_datetime(published)
        now=datetime.now(KST)
        if not posted or posted>now+timedelta(minutes=5) or now-posted>timedelta(days=30): return
        diag=diagnostics if isinstance(diagnostics,dict) else {}
        # Ordinary posts are not parser failures. Store only schedule-bearing
        # notices or explicit diagnostic evidence.
        if not (events or diag.get("conflicting_days") or diag.get("cross_conflicts")
                or re.search(r"방송|생방|라이브|휴방|스페이스|방송\s*취소",str(title)+"\n"+str(body))):
            return
        path=_analysis_path(SCHEDULE_FILE)
        data=_read(path)
        cutoff=(now-timedelta(days=30)).isoformat()
        rows=[r for r in data.get("notices",[]) if isinstance(r,dict) and r.get("published","")>=cutoff]
        history=[r for r in data.get("history",[]) if isinstance(r,dict) and r.get("observed","")>=cutoff]
        digest=hashlib.sha256(json.dumps([_ANALYSIS_ENGINE,group,str(url),posted.isoformat(),str(title),str(body)],ensure_ascii=False).encode()).hexdigest()
        final=[_compact_event(e) for e in events[:30]]
        legacy=[_compact_event(e) for e in diag.get("legacy",[])[:30]]
        frames=[_compact_event(e) for e in diag.get("frame_candidates",[])[:30]]
        overlaps=bool(set(map(_event_signature,legacy)) & set(map(_event_signature,frames)))
        conflict=bool(diag.get("conflicting_days") or diag.get("cross_conflicts"))
        # Compare overlapping scopes only; a legacy-only Space or an
        # additive candidate is not automatically an error.
        if conflict: comparison="conflict"
        elif not diag: comparison="unavailable"
        elif overlaps: comparison="agreement"
        elif legacy and frames: comparison="different_scope"
        elif frames: comparison="frame_only"
        elif legacy: comparison="legacy_only"
        else: comparison="no_candidate"
        previous=next((r for r in rows if r.get("id")==digest),None)
        record={"id":digest,"engine":_ANALYSIS_ENGINE,"group":group,"published":posted.isoformat(),
                "source":str(url)[:500],"title":str(title)[:300],"body":str(body)[:4000],
                "truncated":len(str(body))>4000,"review":"unreviewed",
                "legacy":legacy,"frames":frames,"final":final,"comparison":comparison,
                "tentative":int(diag.get("tentative_count",0)),"negated":int(diag.get("negated_count",0))}
        if previous:
            # Reconciliation runs hourly. Do not multiply identical cases
            # or erase an explicit human review when the source is unchanged.
            record["review"]=previous.get("review","unreviewed")
        prefix=group+":"
        changes=[]
        for key in sorted(set(before)|set(after)):
            if not key.startswith(prefix): continue
            old=before.get(key); new=after.get(key)
            if old==new: continue
            if not isinstance(new,dict) and not isinstance(old,dict): continue
            changes.append({"key":key,"observed":now.isoformat(),
                "before":old,"after":new,"notice":digest})
        if previous==record and not changes: return
        rows=[r for r in rows if r.get("id")!=digest]
        rows.append(record)
        history.extend(changes)
        _write_private_evidence(path,{"version":1,"notices":rows[-_EVIDENCE_LIMIT:],"history":history[-_HISTORY_LIMIT:]})
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):
        logging.warning("NOTICE_ANALYSIS_EVIDENCE_UNAVAILABLE")

def public_analysis_quality(root=ROOT,now=None):
    """Read-only aggregates; never publish original text or source URLs."""
    root=Path(root)
    now=(now or datetime.now(KST)).astimezone(KST)
    path=_analysis_path(root/"notice_schedule_state.json")
    if not path.is_file(): return {"status":"unverified"}
    data=_read(path)
    if data.get("version")!=1: return {"status":"unverified"}
    cutoff=(now-timedelta(days=7)).isoformat()
    rows=[r for r in data.get("notices",[]) if isinstance(r,dict) and cutoff<=r.get("published","")<=now.isoformat()]
    counts={key:sum(r.get("comparison")==key for r in rows)
            for key in ("agreement","conflict","different_scope","frame_only","legacy_only","no_candidate","unavailable")}
    # Separate a definite schedule start from actual API openDate.
    # Approximate times, ranges, first-poll estimates, multiple plans
    # and announcements made after the broadcast began are excluded.
    from discord_v2 import _parse_korean_datetime
    current=_read(root/"notice_schedule_state.json")
    history=[h for h in data.get("history",[]) if isinstance(h,dict)]
    snapshots={}
    for h in history:
        for value in (h.get("before"),h.get("after")):
            if isinstance(value,dict): snapshots.setdefault(h.get("key"),[]).append(value)
    for key,value in current.items():
        if isinstance(value,dict): snapshots.setdefault(key,[]).append(value)
    sessions=_read(root/"community_live_sessions.json").get("sessions",[])
    diffs=[]
    seen=set()
    for session in sessions if isinstance(sessions,list) else []:
        if not isinstance(session,dict) or session.get("start_source")!="api_open_date": continue
        group=session.get("group")
        actual=_parse_korean_datetime(session.get("started"))
        identity=(group,session.get("id"))
        if group not in ("hanayo","sakihane") or not actual or not now-timedelta(days=7)<=actual<=now or identity in seen: continue
        seen.add(identity)
        plans=[]
        for key,values in snapshots.items():
            if not isinstance(key,str) or not key.startswith(group+":"+actual.date().isoformat()+":") or key.endswith(":x_space"): continue
            # Latest announcement before the actual start, including breaks
            # and cancellations: don't choose an older superseded clock.
            prior=[]
            for value in values:
                at=_parse_korean_datetime(value.get("published_at"))
                if at and at<=actual: prior.append((at,value))
            if not prior: continue
            latest=max(t for t,_ in prior)
            options=[v for t,v in prior if t==latest]
            variants={(v.get("status"),v.get("time"),v.get("time_note")) for v in options}
            if len(variants)!=1: continue
            status,clock,note=next(iter(variants))
            if status=="scheduled" and not note and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",str(clock)):
                plans.append(clock)
        if len(plans)!=1: continue
        planned=datetime.fromisoformat(actual.date().isoformat()+"T"+plans[0]).replace(tzinfo=KST)
        diffs.append(round((actual-planned).total_seconds()/60,1))
    return {"status":"observed","window_days":7,"notices":len(rows),
            "with_events":sum(bool(r.get("final")) for r in rows),
            "without_events":sum(not r.get("final") for r in rows),
            "reviewed":sum(r.get("review")=="verified" for r in rows),
            "comparison":counts,"tentative":sum(int(r.get("tentative",0)) for r in rows),
            "changes":sum(cutoff<=h.get("observed","")<=now.isoformat() for h in history),
            "actual_comparison":{"samples":len(diffs),"early":sum(v<-5 for v in diffs),
                                 "within_5min":sum(-5<=v<=5 for v in diffs),
                                 "late":sum(v>5 for v in diffs)}}


def replay_context_explanation(row, actual, corpus):
    """Identify an existing deterministic contextual correction, not ground truth.

    The replay has no complete historical calendar snapshot. Reproduce the
    original weekly-plan/sleep rule using only the archived prior notices and
    require the exact recorded contextual evidence. Do not mark this a raw
    parser match or modify any stored schedule.
    """
    expected = row.get("final")
    if (not isinstance(expected, list) or len(expected) != 1 or len(actual) != 1
            or not isinstance(expected[0], dict)
            or expected[0].get("confidence") != "contextual"
            or not str(expected[0].get("evidence", "")).startswith("자정 이후 수면 문맥 · 기존 카페 주간 일정 ")
            or not isinstance(row.get("source"), str)):
        return False
    corrected = _midnight_schedule_context(
        row["group"], row["title"], row["body"], row["published"], row["source"],
        actual, {}, corpus=corpus)
    return (corrected != actual and len(corrected) == 1
            and _event_signature(corrected[0]) == _event_signature(expected[0])
            and corrected[0].get("evidence") == expected[0].get("evidence"))


def local_replay_quality(root=ROOT, *, limit=24, time_budget=0.5):
    """Re-run bounded stored notices with only the local rules.

    Compare *recorded* facts, not a presumed ground truth. Verified cases
    are counted separately. Never write state, learn, send, or call an AI.
    """
    import time
    path = _analysis_path(Path(root) / "notice_schedule_state.json")
    result = {"status": "unverified", "sampled": 0, "matched": 0,
              "different": 0, "contextual": 0, "review_required": 0, "errors": 0,
              "skipped": 0, "verified_sampled": 0, "verified_matched": 0,
              "truncated_batch": False}
    try:
        if path.is_symlink() or path.stat().st_size > 8 * 1024 * 1024:
            return result
        data = _read(path)
        if data.get("version") != 1 or not isinstance(data.get("notices"), list):
            return result
    except OSError:
        return result
    rows = data["notices"]
    limit = max(1, min(24, int(limit)))
    deadline = time.monotonic() + max(0.0, min(0.5, float(time_budget)))
    result["truncated_batch"] = len(rows) > limit
    for row in reversed(rows[-limit:]):
        if time.monotonic() >= deadline:
            result["truncated_batch"] = True
            break
        if (not isinstance(row, dict) or row.get("group") not in ("hanayo", "sakihane")
                or row.get("truncated") is not False
                or any(not isinstance(row.get(k), str) for k in ("title", "body", "published"))
                or len(row["title"]) >= 300 or len(row["body"]) > 4000
                or not isinstance(row.get("final"), list) or len(row["final"]) > 30
                or any(not isinstance(e, dict) or any(not isinstance(e.get(k), str)
                       for k in ("date", "status", "topic", "time", "time_note"))
                       for e in row["final"])):
            result["skipped"] += 1
            continue
        try:
            diag = {}
            actual = analyze_schedule(row["title"], row["body"], row["published"],
                                      group=row["group"], diagnostics=diag)
            result["sampled"] += 1
            verified = row.get("review") == "verified"
            if verified:
                result["verified_sampled"] += 1
            if (row.get("comparison") == "conflict" or any(diag.get(k) for k in
                ("conflicting_days", "cross_conflicts", "missing_publication", "analysis_exception"))):
                result["review_required"] += 1
                continue
            if sorted(map(_event_signature, actual)) == sorted(map(_event_signature, row["final"])):
                result["matched"] += 1
                if verified:
                    result["verified_matched"] += 1
            elif replay_context_explanation(row, actual, data):
                result["contextual"] += 1
            else:
                result["different"] += 1
        except Exception:
            # Read-only replay must not affect notification or publication.
            result["errors"] += 1
    if result["sampled"] or result["errors"]:
        result["status"] = "observed"
    return result



_CORRECTION_LIMIT=240
def _correction_path(root):
    return Path(root)/"notice_correction_state.json"

_CARD_CORRECTION_LOCK = threading.Lock()


def reconcile_cafe_message(board,article,title,body,events,diagnostics,history_cache,now=None):
    with _CARD_CORRECTION_LOCK:
        group, url = board.get("group"), article.get("url","")
        with _STATE_LOCK:
            latest = _current_revision(group,url)
            if latest and latest.get("digest") != _notice_revision(group,title,body,article.get("date"),url):
                return
            if latest and latest.get("events"):
                events = latest["events"]
        return _reconcile_cafe_message(board,article,title,body,events,diagnostics,history_cache,now)


def _reconcile_cafe_message(board,article,title,body,events,diagnostics,history_cache,now=None):
    """Bounded, content-addressed correction of an already delivered notice."""
    import hashlib
    from discord_event_dedup import get_status,get_receipt,remember_receipt
    from discord_message_sync import cafe_existing_message,cafe_history_receipt
    from cafe_notifier import WEBHOOK_URL
    from discord_v2 import alert
    group=board.get("group")
    menu=str(board.get("menu_id",""))
    aid=str(article.get("id",""))
    source=str(article.get("url",""))
    if group not in ("hanayo","sakihane") or not menu.isdigit() or not aid.isdigit(): return
    if not re.fullmatch(r"https://cafe\.naver\.com/f-e/cafes/\d+/articles/"+aid+r"\?menuid="+menu,source): return
    key="cafe:"+menu+":"+aid
    now=(now or datetime.now(KST)).astimezone(KST)
    path=_correction_path(SCHEDULE_FILE.parent)
    try:
        if get_status(key)!="sent": return
        # Do not turn an unresolved analysis into removal of a previously
        # announced schedule. The evidence engine retains the case for review.
        diag=diagnostics or {}
        from notice_analyzer import retrospective_only
        from discord_v2 import _parse_korean_datetime
        confirmed_non_schedule = (not events and bool(_parse_korean_datetime(article.get("date")))
                                  and retrospective_only(title, body))
        safe=(bool(events) or confirmed_non_schedule) and not (diag.get("conflicting_days") or diag.get("cross_conflicts") or diag.get("missing_publication") or diag.get("analysis_exception"))
        creator="하나요 히요리" if group=="hanayo" else "사키하네 후야"
        target=alert("cafe",creator,title=title,body=body,url=source,
                     date=article.get("date",""),schedule_events=events)
        digest=hashlib.sha256(json.dumps(target["components"],ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        with _STATE_LOCK:
            state=_read(path)
            records=state.get("records",{})
            prior=records.get(key,{})
        if prior.get("digest")==digest:
            if prior.get("status") in ("updated","unchanged","review_required"): return
            # Back off repeated Discord failures; do not hammer inaccessible
            # history or rate-limited endpoints on every scheduled cycle.
            try:
                last=datetime.fromisoformat(prior["checked_at"])
                if now-last<timedelta(hours=6): return
            except (KeyError,ValueError,TypeError): pass
        if not safe:
            status="review_required"
        else:
            receipt=get_receipt(key)
            if not receipt:
                receipt=cafe_history_receipt(WEBHOOK_URL,source,os.getenv("DISCORD_BOT_TOKEN","").strip(),history_cache)
                if receipt and not remember_receipt(key,receipt): receipt=None
            status=cafe_existing_message(receipt,WEBHOOK_URL,source,target) if receipt else "identity_unverified"
        # Store no content, webhook token or message ID in correction stats.
        with _STATE_LOCK:
            state=_read(path)
            records=state.get("records",{})
            records[key]={"digest":digest,"status":status,"checked_at":now.isoformat(),
                          "edits":int(records.get(key,{}).get("edits",0))+int(status=="updated")}
            cutoff=(now-timedelta(days=30)).isoformat()
            records={k:v for k,v in records.items() if v.get("checked_at","")>=cutoff}
            records=dict(sorted(records.items(),key=lambda kv:kv[1]["checked_at"])[-_CORRECTION_LIMIT:])
            _write_private_evidence(path,{"version":1,"records":records})
        logging.info("CAFE_NOTICE_CORRECTION status=%s article=%s",status,aid)
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        logging.warning("CAFE_NOTICE_CORRECTION_UNAVAILABLE")

def public_correction_quality(root=ROOT,now=None):
    now=(now or datetime.now(KST)).astimezone(KST)
    data=_read(_correction_path(root))
    if data.get("version")!=1: return {"status":"unverified"}
    cutoff=(now-timedelta(days=7)).isoformat()
    rows=[v for v in data.get("records",{}).values() if isinstance(v,dict) and cutoff<=v.get("checked_at","")<=now.isoformat()]
    return {"status":"observed","checked":len(rows),
            "updated":sum(v.get("status")=="updated" for v in rows),
            "unchanged":sum(v.get("status")=="unchanged" for v in rows),
            "review_required":sum(v.get("status")=="review_required" for v in rows),
            "unverified":sum(v.get("status") not in ("updated","unchanged","review_required") for v in rows)}



