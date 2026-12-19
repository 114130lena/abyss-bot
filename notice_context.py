"""Conservative contextual extraction of rest periods and return intentions."""
import re
from datetime import timedelta
from notice_normalizer import clauses, normalize

REST = re.compile(r"휴방|방송을?\s*쉬|쉬어갑|쉬겠습니다|쉬도록|푹\s*쉬")
RETURN = re.compile(r"찾아\s*오도록\s*하겠|찾아\s*올(?:게|께|거|예정)|찾아\s*오겠|다시\s*(?:돌아|찾아)?\s*올(?:게|께|거|예정)|(?:생방|방송)(?:으로|에서)?\s*만나|(?:다시\s*)?만나요|돌아오겠|돌아올(?:게|께)")
UNCERTAIN = re.compile(r"수\s*있을|수도|가능하면|상황에\s*따라|같아요|같습니다|모르겠|못\s*(?:오|올|찾아)|않을|안\s*(?:올|오)|취소|미정|어쩌면|아마")
DATE = r"(?:\d{1,2}월\s*\d{1,2}일|\d{1,2}일|오늘|금일|내일|모레|다음\s*날)"
def day_for(token, posted, resolve):
    if re.fullmatch(r"다음\s*날", token):
        return (posted.date()+timedelta(days=1)).isoformat()
    m = re.fullmatch(r"(\d{1,2})일", token)
    if m:
        return next((d.isoformat() for d in (posted.date()+timedelta(days=i) for i in range(31)) if d.day == int(m.group(1))), None)
    return resolve("", token, posted.isoformat())

def contextual_events(title, body, posted, resolve):
    """Return contextual events and exact source spans, never infer ordinary greetings."""
    title = normalize(title)
    body = normalize(body)
    source = title + "\n" + body
    if not REST.search(source) or re.search(r"휴방\s*(?:이|은|가)?\s*아니", source):
        return []
    events = []
    for line in clauses(body):
        # Explicit inclusive rest interval, anchored to publication day.
        for m in re.finditer(r"(?<![가-힣0-9])(내일|모레)까지\s*(?:방송을?\s*)?(?:휴방|쉬어|쉬겠|쉬도록|쉽니다)", line):
            if UNCERTAIN.search(line):
                continue
            for offset in range(1, (2 if m.group(1) == "모레" else 1)+1):
                events.append({"date":(posted.date()+timedelta(days=offset)).isoformat(),"status":"break","kind":"🌙 휴방 안내","topic":"unspecified","time":"","time_note":"","confidence":"explicit","evidence":m.group(0)})
        # The date must be directly associated with a return predicate.
        for m in re.finditer(r"(?<![가-힣0-9])("+DATE+r")\s*(?:은|는|에|에는|부터)?\s*", line):
            tail = line[m.end():]
            # Stop at next date, so today's rest cannot absorb tomorrow's return.
            tail = re.split(r"(?<![가-힣0-9])"+DATE, tail, maxsplit=1)[0]
            if not RETURN.search(tail) or REST.search(tail) or UNCERTAIN.search(tail) or re.search(r"스페|카페|병원|회사|개인\s*일정|영상|유튜브|업로드",tail):
                continue
            day = day_for(m.group(1), posted, resolve)
            if day and day > posted.date().isoformat():
                events.append({"date":day,"status":"scheduled","kind":"📺 방송 예고","topic":"unspecified","time":"","time_note":"시간 미정","confidence":"contextual","evidence":line[m.start():m.end()+len(tail)].strip()})
    return events


# Structured clause analysis. Lexical patterns identify evidence, not entire
# schedules. Dates, event intent, modality, and clocks are linked in a frame.
# No state, external API, model, or new deployment dependency.
from dataclasses import dataclass

@dataclass(frozen=True)
class ScheduleFrame:
    days: tuple
    action: str
    certainty: str
    text: str
    predicate: str
    date_source: str
    clocks: tuple
    evidence: str

