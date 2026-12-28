"""Pure, conservative preprocessing for public Korean broadcast notices.

No I/O or external API. Keep date-specific breaks separate from primary
broadcast text; distinguish a Space-only day from a CHZZK broadcast.
The storage layer owns freshness, conflict resolution and source repair.
"""
import re
from notice_normalizer import clauses as split_clauses, normalize
from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class NoticeAnalysis:
    primary_body: str
    secondary_breaks: tuple
    space_only: bool
    evidence: tuple
    secondary_broadcasts: tuple = ()



# Dates attached to personal obligations explain broadcast duration; they
# are not necessarily dates of a new broadcast.
_PERSONAL_DATE = re.compile(
    r"^[\W_]*(?:(?:그리고|참고로|또한)[,\s]+)?"
    r"(?:내일|모레|다음\s*날|\d{1,2}월\s*\d{1,2}일|\d{1,2}일)"
    r"\s*(?:은|는|에|에는)?\s*"
    r"(?P<reason>.*?(?:일정|약속|병원|출근|등교|회사|미팅|회의|학교|시험|촬영).*?)"
    r"(?:때문에|이라서|라서|있어서|있으니|있어가지고|있기\s*때문에)"
    r"(?P<tail>.*)$")
_DURATION = re.compile(r"짧방|짧은\s*방송|짧게|일찍\s*(?:방종|종료|끝|자)|방송\s*시간을?\s*줄")
_LIVE_WORD = re.compile(r"방송|생방|라이브|합방")
def _has_clock(text):
    from notice_time_roles import CLOCK
    return bool(re.search(CLOCK,text))
def _scope_personal_reason(line, confirmed_primary):
    match = _PERSONAL_DATE.match(line)
    if not match:
        return line
    tail = match.group("tail").strip()
    # An explicit date in the actual announcement wins over the reason.
    if re.search(r"오늘|금일|이따",tail) and _LIVE_WORD.search(tail) and _has_clock(tail):
        return tail
    # Do not erase a real future start time just because it has a reason.
    if confirmed_primary and _DURATION.search(tail) and not _has_clock(tail):
        return tail
    return line


# Bind dates to event-bearing clauses, not to a priority list of words
# found anywhere in the announcement. Date-only headings may carry forward
# to the next event clause; personal appointments may not.
_DATE_TOKEN = re.compile(
    r"(?<![\d가-힣])(?:20\d{2}[./-]\d{1,2}[./-]\d{1,2}|"
    r"\d{1,2}월\s*\d{1,2}일|\d{1,2}[./-]\d{1,2}(?![./\d])|"
    r"\d{1,2}일|오늘|금일|내일|모레|다음\s*날)")
_DATE_HEADING = re.compile(
    r"^[\W_]*(?:오늘|금일|내일|모레|다음\s*날|"
    r"\d{1,2}월\s*\d{1,2}일|\d{1,2}일)\s*(?:은|는|에|에는)?[\W_]*$")
_PERSONAL_WORD = re.compile(r"일정|약속|병원|출근|등교|회사|미팅|회의|학교|시험|촬영|예약|식사|외출")
# A dated broadcast can be the source of an already-created artifact,
# not an announcement of a future broadcast. Require a completed-action
# modifier and exclude any clause containing prospective schedule language.
_PAST_BROADCAST = re.compile(
    r"(?:방송|생방|라이브)(?:에서|중에|때)\s*(?:직접\s*)?"
    r"(?:그린|그렸던|만든|만들었던|했던|보여드린|보여줬던|나왔던|말했던|"
    r"소개한|소개했던|찍은|찍었던|사용한|공개한|부른|불렀던)(?=\s|[.!?]|$)")
_FUTURE_ACTION = re.compile(
    r"휴방|스페(?:이스)?|취소|변경|일정|예정|내일|모레|"
    r"(?:방송|생방|라이브)(?:은|는|을|이|도)?\s*(?:시작|합니다|해요|할|켜|킵|킬|있)|"
    r"찾아\s*올|찾아\s*오|만나(?:요|자|겠)|(?:오전|오후|저녁|새벽)?\s*\d{1,2}시")

def retrospective_broadcast_clause(line):
    match = _PAST_BROADCAST.search(normalize(line))
    if (not match or _FUTURE_ACTION.search(line) or len(_LIVE_WORD.findall(line)) != 1
            or not _DATE_TOKEN.search(line[:match.start()])):
        return False
    # A later date in the same clause can introduce a separate plan.
    return not _DATE_TOKEN.search(line[match.end():])

