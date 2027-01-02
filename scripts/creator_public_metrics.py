"""Independent, read-only public channel metrics; no bot state or credentials."""
import argparse
import json
import re
import time
import os
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlsplit

CREATORS = {
    "hanayo": ("49d2c3cf8f0b2843d934ec15e82bb54c", "UCHAr9pWGS30akL4MQCQT4uQ"),
    "sakihane": ("36ddb9bb4f17593b60f1b63cec86611d", "UC0YQnenKBCu5sGb7H61n6HA"),
}
YOUTUBE_HANDLES = {"hanayo": "@HanayoHiyori", "sakihane": "@Sakihanechannel"}
API = "https://api.chzzk.naver.com/service"
WINDOW = 30 * 86400
BUCKET = 600
MAX_AGE = 1800

def number(value):
    return value if type(value) is int and 0 <= value <= 10**10 else None

def clean(value, limit=300):
    return value.strip()[:limit] if isinstance(value, str) else ""

def profile_url(value):
    """Publish only HTTPS public Naver image CDN profile URLs."""
    if not isinstance(value,str) or len(value)>2048 or any(ord(c)<33 for c in value):
        return None
    try:
        u=urlsplit(value)
        host=u.hostname or ""
        if (u.scheme=="https" and (host=="pstatic.net" or host.endswith(".pstatic.net"))
                and not u.username and not u.password and u.port in (None,443) and u.path):
            return value
    except ValueError:
        pass
    return None

def live_thumbnail(value):
    if not isinstance(value, str):
        return None
    value = value.replace("{type}", "720")
    if profile_url(value):
        return value
    # CHZZK also serves its official live snapshots from this exact CDN host.
    # Do not extend profile images or arbitrary Akamai hosts/prefixes.
    if len(value)>2048 or any(ord(ch)<33 for ch in value):
        return None
    try:
        u=urlsplit(value)
        if (u.scheme=="https" and u.hostname=="livecloud-thumb.akamaized.net"
                and u.path.startswith("/chzzk/") and not u.username
                and not u.password and u.port in (None,443)):
            return value
    except ValueError:
        pass
    return None

def fetch(url):
    req = Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36", "Accept-Language": "en-US,en;q=0.9,ko;q=0.7"})
    with urlopen(req, timeout=8) as response:
        data = response.read(8_000_001)
    if len(data) > 8_000_000:
        raise ValueError("oversized response")
    return data.decode("utf-8")

def content(url):
    try:
        data = json.loads(fetch(url))
        if data.get("code") == 200 and isinstance(data.get("content"), dict):
            return data["content"]
    except (OSError, ValueError, AttributeError):
        pass
    return {}

def subscriber_text(page):
    # Only designated channel-header fields; never use unrelated video text.
    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "subscriberCountText" and isinstance(value, dict):
                    yield value.get("simpleText") or "".join(x.get("text", "") for x in value.get("runs", []) if isinstance(x, dict))
                if key == "metadataRows" and isinstance(value, list):
                    for row in value:
                        if isinstance(row, dict):
                            for part in row.get("metadataParts", []):
                                if isinstance(part, dict) and isinstance(part.get("text"), dict):
                                    yield part["text"].get("content")
                if isinstance(value, (dict, list)):
                    yield from walk(value)
        elif isinstance(node, list):
            for item in node:
                yield from walk(item)
    match = re.search(r'(?:var\s+ytInitialData\s*=|window\["ytInitialData"\]\s*=)\s*', page)
    if not match:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(page[match.end():])
        header = data.get("header", {})
        for value in walk(header):
            if isinstance(value, str) and re.fullmatch(r'(?:구독자\s*[\d,.]+\s*[천만억]?\s*명|[\d,.]+\s*[천만억]?\s*명\s*구독자|[\d,.]+\s*[KMB]?\s+subscribers?)', value.strip(), re.I):
                return value.strip()
    except (ValueError, AttributeError, TypeError):
        pass
    return None

def youtube_subscribers(key, channel_id, fallback=False):
    # Primary: public channel page. A separate runner can retry the official
    # handle page; use the optional official Data API only when a key exists.
    if fallback:
        api_key = os.environ.get("YOUTUBE_DATA_API_KEY", "").strip()
        if api_key:
            from urllib.parse import urlencode
            try:
                query = urlencode({"part":"statistics","id":channel_id,"key":api_key})
                data = json.loads(fetch("https://www.googleapis.com/youtube/v3/channels?"+query))
                row = next((v for v in data.get("items", []) if v.get("id")==channel_id), {})
                stats = row.get("statistics", {})
                count = stats.get("subscriberCount")
                if stats.get("hiddenSubscriberCount") is not True and isinstance(count,str) and count.isdigit():
                    return format(int(count),",")+" subscribers"
            except (OSError, ValueError, AttributeError, TypeError):
                pass
    url = f"https://www.youtube.com/{YOUTUBE_HANDLES[key]}/about?hl=en&gl=US" if fallback else f"https://www.youtube.com/channel/{channel_id}?hl=en&gl=US"
    try:
        return subscriber_text(fetch(url))
    except (OSError, ValueError):
        return None

def rank_list(data):
    rows = data.get("data")
    if not isinstance(rows, list) or not rows:
        return {}
    seen = {}
    for row in rows:
        if not isinstance(row, dict):
            return {}
        channel = row.get("channel") or {}
        cid = channel.get("channelId") if isinstance(channel, dict) else None
        cid = cid or row.get("channelId")
        count = number(row.get("concurrentUserCount"))
        if not isinstance(cid, str) or count is None or cid in seen:
            return {}
        seen[cid] = count
    return {"size": len(seen), "ranks": {cid: 1+sum(v > count for v in seen.values()) for cid, count in seen.items()}}