_WEEK = re.compile(r"(?P<week>이번|다음)\s*주")
_WEEKDAY = re.compile(r"(?<![가-힣])([월화수목금토일])요일")
_START_DATE = re.compile(
    r"^\s*(?:(?:그리고|참고로|또한|아참|아울러)[,\s]+)*"
    r"(?:(?:이번|다음)\s*주\s*)?"
    r"(?P<date>20\d{2}[./-]\d{1,2}[./-]\d{1,2}|\d{1,2}월\s*\d{1,2}일|"
    r"\d{1,2}[./]\d{1,2}|\d{1,2}일|오늘|금일|내일|모레|[월화수목금토일]요일)"
    r"\s*(?:에는|부터|은|는|에)?\s*[:：]?\s*")
# Comma-separated calendar dates are one set if followed by a single
# action, but independent clauses if each contains an action.
_DATE_LIST = re.compile(
    r"^\s*(?:(?:그리고|참고로|또한)[,\s]+)*"
    r"(?P<list>(?:\d{1,2}월\s*)?\d{1,2}일"
    r"(?:\s*(?:,|、|및|과|와)\s*\d{1,2}일){1,15})"
    r"\s*(?:에는|은|는|에)?\s*")
_NEXT_CLAUSE = re.compile(
    r"[,;；]\s*(?=(?:(?:그리고|참고로|또한)\s+)?"
    r"(?:(?:이번|다음)\s*주\s*)?"
    r"(?:\d{1,2}월\s*\d{1,2}일|\d{1,2}일|오늘|금일|내일|모레|[월화수목금토일]요일))")
_BROADCAST_INTENT = re.compile(
    r"(?:방송|생방|라이브)(?:은|는|을|이|도)?\s*"
    r"(?:예정|시작|합니다|해요|할게|할께|하겠습니다|켜|킵|킬|있습니다|있어요|이에요|입니다|시간\s*(?:은|이)?\s*미정)")
_CANCEL_INTENT = re.compile(r"방송(?:을|은|이)?\s*(?:취소|안\s*해|하지\s*않)")
_FRAME_REST = re.compile(r"휴방|방송(?:을|은)?\s*쉬|쉬어갑|쉬겠습니다|쉬도록|쉽니다")
_NEGATED = re.compile(r"휴방\s*(?:이|은|가)?\s*(?:아니|아닙|아닌|취소|변경)|"
                      r"(?:방송|생방|라이브)\s*(?:이|은|가)?\s*(?:아니|아닙|아닌)")
_TENTATIVE = re.compile(r"가급적|가능하면|가능할지|아마|어쩌면|상황에\s*따라|"
                        r"수\s*있(?:을|어요|습니다)|수도|할까|할지|같(?:아요|습니다)|"
                        r"하고\s*싶|해보고\s*싶|예정\s*미정|여부|(?:오늘|내일|모레)\s*또는")
_NON_BROADCAST = re.compile(r"병원|출근|퇴근|등교|회사|약속|예약|회의|촬영|시험|"
                            r"식사|밥|게임\s*출시|출시일|할인|업로드|영상|유튜브|카페")
_PAST = re.compile(r"어제|지난|변경\s*전|원래\s*시간|기존\s*시간|이전\s*시간")

def _week_day(token, posted, week):
    if week not in ("이번","다음"):
        # Unqualified weekdays cannot silently roll into the next week.
        return posted.date().isoformat() if "월화수목금토일"[posted.weekday()] == token[0] else None
    monday=posted.date()-timedelta(days=posted.weekday())
    day=monday+timedelta(days="월화수목금토일".index(token[0])+(7 if week=="다음" else 0))
    return day.isoformat() if 0<=(day-posted.date()).days<=30 else None

def _frame_day(token, posted, resolve, week):
    if _WEEKDAY.fullmatch(token):
        return _week_day(token,posted,week)
    return day_for(token,posted,resolve)

def _list_days(value,posted,resolve):
    from datetime import date
    tokens=list(re.finditer(r"(?:(\d{1,2})월\s*)?(\d{1,2})일",value))
    if not tokens: return ()
    first=day_for(tokens[0].group(),posted,resolve)
    if not first: return ()
    anchor=date.fromisoformat(first)
    try:
        days=tuple(date(anchor.year,anchor.month,int(t[2])) for t in tokens)
    except ValueError:
        return ()
    if any(not 0<=(d-posted.date()).days<=30 for d in days): return ()
    return tuple(dict.fromkeys(d.isoformat() for d in days))

