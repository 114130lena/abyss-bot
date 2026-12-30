"""Poll a public Nitter RSS feed for new original X posts."""
import x_feed_health as feed_health
import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from html import unescape
from html.parser import HTMLParser
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from dotenv import load_dotenv
from resilience import send_webhook, warn_failure
from banner_manager import get_banner
from creator_profiles import handle as creator_handle, avatar as creator_avatar
from discord_v2 import alert as unified_alert, has_x_platform_label
from creator_groups import x_group, role_for

BASE_DIR = Path(os.getenv("BOT_DATA_DIR", "/home/ubuntu/chzzk-bot"))
load_dotenv(BASE_DIR / ".env")
USERNAME = os.getenv("X_USERNAME", "HanayoHiyori").lstrip("@")
FEED_URL = os.getenv("X_RSS_URL", f"https://nitter.gq/{USERNAME}/rss")
BACKUP_FEEDS = [v.strip() for v in os.getenv("X_BACKUP_RSS_URLS", f"https://nitter.mizuki.st/{USERNAME}/rss,https://nitter.meowing.monster/{USERNAME}/rss").split(",") if v.strip()]
ALL_FEEDS = list(dict.fromkeys([FEED_URL] + BACKUP_FEEDS))
INTERVAL = max(20, int(os.getenv("X_FAST_POLL_INTERVAL", os.getenv("X_POLL_INTERVAL", "30"))))
# Permit a day for RSS outages without replaying the creator's old timeline.
ORIGINAL_MAX_AGE_SECONDS = 24 * 3600
WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
SEEN_FILE = BASE_DIR / "x_seen_posts.json"
X_GROUP = x_group(USERNAME)
X_ROLE_ID = role_for(X_GROUP) if X_GROUP else ""
session = requests.Session()
session.headers.update({"User-Agent": "abyss-bot/1.0 (RSS polling)"})
next_check = 0.0
failures = 0


def _load_seen():
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("Seen posts state must be a list")
        return set(map(str, data))
    except FileNotFoundError:
        return None


def _save_seen(ids):
    SEEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SEEN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(ids, key=int)[-3000:], ensure_ascii=False), encoding="utf-8")
    tmp.replace(SEEN_FILE)


def _original_post(item):
    title = (item.findtext("title") or "").strip()
    description = item.findtext("description") or ""
    # Nitter may label reposts/replies in the title. Quotes contain a quoted block.
    if re.match(r"^(?:RT by|R to|Retweeted by|Replying to)\b", title, re.I):
        return False
    if "<blockquote" in description.lower():
        return False
    return True



