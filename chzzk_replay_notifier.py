"""Monitor public CHZZK replay videos for Hanayo and post to a Discord thread."""
import logging
import os
import time
import threading
from pathlib import Path
import requests
from dotenv import load_dotenv
from banner_manager import get_banner
from creator_profiles import handle as creator_handle, avatar as creator_avatar
from creator_groups import chzzk_group, role_for
from discord_v2 import alert as unified_alert
from resilience import load_json, save_json, send_webhook, warn_failure

BASE_DIR = Path(os.getenv("BOT_DATA_DIR", "/home/ubuntu/chzzk-bot"))
load_dotenv(BASE_DIR / ".env")
CHANNELS_FILE = BASE_DIR / "channels.txt"
STATE_FILE = BASE_DIR / "chzzk_replay_seen.json"
WEBHOOK = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
THREAD_ID = os.getenv("CHZZK_REPLAY_THREAD_ID", "1565293200225206342").strip()
OFFLINE_INTERVAL = max(60, int(os.getenv("CHZZK_REPLAY_OFFLINE_INTERVAL", "60")))
LIVE_INTERVAL = max(OFFLINE_INTERVAL, int(os.getenv("CHZZK_REPLAY_LIVE_INTERVAL", "300")))
LIVE_STATUS_MAX_AGE = max(60, 3 * max(10, int(os.getenv("POLL_INTERVAL", "10"))))
_STATUS_LOCK = threading.Lock()
_LIVE_STATUS = {}
_LAST_BY_CHANNEL = {}
_CLOSE_PENDING = set()
_FAILURES = 0
_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://chzzk.naver.com/"})

def _channel_ids():
    try:
        ids = [line.split("#", 1)[0].strip()
               for line in CHANNELS_FILE.read_text(encoding="utf-8").splitlines()]
    except FileNotFoundError:
        return []
    return [cid for cid in dict.fromkeys(ids) if cid and chzzk_group(cid) == "hanayo"]

def note_live_status(channel_id, status):
    """Consume the existing live poll result, without another HTTP request."""
    with _STATUS_LOCK:
        previous = _LIVE_STATUS.get(channel_id)
        if status not in ("OPEN", "CLOSE", "CLOSED"):
            return
        if status in ("CLOSE", "CLOSED") and previous and previous[0] == "OPEN":
            _CLOSE_PENDING.add(channel_id)
        _LIVE_STATUS[channel_id] = (status, time.monotonic())


def _claim_due(channel_id, now):
    with _STATUS_LOCK:
        status, checked = _LIVE_STATUS.get(channel_id, ("UNKNOWN", float("-inf")))
        # Missing/stale live evidence must not suppress replay detection.
        interval = LIVE_INTERVAL if status == "OPEN" and 0 <= now - checked <= LIVE_STATUS_MAX_AGE else OFFLINE_INTERVAL
        last = _LAST_BY_CHANNEL.get(channel_id)
        if channel_id not in _CLOSE_PENDING and last is not None and now - last < interval:
            return False
        _CLOSE_PENDING.discard(channel_id)
        _LAST_BY_CHANNEL[channel_id] = now
        return True


def fetch_replays(channel_id):
    url = f"https://api.chzzk.naver.com/service/v1/channels/{channel_id}/videos"
    # Safe read-only retry: a stale keep-alive or remote disconnect must not
    # become an outage alert when the same GET succeeds a moment later.
    # Never retry HTTP errors (including 429), malformed content or delivery.
    for attempt in range(3):
        try:
            response = _SESSION.get(url, params={"sortType": "LATEST", "pagingType": "PAGE",
                                                  "page": 0, "size": 30}, timeout=15)
            break
        except (requests.ConnectionError, requests.Timeout) as exc:
            if attempt == 2:
                raise
            logging.info("CHZZK_REPLAY_FETCH_RETRY attempt=%d reason=%s",
                         attempt + 1, type(exc).__name__)
            time.sleep(attempt + 1)
    response.raise_for_status()
    data = response.json()
    if data.get("code") != 200 or not isinstance(data.get("content"), dict):
        raise ValueError("CHZZK replay API did not return a valid content object")
    items = data["content"].get("data")
    if not isinstance(items, list):
        raise ValueError("CHZZK replay API has no video list")
    replays = []
    for item in items:
        if not isinstance(item, dict) or str(item.get("videoType", "")).upper() != "REPLAY":
            continue
        video_no = item.get("videoNo")
        if not str(video_no).isdigit():
            continue
        thumb = (item.get("thumbnailImageUrl") or "").replace("{type}", "720")
        replays.append({"id": str(video_no), "title": item.get("videoTitle") or "제목 없음",
                        "category": item.get("videoCategoryValue") or item.get("liveCategoryValue") or "",
                        "broadcast_date": item.get("liveOpenDate") or "",
                        "thumbnail": thumb, "url": "https://chzzk.naver.com/video/" + str(video_no),
                        "date": item.get("publishDate") or item.get("createdDate") or ""})
    return list(reversed(replays))

def thread_webhook_url():
    if not THREAD_ID.isdigit() or not WEBHOOK.startswith("https://"):
        raise ValueError("Valid Discord webhook and replay thread ID required")
    if "thread_id=" in WEBHOOK:
        raise ValueError("Discord webhook URL already has thread_id; use parent channel webhook")
    sep = "&" if "?" in WEBHOOK else "?"
    return WEBHOOK + sep + "thread_id=" + THREAD_ID

def notify(replay):
    detected_at = time.time()
    message = unified_alert(
        "chzzk", "하나요 히요리", get_banner("hanayo"),
        title=replay["title"], url=replay["url"],
        media_url=replay.get("thumbnail", ""), date=replay.get("date", ""),
        replay=True, role_id=role_for("hanayo"), ping=True,
        handle=creator_handle("hanayo"), avatar=creator_avatar("hanayo"))
    message["_abyss_event_key"] = "chzzk-replay:hanayo:" + str(replay["id"])
    message["_abyss_source_platform"] = "chzzk-replay"
    message["_abyss_detected_at"] = detected_at
    message["_abyss_source_time"] = replay.get("date", "")
    send_webhook(thread_webhook_url(), message)

def check_replays():
    global _FAILURES
    try:
        channels = _channel_ids()
        if not channels:
            raise ValueError("Hanayo CHZZK channel is not available in channels.txt")
        now = time.monotonic()
        channels = [cid for cid in channels if _claim_due(cid, now)]
        if not channels:
            return
        state = load_json(STATE_FILE, {})
        if not isinstance(state, dict):
            raise ValueError("Replay state file must contain a JSON object")
        for channel_id in channels:
            videos = fetch_replays(channel_id)
            try:
                from archive_store import put_record
                for video in videos:
                    put_record('replay', video['id'], dict(video, group=chzzk_group(channel_id)))
            except Exception:
                logging.warning('REPLAY_ARCHIVE_WRITE_FAILED')
            old = state.get(channel_id)
            if old is None:
                state[channel_id] = [v["id"] for v in videos][-300:]
                save_json(STATE_FILE, state)
                logging.info("CHZZK replay initialized for %s: %d previous videos", channel_id, len(videos))
                continue
            known = set(old)
            for video in videos:
                if video["id"] in known:
                    continue
                notify(video)
                old = (old + [video["id"]])[-300:]
                known.add(video["id"])
                state[channel_id] = old
                save_json(STATE_FILE, state)
                logging.info("CHZZK replay posted to thread %s: %s", THREAD_ID, video["url"])
        _FAILURES = 0
    except Exception as exc:
        _FAILURES += 1
        warn_failure("CHZZK replay", _FAILURES, exc)