def _frame_action(text, clocks, has_broadcast_context):
    # A content-only plan, appointment or past reference cannot be a broadcast.
    if _PAST.search(text): return "other","excluded","past"
    rest=_FRAME_REST.search(text)
    cancel=_CANCEL_INTENT.search(text)
    live=_BROADCAST_INTENT.search(text)
    from notice_time_roles import START
    # Explicitly identify the action before attaching a clock.
    if rest and _NEGATED.search(text):
        return "break","negated",rest.group()
    if cancel:
        return "cancelled","tentative" if _TENTATIVE.search(text) else "explicit",cancel.group()
    if rest:
        if not re.search(r"휴방|방송",text) and not has_broadcast_context:
            return "other","excluded",rest.group()
        return "break","tentative" if _TENTATIVE.search(text) else "explicit",rest.group()
    if _NON_BROADCAST.search(text):
        return "other","excluded","non_broadcast"
    if re.search(r"스페이스|스페로|스페를|스페는",text):
        return "other","excluded","space"
    if _NEGATED.search(text): return "scheduled","negated","negation"
    if live:
        return "scheduled","tentative" if _TENTATIVE.search(text) else "explicit",live.group()
    if clocks and re.search(r"방송|생방|라이브",text) and not re.search(r"방종|방송\s*(?:전|후)|끝낼|종료",text):
        return "scheduled","tentative" if _TENTATIVE.search(text) else "explicit","broadcast_clock"
    if has_broadcast_context and (RETURN.search(text) or (clocks and START.search(text))):
        return "scheduled","tentative" if _TENTATIVE.search(text) else "contextual","return"
    return "other","excluded","no_action"

def schedule_frames(title,body,posted,resolve,group=None):
    """Extract dated frames, carrying only an explicit date heading forward.
    Keep local uncertainty and personal clauses separate from confirmed events.
    """
    from notice_time_roles import CLOCK
    from notice_normalizer import normalize_creator
    from notice_analyzer import rest_range, _DATE_TOKEN
    context=bool(re.search(r"방송|생방|라이브|휴방|스페이스",normalize(title)))
    week_match=_WEEK.search(normalize(title))
    week=week_match["week"] if week_match else None
    heading=()
    frames=[]
    adjacent=False
    for original in clauses(body):
        # Avoid breaking a list of dates into independent clauses.
        parts=[original] if _DATE_LIST.match(original) else _NEXT_CLAUSE.split(original)
        for line in parts:
            original_line=line.strip()
            line=normalize_creator(original_line,group)
            local_week=_WEEK.search(line)
            use_week=local_week["week"] if local_week else week
            if rest_range(line,posted) is not None:
                heading=()
                adjacent=False
                continue # the established interval parser remains authoritative
            dates=_DATE_LIST.match(line)
            match=_START_DATE.match(line) if not dates else None
            if dates:
                days=_list_days(dates["list"],posted,resolve)
                tail=line[dates.end():]
                source="list"
            elif match:
                day=_frame_day(match["date"],posted,resolve,use_week)
                days=(day,) if day else ()
                tail=line[match.end():]
                source="explicit"
            else:
                days=heading
                tail=line
                source="heading"
            if (dates or match) and not tail.strip():
                heading=days
                adjacent=False
                if local_week: week=use_week
                continue
            # A time-only continuation can refine the immediately preceding
            # explicitly dated, clockless broadcast. Never cross another date,
            # personal activity, rest or cancellation.
            if not days and not (dates or match) and frames and adjacent:
                prev=frames[-1]
                continuation=re.fullmatch(r"(?:방송\s*)?시간(?:은|이|는)?\s*[:：]?\s*"+CLOCK+r"\s*(?:이에요|입니다|예정입니다|에요|쯤|전후)?",line)
                if continuation and prev.action=="scheduled" and prev.certainty=="explicit" and not prev.clocks and len(prev.days)==1:
                    frames[-1]=ScheduleFrame(prev.days,prev.action,prev.certainty,prev.text+"\n"+line,prev.predicate,"continuation",tuple(m.group() for m in re.finditer(CLOCK,line)),prev.evidence+"\n"+original_line)
                    continue
            if not days:
                # An unresolved date must not inherit a previous heading.
                heading=()
                adjacent=False
                continue
            # Do not assign a later clause's action to the first date.
            # The legacy context parser retains cross-date return handling.
            if _DATE_TOKEN.search(tail) or _WEEKDAY.search(tail):
                heading=()
                adjacent=False
                continue
            clocks=tuple(m.group() for m in re.finditer(CLOCK,tail))
            action,certainty,predicate=_frame_action(tail,clocks,context)
            frames.append(ScheduleFrame(days,action,certainty,tail,predicate,source,clocks,original_line))
            adjacent=True
            # A heading is scoped to the immediately following action.
            heading=()
    return frames

