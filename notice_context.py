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
        for m in re.finditer(r"(?<![가-힣0-9])("+DATE+r")\s*(?:은|는|에|에는|부터)?\s*(?:다시\s*)?", line):
            tail = line[m.end():]
            # Stop at next date, so today's rest cannot absorb tomorrow's return.
            tail = re.split(r"(?<![가-힣0-9])"+DATE, tail, maxsplit=1)[0]
            if not RETURN.search(tail) or REST.search(tail) or UNCERTAIN.search(tail) or re.search(r"스페|카페|병원|회사|개인\s*일정|영상|유튜브|업로드",tail):
                continue
            day = day_for(m.group(1), posted, resolve)
            if day and day > posted.date().isoformat():
                events.append({"date":day,"status":"scheduled","kind":"📺 방송 예고","topic":"unspecified","time":"","time_note":"시간 미정","confidence":"contextual","evidence":line[m.start():m.end()+len(tail)].strip()})
    return events
