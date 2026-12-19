"""Daily lightweight read of two public Kurve ranking pages.

Only the two monitored channels' aggregate figures are saved. No credentials,
bulk crawling, retry loops, or dependency on the running Discord bot.
"""
import argparse
import json
import re
import time
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

KST = timezone(timedelta(hours=9))
CHANNELS = {
    "49d2c3cf8f0b2843d934ec15e82bb54c": "hanayo",
    "36ddb9bb4f17593b60f1b63cec86611d": "sakihane",
}
PERIODS = ("7d", "30d")
BASE = "https://kurve.gg/chzzk/ranking/"
MAX_BYTES = 4_000_000

def collect_page(period):
    request = Request(BASE + period, headers={
        "User-Agent": "ABYSS public statistics dashboard (daily aggregate check)",
        "Accept": "text/html",
        "Accept-Language": "ko-KR,ko;q=0.9",
    })
    with urlopen(request, timeout=12) as response:
        if urlsplit(response.geturl()).hostname != "kurve.gg":
            raise ValueError("unexpected source")
        if response.headers.get_content_type() != "text/html":
            raise ValueError("not HTML")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("oversize source response")
    return raw.decode("utf-8")

class RankTable(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.row = None
        self.cell = None
        self.links = []
        self.visible = []
        self.ignored = 0
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.ignored += 1
        if self.ignored:
            return
        if tag == "tr":
            self.row, self.links = [], []
        if self.row is not None and tag in ("td", "th"):
            self.cell = []
        if self.cell is not None and tag == "a":
            href = dict(attrs).get("href", "")
            u = urlsplit(href)
            if (not u.netloc or u.hostname == "kurve.gg") and re.fullmatch(r"/chzzk/[0-9a-f]{32}/?", u.path):
                self.links.append(u.path.strip("/").split("/")[-1])
    def handle_data(self, data):
        if self.ignored:
            return
        self.visible.append(data)
        if self.cell is not None:
            self.cell.append(data)
    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.ignored = max(0, self.ignored-1)
            return
        if self.ignored:
            return
        if tag in ("td", "th") and self.cell is not None and self.row is not None:
            self.row.append(" ".join(" ".join(self.cell).split()))
            self.cell = None
        if tag == "tr" and self.row is not None:
            self.rows.append((self.row, tuple(self.links)))
            self.row, self.cell = None, None

def decimal_number(value, suffixes):
    m = re.fullmatch(r"([\d,]+(?:\.\d+)?)\s*([^\d\s]*)", value.strip())
    if not m or m.group(2) not in suffixes:
        raise ValueError("unknown figure format")
    try:
        n = Decimal(m.group(1).replace(",", "")) * suffixes[m.group(2)]
    except InvalidOperation as exc:
        raise ValueError("invalid number") from exc
    if not n.is_finite() or not 0 <= n <= 10**10:
        raise ValueError("unsafe number")
    return n

def parse_rankings(html, period):
    parser = RankTable()
    parser.feed(html)
    # Fail closed on challenge, consent, or changed table schema.
    header = next((i for i,(cells,_) in enumerate(parser.rows)
                   if len(cells)==5 and all(k in c for k,c in zip(
                       ("순위","스트리머","뷰어십","최고 시청자","방송 시간"),cells))), None)
    if header is None:
        raise ValueError("ranking table unavailable")
    # The chosen period must match the actual displayed ranking description.
    page_text = " ".join(" ".join(parser.visible).split())
    days = period[:-1]
    if not re.search(r"최근\s*"+days+r"일\s*동안", page_text):
        raise ValueError("unexpected ranking period")
    source = re.search(r"\d{1,2}월\s*\d{1,2}일(?:\s*\([^)]+\))?\s*(?:오전|오후)\s*\d{1,2}시(?:\s*\d{1,2}분)?\s*기준",page_text)
    rows = {}
    ranks = set()
    for cells, ids in parser.rows[header+1:]:
        if len(cells)!=5 or not re.fullmatch(r"[\d,]+", cells[0]):
            continue
        rank = int(cells[0].replace(",", ""))
        if rank <= 0 or rank in ranks:
            raise ValueError("invalid ranking order")
        ranks.add(rank)
        for cid in set(ids) & CHANNELS.keys():
            key = CHANNELS[cid]
            if key in rows:
                raise ValueError("duplicate creator")
            watched = decimal_number(cells[2], {"":1,"천":1000,"만":10000,"억":100000000})
            peak = decimal_number(cells[3], {"":1,"명":1})
            hours = decimal_number(cells[4], {"시간":1,"분":Decimal(1)/60})
            if not hours or peak != peak.to_integral_value():
                raise ValueError("invalid broadcast metrics")
            average = watched / hours
            if average > peak * Decimal("1.02"): # allow rounding of displayed data
                raise ValueError("inconsistent figures")
            rows[key] = {
                "rank":rank, "viewer_hours":int(watched),
                "broadcast_hours":float(round(hours,4)), "peak":int(peak),
                "average_estimate":int(round(average)),
                "viewer_hours_text":cells[2], "broadcast_hours_text":cells[4],
            }
    if not ranks:
        raise ValueError("no ranked broadcasts")
    return {"source_date":source.group(0) if source else None,
            "ranked_count":len(ranks),"creators":rows}

def due(previous, now):
    local = datetime.fromtimestamp(now,KST)
    # First archive run after 09:00 KST, and never more than once on a KST date.
    return local.hour >= 9 and previous.get("attempt_date") != local.date().isoformat()

def daily(previous, now, getter=collect_page):
    if not due(previous, now):
        return previous
    local = datetime.fromtimestamp(now,KST)
    output = {"version":1,"source":"Kurve","attempt_date":local.date().isoformat(),
              "attempt_at":now,"periods":{},"status":{}}
    for period in PERIODS:
        try:
            row = parse_rankings(getter(period),period)
            row["checked_at"] = now
            output["periods"][period] = row
            output["status"][period] = "ok"
        except (OSError, ValueError, UnicodeError, TimeoutError):
            prior = previous.get("periods",{}).get(period)
            if isinstance(prior,dict):
                output["periods"][period] = prior
            output["status"][period] = "unavailable"
    return output

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    try:
        previous=json.loads(args.output.read_text())
        if not isinstance(previous,dict):
            previous={}
    except (OSError,ValueError):
        previous={}
    updated=daily(previous,int(time.time()))
    if updated != previous:
        tmp=args.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(updated,ensure_ascii=False)+"\n")
        tmp.replace(args.output)
        print("Kurve daily status:",json.dumps(updated["status"]))

if __name__=="__main__":
    main()