class _PostTextParser(HTMLParser):
    """Extract post text from Nitter RSS HTML while preserving paragraphs."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        elif tag == "br":
            self.parts.append("\n")
        elif tag in ("p", "div", "blockquote") and self.parts:
            self.parts.append("\n\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in ("p", "div", "blockquote"):
            self.parts.append("\n\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _normalize_post_text(value):
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"[ \t]+\n", "\n", value)
    value = re.sub(r"\n[ \t]+", "\n", value)
    return re.sub(r"\n{4,}", "\n\n\n", value).strip()


def _post_body(item):
    """Prefer RSS description; title fallback if HTML is empty."""
    description = item.findtext("description") or ""
    if description.strip():
        parser = _PostTextParser()
        parser.feed(description)
        body = _normalize_post_text("".join(parser.parts))
        if body:
            return body
    return _normalize_post_text(unescape(item.findtext("title") or ""))



def _post_images(item):
    """Parse X image URLs from HTML and standard RSS media tags."""
    from urllib.parse import urlparse
    urls = []
    def add(value):
        value = unescape(str(value or "")).strip()
        if value.startswith("//"):
            value = "https:" + value
        p = urlparse(value)
        if p.scheme == "https" and p.hostname in ("pbs.twimg.com", "abs.twimg.com") and "/media/" in p.path and value not in urls:
            urls.append(value)
    class Finder(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag not in ("img", "source", "a"):
                return
            values = dict(attrs)
            for key in ("src", "data-src", "data-original", "data-original-src", "data-image", "href"):
                add(values.get(key))
            for key in ("srcset", "data-srcset"):
                for candidate in (values.get(key) or "").split(","):
                    add(candidate.strip().split(" ")[0])
    Finder().feed(item.findtext("description") or "")
    for node in item.iter():
        name = node.tag.rsplit("}", 1)[-1].lower()
        if name in ("enclosure", "content", "thumbnail"):
            add(node.attrib.get("url"))
    return urls[:4]


def _fetch_posts(feed_url=None):
    source = feed_url or FEED_URL
    response = requests.get(source, headers={"User-Agent": "abyss-bot/1.0 (RSS polling)"}, timeout=(2.5, 4))
    response.raise_for_status()
    root = ET.fromstring(response.content)
    if root.tag != "rss":
        raise ValueError("X RSS response is not RSS XML")
    channel = root.find("channel")
    if channel is None:
        raise ValueError("X RSS channel missing")
    title = channel.findtext("title") or ""
    if f"@{USERNAME}".casefold() not in title.casefold():
        raise ValueError("X RSS feed account does not match configured account")
    posts = []
    for item in channel.findall("item"):
        post_id = (item.findtext("guid") or "").strip()
        if not post_id.isdigit() or (not _original_post(item) and not __import__("x_repost_notifier").is_repost(item.findtext("title") or "", item.findtext("description") or "")):
            continue
        text = _post_body(item)
        posts.append({"id": post_id, "text": text, "url": f"https://x.com/{USERNAME}/status/{post_id}",
                      "source": source, "pub_date": item.findtext("pubDate") or "",
                      "images": _post_images(item), "rss_title": item.findtext("title") or "", "source_link": item.findtext("link") or "", "rss_description": item.findtext("description") or "", "repost": __import__("x_repost_notifier").is_repost(item.findtext("title") or "", item.findtext("description") or "")})
    return sorted(posts, key=lambda p: int(p["id"]))


def _notify(post):
    detected_at = time.time()
    # Final safety gate: reposts must NEVER enter the normal broadcast webhook,
    # even if a future poller inadvertently invokes this function directly.
    from x_repost_notifier import is_repost_post
    if is_repost_post(post, USERNAME):
        raise ValueError("Repost cannot be sent via ordinary X notification")
    try:
        from notice_intelligence import record_schedule
        record_schedule(X_GROUP, "", post.get("text", ""), post.get("pub_date", ""), post["url"])
    except Exception:
        logging.exception("히요리 X 일정 추적 오류")
    from x_post_media import resolve_media, describe_x_link_post
    photo_urls, video_preview, has_video, media_known = resolve_media(post, USERNAME)
    link_post = describe_x_link_post(post.get("text", ""))
    if photo_urls:
        post = dict(post, images=photo_urls)
    # Preserve safety if metadata is unavailable: never mislabel a potentially
    # illustrated X post as confirmed text-only and display unrelated fanart.
    # Space links and unresolved shortlinks are never plain-text-only
    # confirmations; unrelated fanart would misrepresent the linked content.
    uncertain_photo = not media_known or link_post is not None
    banner = get_banner(X_GROUP) if X_GROUP else ""
    payload = unified_alert(
        "x", "하나요 히요리", banner, "",
        title=link_post[0] if link_post else "",
        body=(link_post[1] if link_post else (post["text"] or "새 게시글"))[:2500],
        url=post["url"], date=post.get("pub_date", ""),
        images=post.get("images", []), media_url=video_preview,
        handle=creator_handle(X_GROUP), avatar=creator_avatar(X_GROUP))
    if has_video:
        payload["_abyss_has_video"] = True
    if has_video:
        # A stable clickable fallback even when the public thumbnail fails to render.
        from urllib.parse import urlsplit
        for c in payload.get("components",[]):
            if c.get("type")==17:
                for part in c.get("components",[]):
                    if part.get("type")==10 and has_x_platform_label(part.get("content", "")):
                        part["content"] += "\n▶️ [원본 X 영상 보기]("+post["url"]+")"
                        break
    if uncertain_photo:
        payload["_abyss_photo_unknown"] = True
    if not link_post and media_known and not photo_urls and not has_video and not video_preview:
        payload["_abyss_verified_text_only"] = True
    logging.info("X_SEND_MEDIA_GUARD creator=%s post=%s photos=%d video=%s known=%s text_only=%s",
                 USERNAME,post.get("id"),len(photo_urls),has_video,media_known,
                 bool(payload.get("_abyss_verified_text_only")))
    post_id = str(post.get("id") or "").strip()
    if not post_id.isdigit():
        match = re.search(r"/status/([0-9]+)", str(post.get("url") or ""))
        post_id = match.group(1) if match else ""
    if post_id:
        payload["_abyss_event_key"] = "x-original:" + USERNAME.lower() + ":" + post_id
        # Only a short official-post headline; never the full stored notice body.
        from discord_v2 import _x_headline
        payload["_abyss_activity_title"] = link_post[0] if link_post else _x_headline(post.get("text", ""))[0]
    else:
        logging.warning("X_ORIGINAL_EVENT_ID_MISSING creator=%s", USERNAME)
    payload["_abyss_source_platform"] = "x-original"
    payload["_abyss_source_collector"] = "bluebird" if post.get("source") == "bluebird-twscraper" else "legacy"
    payload["_abyss_detected_at"] = detected_at
    payload["_abyss_source_time"] = post.get("pub_date", "")
    send_webhook(WEBHOOK_URL, payload)


def _fx_image_map(username):
    """Fallback account RSS media, matched by exact post ID."""
    feed = "https://fxtwitter.com/" + username + "/feed.xml"
    response = requests.get(feed, timeout=12, params={"count": 100},
                            headers={"User-Agent": "abyss-bot/1.0 (RSS)"})
    response.raise_for_status()
    if len(response.content) > 5_000_000:
        raise ValueError("Oversize RSS")
    root = ET.fromstring(response.content)
    found = {}
    for item in root.findall("./channel/item"):
        link = (item.findtext("link") or item.findtext("guid") or "").strip()
        match = re.search(r"/status/([0-9]+)", link)
        if match:
            images = _post_images(item)
            if images:
                found[match.group(1)] = images
    return found


_BACKUP_SWEEP_SECONDS = 900
_last_backup_sweep = float("-inf")


def merge_source_post(posts_by_id, post):
    """Shared mirror selection; keep repost and richer media preference unchanged."""
    previous = posts_by_id.get(post["id"])
    if previous is None or (post.get("repost"), len(post.get("images", []))) > (
            previous.get("repost"), len(previous.get("images", []))):
        posts_by_id[post["id"]] = post


def fast_original_allowed(post, kind, repost, username, fx_source):
    """Keep ambiguous originals waiting for all source batches."""
    from x_post_classification import status_author
    return repost or (kind == "original" and (
        post.get("source") == fx_source or status_author(post.get("source_link")) == username.lower()))


def _fetch_merged_posts(include_backups=True, on_batch=None):
    """Poll all configured RSS sources concurrently and deduplicate post IDs."""
    posts_by_id = {}
    successes = 0
    # Authenticated Bluebird events were baselined by its independent producer.
    # Route through our existing on_batch/seen/ledger, NEVER its Discord webhook.
    global _last_backup_sweep
    from x_fx_feed import fetch_bluebird_events, bluebird_primary_health
    bluebird = fetch_bluebird_events(USERNAME)
    health = bluebird_primary_health(USERNAME)
    primary_ok = bluebird is not None and health is True
    if bluebird is not None:
        # An explicit failed account with buffered events is not a healthy poll.
        successes = int(health is not False)
        for item in bluebird:
            posts_by_id[item["id"]] = item
        if on_batch is not None and bluebird:
            on_batch(bluebird)
    now = time.monotonic()
    if primary_ok and now - _last_backup_sweep < _BACKUP_SWEEP_SECONDS:
        return sorted(posts_by_id.values(), key=lambda p: int(p["id"]))
    # Healthy primary: infrequent independent backfill. Otherwise immediately
    # try every available backup, still respecting each provider's breaker.
    _last_backup_sweep = now
    feeds = list(ALL_FEEDS)
    if not feeds:
        if primary_ok:
            return sorted(posts_by_id.values(), key=lambda p: int(p["id"]))
        raise ValueError("X RSS 서버가 설정되지 않았습니다")
    with ThreadPoolExecutor(max_workers=min(len(feeds) + 1, 5)) as pool:
        futures = {pool.submit(feed_health.timed_fetch, _fetch_posts, source): source for source in feeds if feed_health.active(source)}
        from x_fx_feed import fetch_creator_originals
        fx_url = "https://fxtwitter.com/" + USERNAME + "/feed.xml"
        if feed_health.active(fx_url):
            futures[pool.submit(feed_health.timed_fetch, lambda _url: fetch_creator_originals(USERNAME, __import__("sys").modules[__name__]), fx_url)] = fx_url
        if not futures:
            if successes:
                return sorted(posts_by_id.values(), key=lambda post: int(post["id"]))
            logging.info("X_ALL_SOURCES_COOLING_DOWN creator=%s retry_in_seconds=%d",
                         USERNAME, max(1, int(feed_health.retry_after(feeds + [fx_url]))))
            return None
        for future in as_completed(futures):
            source = futures[future]
            try:
                items = future.result()
            except (requests.RequestException, ET.ParseError, ValueError, OSError) as exc:
                (logging.info if primary_ok else logging.warning)("X 보조 수집 조회 실패: %s (%s)", source, type(exc).__name__)
                continue
            successes += 1
            for post in items:
                merge_source_post(posts_by_id, post)
            if on_batch is not None and items:
                # Alert failures must propagate to the caller, never be
                # mistaken for an upstream RSS outage.
                on_batch(sorted(items, key=lambda p: int(p["id"])))
    if not successes:
        raise ValueError("모든 X RSS 서버 조회 실패")
    # Do not block delivery on optional FxEmbed image lookups.
    return sorted(posts_by_id.values(), key=lambda post: int(post["id"]))

def _post_latency(post):
    try:
        published = parsedate_to_datetime(post["pub_date"])
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - published).total_seconds()))
    except (ValueError, KeyError, TypeError, OverflowError):
        return None


def _historical_original(post, now=None):
    """Reject historical ORIGINAL tweets surfaced by a new/recovered RSS mirror.

    Do not use this for reposts: a new repost can legitimately refer to an
    ancient original status. Check the post's timestamp and the X snowflake,
    independently, so inaccurate mirror pubDate cannot resurrect old originals.
    """
    now = now or datetime.now(timezone.utc)
    ages = []
    published = post.get("pub_date") or ""
    if published:
        try:
            stamp = parsedate_to_datetime(published)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            ages.append((now - stamp).total_seconds())
        except (ValueError, TypeError, OverflowError):
            pass
    try:
        status = int(str(post.get("id") or ""))
        # Twitter snowflake embeds the creation time in its upper bits.
        # Short fixture IDs and non-standard mirror IDs have no reliable clock.
        if status >= 1 << 48:
            milliseconds = (status >> 22) + 1288834974657
            snowflake = datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc)
            ages.append((now - snowflake).total_seconds())
    except (ValueError, OverflowError, OSError, TypeError):
        pass
    return bool(ages) and max(ages) > ORIGINAL_MAX_AGE_SECONDS


def check_twitter():
    """Poll all configured RSS servers every interval; deduplicate by post ID."""
    global next_check, failures
    now = time.monotonic()
    if now < next_check:
        return
    next_check = now + INTERVAL
    if not WEBHOOK_URL.startswith("https://"):
        logging.warning("X 알림 건너뜀: DISCORD_WEBHOOK_URL 설정 필요")
        return
    try:
        seen = _load_seen()
        repost_file = BASE_DIR / "x_repost_seen_posts.json"
        try:
            repost_data = json.loads(repost_file.read_text(encoding="utf-8"))
            if not isinstance(repost_data, list):
                raise ValueError("Invalid repost seen state")
            repost_seen = set(map(str, repost_data))
        except (OSError, ValueError, TypeError):
            repost_seen = None
        from x_repost_notifier import is_repost_post, notify as notify_repost
        from x_post_classification import classify
        fx_source = "https://fxtwitter.com/" + USERNAME + "/feed.xml"

        def deliver(post, fast=False):
            kind = classify(post, USERNAME)
            if kind == "reply":
                logging.info("X_REPLY_SKIPPED creator=%s id=%s", USERNAME, post.get("id"))
                return
            repost = is_repost_post(post, USERNAME)
            if fast and not fast_original_allowed(post, kind, repost, USERNAME, fx_source):
                # Ambiguous originals wait for all sources to be reconciled.
                return
            if repost:
                if post["id"] not in repost_seen:
                    logging.info("X_REPOST_DISCOVERED creator=hanayo id=%s source=%s fast=%s",
                                 post["id"], post.get("source", "?"), fast)
                    notify_repost(X_GROUP, post, WEBHOOK_URL)
                    repost_seen.add(post["id"])
                    repost_file.write_text(
                        json.dumps(sorted(repost_seen, key=int)[-500:]), encoding="utf-8")
                return
            if post["id"] in seen:
                return
            if _historical_original(post):
                # Record skipped IDs so an old mirror item does not repeatedly
                # enter the delivery path after restarts or provider recovery.
                seen.add(post["id"])
                _save_seen(seen)
                logging.warning("X_HISTORICAL_ORIGINAL_SUPPRESSED creator=%s id=%s source=%s",
                                USERNAME, post["id"], post.get("source", "?"))
                return
            _notify(post)
            seen.add(post["id"])
            _save_seen(seen)
            logging.info("X_ORIGINAL_DELIVERED creator=%s id=%s fast=%s source=%s age_seconds=%s",
                         USERNAME, post["id"], fast, post.get("source", "?"), _post_latency(post))

        def on_batch(items):
            if seen is None or repost_seen is None:
                return
            for post in items:
                deliver(post, fast=True)
        posts = _fetch_merged_posts(True, on_batch=on_batch)
        if posts is None:
            # Every provider is in its circuit-breaker period: neither a success nor a new failure.
            sources = ALL_FEEDS + ["https://fxtwitter.com/" + USERNAME + "/feed.xml"]
            next_check = time.monotonic() + max(INTERVAL, min(300, int(feed_health.retry_after(sources)) + 1))
            return
        if not posts:
            logging.info("X RSS: 원본 게시글 없음")
            failures = 0
            try:
                from notice_intelligence import report_source
                report_source("히요리 X", True)
            except Exception:
                logging.exception("X 수집 진단 기록 실패")
            return
        if seen is None:
            _save_seen({post["id"] for post in posts})
            logging.info("X RSS 첫 실행: 기존 글 %d개 읽음 처리", len(posts))
            failures = 0
            return
        if repost_seen is None:
            repost_seen = {p["id"] for p in posts if is_repost_post(p, USERNAME)}
            repost_file.write_text(json.dumps(sorted(repost_seen)), encoding="utf-8")
        for post in posts:
            deliver(post)
        failures = 0
        try:
            from notice_intelligence import report_source
            report_source("히요리 X", True)
        except Exception:
            logging.exception("히요리 X 진단 기록 실패")
    except (requests.RequestException, ET.ParseError, ValueError, OSError) as exc:
        failures += 1
        try:
            from notice_intelligence import report_source
            report_source("히요리 X", False, str(exc))
        except Exception:
            logging.exception("X 진단 기록 실패")
        delay = min(300, INTERVAL * (2 ** min(failures, 4)))
        next_check = time.monotonic() + delay
        warn_failure("X RSS", failures, exc)
        logging.warning("X RSS %d초 후 재시도", delay)