def merge_schedule_frames(events,frames,published,posted,analyze_primary,diagnostics=None):
    """Conservative additive reconciliation with the established parser.
    A tentative or negated local event cannot become a confirmed schedule.
    Existing explicit times/content take priority; contradictory claims go
    through the common validator instead of choosing a winner.
    """
    positives=set()
    rejected=set()
    candidates=[]
    for frame in frames:
        if frame.action=="other": continue
        for day in frame.days:
            key=(day,frame.action)
            if frame.certainty in ("negated","tentative"):
                rejected.add(key)
                continue
            # Multiple dates may share a rest state but not one broadcast clock.
            if len(frame.days)>1 and frame.action=="scheduled": continue
            if frame.action=="scheduled":
                if frame.clocks:
                    event=analyze_primary(day+" 방송 일정",frame.text,published,posted)
                    if not event or event["date"]!=day or event["status"]!="scheduled":
                        continue
                else:
                    event={"date":day,"status":"scheduled","kind":"📺 방송 예고",
                           "topic":"unspecified","time":"","time_note":"시간 미정"}
            else:
                event={"date":day,"status":frame.action,
                       "kind":"🌙 휴방 안내" if frame.action=="break" else "🚫 방송 취소 안내",
                       "topic":"unspecified","time":"","time_note":""}
            event["confidence"]=frame.certainty
            event["evidence"]=frame.evidence
            positives.add(key)
            candidates.append(event)
    # Detect two distinct explicitly scoped start times before merging.
    # Preserve an established explicit reschedule, otherwise abstain.
    clocks={}
    for event in candidates:
        if event["status"]=="scheduled" and event.get("time"):
            clocks.setdefault(event["date"],set()).add((event["time"],event.get("time_note","")))
    changed={e["date"] for e in events if e.get("kind")=="🔄 일정 변경 안내" and e.get("time")}
    conflicting={day for day,values in clocks.items()
                 if len({value[0] for value in values})>1 and day not in changed}
    if diagnostics is not None:
        diagnostics["frame_candidates"]=[dict(e) for e in candidates]
        diagnostics["conflicting_days"]=sorted(conflicting)
        diagnostics["tentative_count"]=sum(f.certainty=="tentative" for f in frames)
        diagnostics["negated_count"]=sum(f.certainty=="negated" for f in frames)
    output=[e for e in events if (e["date"],e["status"]) not in rejected-positives
            and not (e["status"]=="scheduled" and e["date"] in conflicting)]
    for event in candidates:
        if event["status"]=="scheduled" and event["date"] in conflicting:
            continue
        same=[e for e in output if e["date"]==event["date"] and e["status"]==event["status"]
              and (e["topic"]=="x_space")== (event["topic"]=="x_space")]
        if same:
            # Preserve the proven legacy interpretation when the scoped parse
            # agrees; fill evidence without overwriting content or time roles.
            for old in same:
                if not old.get("evidence"): old["evidence"]=event["evidence"]
            # Distinct explicit clocks on one date are ambiguous, not separate
            # events. A local date heading cannot overrule existing evidence.
            if event["time"] and any(e.get("time") and e["time"]!=event["time"] for e in same):
                if diagnostics is not None:
                    diagnostics.setdefault("cross_conflicts",[]).append(event["date"])
                # Preserve explicit reschedules only. Otherwise conflicting
                # independent scopes are not safe to publish as a precise time.
                if event["date"] not in changed:
                    output=[e for e in output if not (e["date"]==event["date"] and e["status"]=="scheduled")]
                    conflicting.add(event["date"])
                continue
            if event["time"] and not any(e.get("time") or (e.get("time_note") and e["time_note"]!="시간 미정") for e in same):
                output.extend([event])
            continue
        output.append(event)
    return output



