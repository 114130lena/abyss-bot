"""Read at most two public channel pages per provider per day; no bot dependency."""
import argparse
import json
import re
import time
from datetime import datetime, timedelta, timezone, date
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

KST = timezone(timedelta(hours=9))
CHANNELS = {
    "hanayo": ("UCHAr9pWGS30akL4MQCQT4uQ", "hanayohiyori", "하나요 히요리"),
    "sakihane": ("UC0YQnenKBCu5sGb7H61n6HA", "sakihanechannel", "사키하네 후야"),
}
PROVIDERS = ("Social Blade", "Kurve", "korea.stream")


def url_for(source, key):
    cid, handle, _ = CHANNELS[key]
    return {"Social Blade": f"https://socialblade.com/youtube/handle/{handle}",
            "Kurve": f"https://kurve.gg/youtube/{cid}",
            "korea.stream": f"https://korea.stream/yt/{cid}"}[source]


class Visible(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.ignored = 0
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "template"):
            self.ignored += 1
    def handle_endtag(self, tag):
        if tag in ("script", "style", "template"):
            self.ignored = max(self.ignored - 1, 0)
    def handle_data(self, data):
        if not self.ignored:
            self.parts.append(data)


def fetch_page(source, key):
    url = url_for(source, key)
    req = Request(url, headers={"User-Agent": "ABYSS public statistics dashboard (daily aggregate check)",
                               "Accept": "text/html", "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8"})
    with urlopen(req, timeout=8) as response:
        if urlsplit(response.geturl()).hostname != urlsplit(url).hostname:
            raise ValueError("unexpected source")
        if response.headers.get_content_type() != "text/html":
            raise ValueError("not HTML")
        raw = response.read(4_000_001)
    if len(raw) > 4_000_000:
        raise ValueError("oversized response")
    return raw.decode("utf-8")


def parse_count(value):
    m = re.fullmatch(r"([\d,]+(?:\.\d+)?)\s*([KMB만천억]?)", value, re.I)
    if not m:
        raise ValueError("invalid subscriber count")
    n = Decimal(m[1].replace(",", "")) * {"": 1, "K": 1000, "M": 1000000, "B": 1000000000,
                                          "만": 10000, "천": 1000, "억": 100000000}[m[2].upper()]
    if n != n.to_integral_value() or not 0 < n <= 10**10:
        raise ValueError("invalid subscriber count")
    return int(n)


def parse_page(source, key, html, today):
    parser = Visible()
    parser.feed(html)
    text = " ".join(" ".join(parser.parts).split())
    cid, handle, name = CHANNELS[key]
    if name not in text or (source == "Social Blade" and "@"+handle not in text.lower()):
        raise ValueError("channel identity not confirmed")
    if source == "Social Blade":
        match = re.search(r"subscribers\s+([\d,.]+\s*[KMB]?)\s+views\b", text, re.I)
        if not match or "Daily Channel Metrics" not in text:
            raise ValueError("subscriber metric unavailable")
        count = parse_count(match[1].strip())
        # Require matching cumulative subscriber figure in a dated metric row.
        roll = text.split("Daily Channel Metrics", 1)[1]
        records = re.findall(r"\b(\d{4}-\d{2}-\d{2})\s+(?:--|[+\-]?[\d,.]+[KMB]?)\s+([\d,.]+[KMB]?)\s", roll, re.I)
        dates = [date.fromisoformat(d) for d, v in records if parse_count(v) == count]
        if not dates:
            raise ValueError("dated subscriber metric unavailable")
        day = max(d for d in dates if d <= today)
    elif source == "Kurve":
        match = re.search(r"구독자 수는\s*(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일(?:\([^)]*\))?\s*기준\s*[\d,.]+만\s*명\s*\(([\d,]+)명\)", text)
        if not match or cid not in text:
            raise ValueError("dated subscriber metric unavailable")
        day = date(int(match[1]),int(match[2]),int(match[3]))
        count = parse_count(match[4])
    else:
        match = re.search(r"CREATOR TELEMETRY DOSSIER\s+(\d{4})\.(\d{2})\.(\d{2})\s+\d{2}:\d{2}\s+KST", text)
        metric = re.search(r"공식 구독자 수\s*([\d,.]+\s*[만천억]?)\s*명", text)
        if not match or not metric:
            raise ValueError("dated subscriber metric unavailable")
        day = date(int(match[1]),int(match[2]),int(match[3]))
        count = parse_count(metric[1].strip())
    if not 0 <= (today-day).days <= 28:
        raise ValueError("stale or future source date")
    return {"count": count, "source": source, "source_date": day.isoformat()}


def daily(previous, now, getter=fetch_page):
    local = datetime.fromtimestamp(now, KST)
    today = local.date()
    if local.hour < 9 or previous.get("attempt_date") == today.isoformat():
        return previous
    result = {"version": 1, "attempt_date": today.isoformat(), "attempt_at": now, "creators": {}, "status": {}}
    for key in CHANNELS:
        prior = previous.get("creators", {}).get(key)
        candidates = []
        if isinstance(prior, dict):
            try:
                if 0 <= (today-date.fromisoformat(prior["source_date"])).days <= 28:
                    candidates.append(prior)
            except (KeyError, ValueError):
                pass
        errors = {}
        for source in PROVIDERS:
            try:
                row = parse_page(source, key, getter(source, key), today)
                row["checked_at"] = now
                candidates.append(row)
                if (today-date.fromisoformat(row["source_date"])).days <= 1:
                    break
            except (OSError, ValueError, UnicodeError, ArithmeticError) as exc:
                errors[source] = f"HTTP {exc.code}" if hasattr(exc, "code") else type(exc).__name__
        if candidates:
            row = max(candidates, key=lambda r: (r["source_date"],r["checked_at"]))
            result["creators"][key] = row
            result["status"][key] = "ok" if row["checked_at"] == now else "retained"
        else:
            result["status"][key] = "unavailable"
        print(key, result["status"][key], errors)
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    args = p.parse_args()
    try:
        old = json.loads(args.output.read_text())
        if not isinstance(old, dict):
            old = {}
    except (OSError, ValueError):
        old = {}
    new = daily(old, int(time.time()))
    if new != old:
        tmp = args.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(new, ensure_ascii=False)+"\n")
        tmp.replace(args.output)


if __name__ == "__main__":
    main()
