"""Local normalization for Korean Cafe notices; standard library only."""
import re
import unicodedata

def normalize(text):
    return unicodedata.normalize("NFC", str(text or "")).replace("\u200b", "").replace("\r\n", "\n").replace("\r", "\n")

def clauses(text):
    return [s.strip() for s in re.split(r"\n+|[!?。]+|\.{2,}|(?<!\d)\.(?=\s|$)", normalize(text)) if s.strip()]


# Reviewed creator-specific surface forms. Only schedule predicates, never
# arbitrary text, dates or times. Unknown authors use the original text.
_CREATOR_ENDINGS = {
    "hanayo": (("됩니닷", "됩니다"), ("입니닷", "입니다")),
    "sakihane": (("입니당", "입니다"), ("합니댜", "합니다")),
}
def normalize_creator(text,group=None):
    value=normalize(text)
    for old,new in _CREATOR_ENDINGS.get(group,()):
        value=re.sub(r"(방송|생방|라이브|휴방)\s*"+re.escape(old)+r"(?=$|[\s~!?。])",
                     lambda m:m.group(1)+new,value)
    return value