def retrospective_only(title, body):
    """Positive evidence of a non-schedule post, not merely an empty parse."""
    if re.search(r"방송|생방|라이브|합방|휴방|스페|일정|공지", normalize(title)):
        return False
    lines = split_clauses(body)
    if not any(retrospective_broadcast_clause(line) for line in lines):
        return False
    return all(retrospective_broadcast_clause(line) or not (
        _DATE_TOKEN.search(line) or _LIVE_WORD.search(line) or _FUTURE_ACTION.search(line))
        for line in lines)

def _date_candidates(text, posted, resolve_date):
    days = set()
    for m in _DATE_TOKEN.finditer(text):
        token=m.group()
        if re.fullmatch(r"다음\s*날",token):
            day=(posted.date()+timedelta(days=1)).isoformat()
        elif re.fullmatch(r"\d{1,2}일",token):
            day=next((d.isoformat() for d in
                      (posted.date()+timedelta(days=i) for i in range(31))
                      if d.day==int(token[:-1])),None)
        else:
            day=resolve_date("",token,posted.isoformat())
        if day is None:
            return None
        days.add(day)
    return days

def scheduled_day(title, body, posted, resolve_date):
    title_days=_date_candidates(title,posted,resolve_date)
    if title_days is None or len(title_days)>1:
        return None
    title_day=resolve_date(title,"",posted.isoformat())
    days=set()
    heading=set()
    for line in split_clauses(body):
        if retrospective_broadcast_clause(line):
            continue
        if _DATE_HEADING.fullmatch(line):
            heading=_date_candidates(line,posted,resolve_date)
            if heading is None or len(heading)>1: return None
            continue
        # Explicit announcement / content clauses only. Greetings are fallback
        # evidence, and must not override a dated title or local event.
        if not _LIVE_WORD.search(line):
            if _PERSONAL_WORD.search(line): heading=set()
            continue
        if not _has_clock(line) and (_DURATION.search(line) or
                re.search(r"만나|봐요|바요|보아요|뵈어요|방종|종료",line)):
            continue
        local=_date_candidates(line,posted,resolve_date)
        if local is None or len(local)>1: return None
        days.update(local or heading)
        heading=set()
    if len(days)>1: return None
    if days:
        day=next(iter(days))
        return day if not title_day or title_day==day else None
    if title_day: return title_day
    # Same-day return greeting supports an otherwise undated clock; future
    # personal dates never supply the missing date.
    if re.search(r"오늘|금일|이따",body):
        return posted.date().isoformat()
    return None

# Match an inclusive calendar interval before the existing single-date
# rule can accidentally consume only the final day ("15~17일 휴방").
_REST_RANGE = re.compile(
    r"(?<![\d가-힣])(?:(?P<m1>\d{1,2})월\s*)?(?P<d1>\d{1,2})\s*일?\s*"
    r"(?:[~～〜–—−-]|부터)\s*"
    r"(?:(?P<m2>\d{1,2})월\s*)?(?P<d2>\d{1,2})\s*일\s*"
    r"(?:까지\s*)?(?:은|는|에|에는)?\s*(?:방송(?:은|을)?\s*)?"
    r"(?:휴방|쉬어갑|쉬겠습니다|쉬도록|쉽니다)")
_RANGE_UNCERTAIN = re.compile(
    r"휴방\s*(?:이|은|가)?\s*(?:아니|아닙|아닌|취소|변경)|"
    r"휴방\s*(?:할\s*)?(?:수도|수\s*있|할지|할까)|"
    r"예정\s*미정|미정|아마|어쩌면|가능하면|상황에\s*따라|같(?:아요|습니다)|"
    r"지난|어제|휴방\s*여부")

_REST_LIST = re.compile(
    r"(?<![\d가-힣])(?P<days>\d{1,2}일(?:\s*(?:,|、|및|과|와|이랑|하고)\s*\d{1,2}일|\s+\d{1,2}일){1,6})"
    r"\s*(?:은|는|에|에는)?\s*(?:방송(?:은|을)?\s*)?휴방")

def rest_list(line, posted):
    match = _REST_LIST.search(line)
    if not match:
        return None
    if _RANGE_UNCERTAIN.search(line):
        return ()
    days = []
    for token in re.findall(r"(\d{1,2})일", match["days"]):
        day = next((d for d in (posted.date() + timedelta(days=i) for i in range(31))
                    if d.day == int(token)), None)
        if day is None or day.month != posted.month or (days and day.isoformat() <= days[-1]):
            return ()
        days.append(day.isoformat())
    return tuple(days)