# Clock roles in a confirmed reschedule. The old time is evidence of the
# superseded plan, not an alternative start time.
def scoped_clock_correction(title, body, posted, resolve):
    from notice_time_roles import CLOCK, SEP, _choices, _fmt

    source = normalize(body)
    clocks = list(re.finditer(CLOCK, source))
    # More complex schedules continue through the normal conflict safeguards.
    if len(clocks) != 2 or re.search(CLOCK, normalize(title)):
        return None
    old, new = clocks
    between = source[old.end():new.start()]
    first = SEP.split(between, maxsplit=1)[0]
    if not re.match(
        r"^\s*(?:에\s*)?(?:(?:방송|생방|라이브)\s*)?"
        r"(?:예정(?:이|은|을)?\s*|일정(?:이|은|을)?\s*|시간(?:이|은|을)?\s*)?"
        r"(?:정정|변경|조정|연기)(?:\s*(?:되었|됐|되어|돼|되|했|하였|해서|합니다|해요|되어서))",
        first):
        return None
    old_prefix = SEP.split(source[:old.start()])[-1]
    new_prefix = SEP.split(between)[-1]
    new_suffix = SEP.split(source[new.end():], maxsplit=1)[0]
    new_clause = new_prefix + new.group() + new_suffix
    if not re.match(
        r"^\s*(?:에|부터|으로|로)?\s*(?:방송|생방|라이브)\s*"
        r"(?:에서\s*만나|시작|예정|합니다|해요|할게|할께|하겠습니다|켜|킵|킬|입니다|이에요)",
        new_suffix):
        return None
    if (_TENTATIVE.search(old_prefix + first + new_clause)
            or re.search(r"정정\s*취소|변경\s*취소|(?:정정|변경)(?:되지|하지)\s*않|휴방|취소|스페이스|혹은|또는|방종|종료|미정|아니|아닙",
                         old_prefix + first + new_clause)):
        return None
    # A personal appointment being changed is not a broadcast correction.
    # A reason ("회의로/회의루/회의 때문에") may precede the old clock.
    personal = list(_NON_BROADCAST.finditer(old_prefix))
    if personal and not re.match(r"\s*(?:으?로|루|때문에|땜에|때문이라)\s*$",
                                 old_prefix[personal[-1].end():]):
        return None
    if not re.search(r"방송|생방|라이브", normalize(title) + "\n" + source[:old.end()] + first):
        # A bare clock correction needs prior broadcast context.
        return None
    from notice_analyzer import _DATE_TOKEN
    def scoped_days(text):
        # Resolve all written dates rather than letting a relative-day
        # priority rule silently hide a contradictory date.
        days = set()
        for marker in _DATE_TOKEN.finditer(text):
            day = day_for(marker.group(), posted, resolve)
            if not day:
                return None
            days.add(day)
        week_match = _WEEK.search(text)
        for marker in _WEEKDAY.finditer(text):
            day = _week_day(marker.group(), posted, week_match["week"] if week_match else None)
            if not day:
                return None
            days.add(day)
        if re.search(r"이따", text):
            days.add(posted.date().isoformat())
        return days

    prior = next((line for line in reversed(clauses(source[:old.start()]))
                  if re.search(r"방송|생방|라이브", line)), "")
    scopes = [scoped_days(text) for text in (normalize(title), old_prefix, new_clause, prior)]
    if any(days is None for days in scopes):
        return None
    dates = set().union(*scopes)
    if len(dates) != 1:
        return None
    day = next(iter(dates))
    choices = _choices(new)
    if len(choices) != 1:
        return None
    clock = _fmt(choices[0])
    if day == posted.date().isoformat() and choices[0] < posted.hour * 60 + posted.minute:
        return None
    if choices == _choices(old):
        return None
    return {
        "body": source[:old.start()] + source[old.end():],
        "date": day, "time": clock,
        "superseded_clock": old.group().strip(),
        "evidence": source[old.start():new.end()+len(new_suffix)].strip(),
    }
