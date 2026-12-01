"""Local normalization for Korean Cafe notices; standard library only."""
import re
import unicodedata

def normalize(text):
    return unicodedata.normalize("NFC", str(text or "")).replace("\u200b", "").replace("\r\n", "\n").replace("\r", "\n")

def clauses(text):
    return [s.strip() for s in re.split(r"\n+|[!?。]+|\.{2,}|(?<!\d)\.(?=\s|$)", normalize(text)) if s.strip()]