def rest_range(line, posted):
    """None means no range. Empty days means a recognized but unsafe range.
    Unqualified endpoints share a month; rollover requires an explicit month.
    All dates are anchored to the publication date, not the processing clock.
    """
    from datetime import date
    matches=list(_REST_RANGE.finditer(line))
    if not matches:
        return None
    days=[]
    for match in matches:
        # Uncertainty around this clause invalidates the whole range.
        if _RANGE_UNCERTAIN.search(line):
            continue
        try:
            start_day=int(match["d1"])
            end_day=int(match["d2"])
            m1=int(match["m1"]) if match["m1"] else None
            m2=int(match["m2"]) if match["m2"] else None
            candidates=[posted.date()+timedelta(days=i) for i in range(31)]
            start=next((d for d in candidates if d.day==start_day
                        and (m1 is None or d.month==m1)),None)
            if start is None:
                continue
            if m2 is None or m2==start.month:
                end=date(start.year,start.month,end_day)
            else:
                end=next((d for d in candidates if d>=start and d.month==m2
                          and d.day==end_day),None)
            if end is None or not start<=end<=posted.date()+timedelta(days=30):
                continue
            days.extend((start+timedelta(days=i)).isoformat()
                        for i in range((end-start).days+1))
        except (ValueError,OverflowError):
            continue
    return tuple(dict.fromkeys(days))

# A restrictive weekly recap is positive evidence for the named broadcast
# days only. It is not a generic rest rule for every unlisted day.
_WEEKLY_ONLY = re.compile(
    r"^\s*(?:(?:그리고|참고로|또한)[,\s]+)?이번\s*주(?:에는|는|에)?\s*"
    r"(?P<days>(?:오늘|금일|내일|모레|\d{1,2}월\s*\d{1,2}일|\d{1,2}일)"
    r"(?:\s*(?:이랑|하고|랑|및|과|와|,|、)\s*"
    r"(?:오늘|금일|내일|모레|\d{1,2}월\s*\d{1,2}일|\d{1,2}일)){1,6})"
    r"\s*(?:에만\s*)?(?:방송|생방|라이브)\s*밖에\s*없(?:네요|습니다|어요|다|네|군요)?\s*$")

def weekly_only_days(line,posted,resolve_date):
    # A flattened Cafe body may concatenate an emotional aside after a
    # complete declarative sentence without punctuation. Do not absorb a
    # subsequent date, schedule or qualification into the summary.
    parts=re.split(r"\s+(?:으아+|아아+|흑흑|ㅠ+)(?=\s|$)",line,maxsplit=1)
    if len(parts)>1 and (_DATE_TOKEN.search(parts[1]) or
            re.search(r"방송|휴방|취소|변경|아마|가능하면|미정|같아요|같습니다",parts[1])):
        return None
    match=_WEEKLY_ONLY.fullmatch(parts[0])
    if not match: return None
    days=_date_candidates(match["days"],posted,resolve_date)
    if not days: return None
    monday=posted.date()-timedelta(days=posted.weekday())
    valid={(monday+timedelta(days=i)).isoformat() for i in range(7)}
    if not days<=valid or len(days)<2: return None
    return tuple(sorted(days))