def collect():
    now = int(time.time())
    result = {"checked_at": now, "creators": {}}
    for key, (cid, yt) in CREATORS.items():
        channel = content(f"{API}/v1/channels/{cid}")
        live = content(f"{API}/v3.3/channels/{cid}/live-detail")
        state = live.get("status")
        if state not in ("OPEN", "CLOSED"):
            state = "CLOSED" if channel.get("openLive") is False else "OPEN" if channel.get("openLive") is True else "UNKNOWN"
        elif state == "CLOSED" and channel.get("openLive") is True:
            # Two contradictory current responses are not evidence of offline.
            state = "UNKNOWN"
        live_channel=live.get("channel")
        image=profile_url(channel.get("channelImageUrl"))
        if not image and isinstance(live_channel,dict):
            image=profile_url(live_channel.get("channelImageUrl"))
        value = {"status": state, "followers": number(channel.get("followerCount")),
                 "profile_url":image,
                 "thumbnail_url":(live_thumbnail(live.get("liveImageUrl")) or live_thumbnail(live.get("defaultThumbnailImageUrl"))) if state == "OPEN" else None,
                 "viewers": number(live.get("concurrentUserCount")) if state == "OPEN" else None,
                 "title": clean(live.get("liveTitle")) if state == "OPEN" else "",
                 "category": clean(live.get("liveCategoryValue"), 80) if state == "OPEN" else "",
                 "started": clean(live.get("openDate"), 40) if state == "OPEN" else "",
                 "live_id": str(live.get("liveId") or "")[:40] if state == "OPEN" else "",
                 "rank": None, "youtube": None}
        # Subscriber statistics are collected separately once daily.
        result["creators"][key] = value
    ranks = rank_list(content(f"{API}/v1/lives?size=20"))
    result["ranking_size"] = ranks.get("size")
    for key, (cid, _) in CREATORS.items():
        row = result["creators"][key]
        if row["status"] == "OPEN":
            row["rank"] = ranks.get("ranks", {}).get(cid)
    return result

def merge(previous, current, now=None):
    now = int(time.time()) if now is None else now
    checked = current.get("checked_at")
    if type(checked) is not int or not 0 <= now-checked <= MAX_AGE:
        raise ValueError("snapshot is not fresh")
    output = {"version": 1, "checked_at": checked, "ranking_size": number(current.get("ranking_size")), "creators": {}}
    for key in CREATORS:
        row = current["creators"][key]
        old = previous.get("creators", {}).get(key, {})
        samples = {}
        for sample in old.get("samples", []):
            if isinstance(sample, list) and len(sample)==2 and type(sample[0]) is int and now-WINDOW <= sample[0] <= checked and number(sample[1]) is not None:
                samples[sample[0]//BUCKET] = sample
        state = row.get("status")
        state = state if state in ("OPEN", "CLOSED") else "UNKNOWN"
        viewers = number(row.get("viewers")) if state == "OPEN" else None
        if viewers is not None:
            samples[checked//BUCKET] = [checked, viewers]
        vals = sorted(samples.values())
        entry = {"status": state, "viewers": viewers, "title": clean(row.get("title")) if state=="OPEN" else "",
                 "category": clean(row.get("category"),80) if state=="OPEN" else "",
                 "started": clean(row.get("started"),40) if state=="OPEN" else "",
                 "rank": number(row.get("rank")) if state=="OPEN" else None,
                 "samples": vals, "average": round(sum(v for _,v in vals)/len(vals)) if vals else None,
                 "sample_count": len(vals)}
        for field in ("followers", "youtube"):
            value = number(row.get(field)) if field == "followers" else clean(row.get(field),80) or None
            if value is not None:
                entry[field] = value
                entry[field+"_at"] = checked
            else:
                entry[field] = old.get(field)
                entry[field+"_at"] = old.get(field+"_at")
        image=profile_url(row.get("profile_url"))
        entry["profile_url"]=image or profile_url(old.get("profile_url"))
        entry["thumbnail_url"]=live_thumbnail(row.get("thumbnail_url")) if state=="OPEN" else None
        entry["profile_url_at"]=checked if image else old.get("profile_url_at") if entry["profile_url"] else None
        output["creators"][key] = entry
    return output

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--merge", nargs=2, metavar=("SNAPSHOT", "OUTPUT"))
    parser.add_argument("--youtube-fallback", metavar="SNAPSHOT")
    args = parser.parse_args()
    if args.youtube_fallback:
        path = Path(args.youtube_fallback)
        snapshot = json.loads(path.read_text())
        for key, (_, yt) in CREATORS.items():
            row = snapshot["creators"][key]
            if not row.get("youtube"):
                row["youtube"] = youtube_subscribers(key, yt, fallback=True)
        path.write_text(json.dumps(snapshot, ensure_ascii=False))
        return
    if not args.merge:
        print(json.dumps(collect(), ensure_ascii=False))
        return
    source, dest = map(Path,args.merge)
    try:
        previous = json.loads(dest.read_text())
    except (OSError, ValueError):
        previous = {}
    result = merge(previous, json.loads(source.read_text()))
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False)+"\n")
    tmp.replace(dest)

if __name__ == "__main__":
    main()
