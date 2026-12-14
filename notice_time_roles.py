"""Contextual Korean schedule time extraction; no network or paid model."""
import re
from notice_normalizer import normalize

CLOCK = r"(?:(오전|오후|아침|저녁|밤|새벽)\s*)?(?<!\d)([01]?\d|2[0-3])(?:시\s*(반|[0-5]?\d분)?|:([0-5]\d))(?!\d)"
RANGE = r"\s*(?:[~～〜–-]|에서|부터)\s*"
START = re.compile(r"방송\s*(?:시작|켜|킬|킵|열|오픈)|(?:생방|라이브)\s*(?:시작|켜)|올[께게]|오겠|찾아올|찾아뵙|켜(?:요|고|겠|겠습니다|겠습니다)|킬[께게]|방송(?:할|합니다|해요)")
CONTENT = re.compile(r"합방|콜라보|컬래버|(?:콘텐츠|컨텐츠|게임|대회|이벤트)\s*(?:시작|진행)")
NEGATIVE = re.compile(r"취소|휴방|변경\s*전|기존 시간|원래 시간|혹은|또는|아마|가능하면|못\s*올|미정|어제|지난")
SEP = re.compile(r"[!?！。;\n]+|(?<!\d)\.(?=\s|$)")
def _choices(match):
    period,h,k,m = match.groups()
    h=int(h)
    minute=30 if k=="반" else int(k[:-1]) if k else int(m or 0)
    if period:
        if h>12 or h==0: return []
        return [(h%12+(12 if period in ("오후","저녁","밤") else 0))*60+minute]
    if h==0 or h>=13: return [h*60+minute]
    return [(h%12)*60+minute,(h%12+12)*60+minute]
def _fmt(value):
    return f"{value//60:02d}:{value%60:02d}"
def _role(before,after):
    # Nearest predicate wins; a trailing predicate is more reliable than
    # a previous sentence's subject. Do not classify ordinary meal times.
    # A meal in the next sentence is not the predicate of this clock.
    local_after=SEP.split(after,maxsplit=1)[0]
    if re.search(r"^\s*(?:에|쯤|부터)?\s*(?:밥|식사|병원|출근|퇴근|약속)",local_after): return ""
    candidates=[]
    for kind,pat in (("start",START),("content",CONTENT)):
        a=pat.search(after[:28])
        if a: candidates.append((a.start(),kind))
        b=list(pat.finditer(before[-24:]))
        if b: candidates.append((24-len(before[-24:])+len(before[-24:])-b[-1].end()+4,kind))
    return min(candidates)[1] if candidates else ""
def extract_times(source,posted=None,same_day=False):
    source=normalize(source)
    if NEGATIVE.search(source): return None
    matches=list(re.finditer(CLOCK,source))
    tokens=[]
    i=0
    while i<len(matches):
        a=matches[i]; b=None
        if i+1<len(matches) and re.fullmatch(RANGE,source[a.end():matches[i+1].start()]):
            b=matches[i+1]; i+=1
        end=b.end() if b else a.end()
        prev=matches[i-2 if b else i-1].end() if i-(2 if b else 1)>=0 else 0
        nxt=matches[i+1].start() if i+1<len(matches) else len(source)
        before=source[prev:a.start()]
        after=source[end:nxt]
        role=_role(before,after)
        if b and not role and re.search(r"방송|생방|라이브",source) and re.search(r"사이|까지",after[:12]): role="start"
        tokens.append((role,_choices(a),_choices(b) if b else None))
        i+=1
    starts=[t for t in tokens if t[0]=="start"]
    contents=[t for t in tokens if t[0]=="content"]
    if len(starts)!=1 or len(contents)>1: return None
    if any(t[0]=="" for t in tokens): return None
    _,left,right=starts[0]
    joints=contents[0][1] if contents and contents[0][2] is None else []
    if contents and not joints: return None
    possible=[]
    for a in left:
        for b in right if right is not None else [a]:
            if b<a or b-a>180 or (right is not None and b==a): continue
            for j in joints or [None]:
                if j is not None and not (b<=j and j-a<=360): continue
                if same_day and posted and a<posted.hour*60+posted.minute: continue
                possible.append((a,b,j))
    if len(possible)!=1: return None
    a,b,j=possible[0]
    return _fmt(a),_fmt(b) if right is not None else "",_fmt(j) if j is not None else ""


def scoped_return_clock(body,posted):
    """Resolve a single same-day future return clock in its own clause.
    A past-content aside elsewhere must not disable an explicit promise.
    Never resolve two still-possible AM/PM values or personal appointments.
    """
    from notice_normalizer import clauses
    from notice_analyzer import _DATE_TOKEN
    matches=list(re.finditer(CLOCK,normalize(body)))
    if len(matches)!=1: return None
    for line in clauses(body):
        clocks=list(re.finditer(CLOCK,line))
        if len(clocks)!=1: continue
        m=clocks[0]
        if m.group(1) or NEGATIVE.search(line): continue
        dates=[d.group() for d in _DATE_TOKEN.finditer(line)]
        if any(d not in ("오늘","금일") for d in dates): continue
        before=line[:m.start()]
        after=line[m.end():]
        if re.search(r"병원|약속|예약|출근|퇴근|등교|회사|촬영|회의|스페이스|스페로|유튜브|카페|업로드|게임\s*(?:출시|오픈)",before): continue
        if not re.fullmatch(r"\s*(?:쯤|즈음|전후|정도|경)?\s*(?:에)?\s*(?:오겠습니다|올게요|올께요|오도록\s*할게요|오도록\s*하겠습니다|찾아오겠습니다|찾아올게요)\s*[~…]*",after):
            continue
        possible=[x for x in _choices(m) if x>=posted.hour*60+posted.minute]
        if len(possible)==1: return _fmt(possible[0])
    return None