def analyze_notice(title, body, posted, resolve_date):
    source = str(title or "") + "\n" + str(body or "")
    space_only = bool(
        re.search(r"방송을?\s*쉬어|방송을?\s*쉽니다", source)
        and re.search(r"오늘.{0,30}(?:스페이스|스페로)", source)
    )
    if space_only:
        return NoticeAnalysis("", (), True, tuple(source.splitlines()))
    primary = resolve_date(title, "", posted.isoformat())
    kept, breaks, evidence, broadcasts = [], [], [], []
    # Cafe bodies may arrive flattened: split sentence boundaries without
    # breaking dates or time expressions, and preserve original line context.
    clauses = split_clauses(body)
    for line in clauses:
        line = line.strip()
        if not line or retrospective_broadcast_clause(line):
            continue
        earlier = "\n".join(kept)
        anchored = primary == posted.date().isoformat() or bool(re.search(r"오늘|금일|이따", earlier))
        confirmed = anchored and bool(_LIVE_WORD.search(earlier)) and _has_clock(earlier)
        line = _scope_personal_reason(line, confirmed)
        # Pure personal obligations do not contribute either dates or clocks.
        # Retain clauses with actual broadcast/return predicates.
        if (_PERSONAL_WORD.search(line) and _DATE_TOKEN.search(line)
                and not _LIVE_WORD.search(line)
                and not re.search(r"찾아\s*올|찾아\s*오|다시\s*올|돌아\s*올|휴방|쉬겠|쉬어|쉽니다|스페",line)):
            continue
        if re.search(r"(?:스페이스|스페로|스페를|스페는|스페\s)", line) and re.search(r"만나|진행|예정|시작|켜|합니다|해요", line):
            continue
        # The recap may contain multiple dates without a new start clock.
        # Scope it independently so it cannot invalidate today's dated title.
        week_days=weekly_only_days(line,posted,resolve_date)
        if week_days is not None:
            for day in week_days:
                if day!=(primary or posted.date().isoformat()):
                    broadcasts.append((day,"방송 예정"))
            evidence.append(line)
            continue
        # Handle the entire date interval before looking for an isolated day.
        listed = rest_list(line, posted)
        if listed is not None:
            breaks.extend(listed)
            evidence.append(line)
            prefix = line[:_REST_LIST.search(line).start()].strip(" ,;")
            if _LIVE_WORD.search(prefix) and _has_clock(prefix):
                kept.append(prefix)
            continue
        interval = rest_range(line, posted)
        if interval is not None:
            breaks.extend(interval)
            evidence.append(line)
            # Keep a separately stated broadcast before the rest clause, even
            # when Cafe flattened the body onto one line.
            prefix = line[:_REST_RANGE.search(line).start()].strip(" ,;")
            if _LIVE_WORD.search(prefix) and _has_clock(prefix):
                kept.append(prefix)
            continue
        # Locate a date directly attached to a break predicate, rather than
        # requiring the date at the start of a sentence. Unrelated dates (e.g.
        # "내일 회사 일정 때문에") must not become dates of the break.
        day = None
        date_token = r"(?:\d{1,2}월\s*\d{1,2}일|\d{1,2}일|오늘|금일|내일|모레|다음\s*날)"
        match = re.search(r"(?<![0-9가-힣])(" + date_token + r")\s*(?:은|는|에|에는)?\s*(?:방송(?:은|을)?\s*)?휴방", line)
        if match:
            token = match.group(1)
            bare = re.fullmatch(r"(\d{1,2})일", token)
            if bare:
                day = next((d.isoformat() for d in
                            (posted.date() + timedelta(days=i) for i in range(31))
                            if d.day == int(bare.group(1))), None)
            elif re.fullmatch(r"다음\s*날", token):
                day = (posted.date() + timedelta(days=1)).isoformat()
            else:
                day = resolve_date("", token, posted.isoformat())
        # Preserve negated breaks, do not invent a second date when unclear.
        if (day and day != (primary or posted.date().isoformat())
                and not re.search(r"휴방\s*(?:이|은|가)?\s*아니", line)):
            breaks.append(day)
            evidence.append(line)
        else:
            dated = re.match(r"\s*(?:(?:그리고|참고로|또한|아울러|아참|아 맞다)[,\s~:]*\s+)*(?:오늘|내일|모레|\d{1,2}월\s*\d{1,2}일|\d{1,2}일)\s*(?:은|는|에)?", line)
            if dated and re.search(r"방송|생방|라이브|합방", line) and not re.search(r"휴방|어제|지난", line):
                candidates = _date_candidates(line, posted, resolve_date)
                if candidates is None or len(candidates)>1:
                    kept.append(line)
                    continue
                day = next(iter(candidates), None)
                if not day:
                    m = re.match(r"\s*(\d{1,2})일", line)
                    if m:
                        day = next((d.isoformat() for d in
                                    (posted.date() + timedelta(days=i) for i in range(31))
                                    if d.day == int(m.group(1))), None)
                if day and day != (primary or posted.date().isoformat()) and not (not primary and re.search(r"변경\s*전|변경\s*후|기존 시간|원래 시간|이전 시간", source)):
                    # Replace relative date with the resolved date to keep parsing scoped.
                    broadcasts.append((day, line[dated.end():]))
                    evidence.append(line)
                    continue
            kept.append(line)
    return NoticeAnalysis("\n".join(kept), tuple(dict.fromkeys(breaks)),
                          False, tuple(evidence), tuple(broadcasts))



def replacement_space_and_return(title, body, posted, resolve_clock):
    """Detect a verified CHZZK-to-Space change and independently dated return.

    Never carry the changed Space clock into a next-day broadcast. Bare
    next-day clocks remain explicitly AM/PM-unknown rather than guessing.
    """
    lines = split_clauses(body)
    changed = next((line for line in lines
        if re.search(r"스페(?:이스)?(?:로)?\s*변경(?:되|됐|하|할|됩)", line)
        and not re.search(r"변경\s*(?:취소|전)|변경(?:하|되)지\s*않", line)), None)
    if changed is None or not re.search(r"방송(?:에서\s*만나|\s*(?:대신|말고|하려|할|못|취소))|생방|라이브", body):
        return None
    weekday = ("월", "화", "수", "목", "금", "토", "일")[posted.weekday()]
    if not (re.search(r"오늘|금일|이따", body)
            or re.search(r"(?<![가-힣])" + weekday + r"요일", str(title or ""))):
        return None
    space_clock, space_note = resolve_clock(changed)
    if space_clock is None or (not space_clock and not space_note):
        return None
    # "11시 스페이스로 변경", posted in the evening, and "이따 스페":
    # today's 11 AM has already passed, while 11 PM is still ahead.
    bare = re.search(r"(?<!\d)(1[0-2]|[1-9])시(?:\s*(?:반|[0-5]?\d분))?\s*스페", changed)
    if (not space_clock and bare and posted.hour >= 12
            and re.search(r"이따.{0,30}스페|스페.{0,30}이따", body)):
        hour = int(bare.group(1))
        if hour < 12 and hour + 12 > posted.hour:
            space_clock, space_note = f"{hour+12:02d}:00", ""
    today = posted.date().isoformat()
    events = [
        {"date": today, "kind": "🔄 방송 → 스페이스 변경",
         "status": "cancelled", "topic": "unspecified",
         "time": "", "time_note": "", "confidence": "explicit",
         "evidence": changed},
        {"date": today, "kind": "🎙️ X 스페이스 안내",
         "status": "space", "topic": "x_space", "platform": "x",
         "time": space_clock or "", "time_note": space_note,
         "confidence": "explicit" if space_clock else "contextual",
         "evidence": changed},
    ]
    for line in lines:
        candidate = re.search(
            r"(?<![가-힣])([월화수목금토일])요일\s*(?:은|는)?\s*"
            r"((?:(?:오전|오후|아침|저녁|밤)\s*)?(?:1[0-2]|[1-9])시"
            r"(?:\s*(?:반|[0-5]?\d분))?\s*(?:부터|에))"
            r".{0,35}(?:바요|봐요|보아요|만나요|방송|생방)", line)
        if not candidate or re.search(r"휴방|취소|안\s*해|못\s*해|미정", line):
            continue
        delta = (("월", "화", "수", "목", "금", "토", "일").index(candidate.group(1))
                 - posted.weekday()) % 7
        if delta < 1:
            continue
        event_clock, event_note = resolve_clock(candidate.group(0))
        if event_clock is None:
            continue
        events.append({
            "date": (posted.date() + timedelta(days=delta)).isoformat(),
            "kind": "📺 방송 예고", "status": "scheduled", "topic": "unspecified",
            "time": event_clock or "", "time_note": event_note or "시간 미정",
            "confidence": "explicit" if event_clock else "contextual",
            "evidence": line,
        })
        break
    return events


def content_details(body):
    """Extract explicitly marked content only, not speculative game names."""
    source = str(body or "")
    result = {}
    match = re.search(r"(?:좀비\s*게임|게임)\s+([가-힣A-Za-z0-9][가-힣A-Za-z0-9 \-]{0,35}?)\s+(?:해보려고|할\s*예정|합니다|할게)", source)
    if match:
        result["content"] = match.group(1).strip()
    if re.search(r"솔플|솔로\s*플레이", source):
        result["play_type"] = "솔로 플레이"
    return result


def space_events(title, body, posted, resolve_date, resolve_clock):
    """Extract explicit X Space plans independently of CHZZK events."""
    events = []
    source = str(title or "") + "\n" + str(body or "")
    for line in re.split(r"[\n!?。]+", source):
        if not re.search(r"스페이스|스페로|스페를|스페는|스페\s", line):
            continue
        if not re.search(r"만나|진행|예정|시작|켜|합니다|해요", line):
            continue
        if re.search(r"어제|지난|종료|취소|안\s*해|하지\s*않", line):
            continue
        day = resolve_date("", line, posted.isoformat())
        if not day:
            continue
        clock, note = resolve_clock(line)
        if clock is None:
            continue
        event = {"date": day, "kind": "🎙️ X 스페이스 안내",
                 "status": "space", "time": clock or "", "time_note": note,
                 "topic": "x_space", "platform": "x"}
        if event not in events:
            events.append(event)
    return events


def approximate_clock(source):
    """Mark uncertainty only when the modifier belongs to a clock expression."""
    return bool(re.search(r"(?:\d{1,2}:\d{2}|\d{1,2}시\s*(?:[0-5]?\d분|반)?)\s*(?:쯤|즈음|전후|정도|경(?:에|부터|\b))", str(source or "")))
