"""Bluebird/Twscraper -> Abyss X bridge, without any Discord credentials.

Runs only in an isolated Docker container. Local session cookies never leave
/private and are never added to event snapshots or process arguments.
The first successful read of each creator *baselines* the timeline; it is NOT
a notification event. All later events are guarded by X event timestamps.
"""
import json
import os
import signal
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

USERS = ("HanayoHiyori", "SakihaneHuya")
COOKIE_FILE = Path("/private/x.cookies")
DB_FILE = Path("/private/twscraper_live.db")
STATE_FILE = Path("/private/bluebird_live_state.json")
SNAPSHOT_FILE = Path("/results/bluebird_bridge_events.json")
STOP = False
EVENT_MAX_AGE = 7200
MAX_SEEN = 5000
MAX_EVENTS = 250


def _stop(_signum, _frame):
    global STOP
    STOP = True


def _atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _read_state():
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "users": {}}
    # An unreadable checkpoint may represent previously delivered events.
    # Fail closed, never replay historical reposts after state loss/corruption.
    if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("users"), dict):
        raise ValueError("Bridge checkpoint invalid: refusing to reset baseline")
    return state


def _media(post):
    photos, video = [], ""
    for item in tuple(post.media or ()):
        url = str(getattr(item, "url", "") or "")
        parsed = urlsplit(url)
        if parsed.scheme != "https":
            continue
        if parsed.hostname == "pbs.twimg.com" and parsed.path.startswith("/media/") and len(photos) < 4:
            if url not in photos:
                photos.append(url)
        elif parsed.hostname == "video.twimg.com" and parsed.path.lower().endswith((".mp4", ".webm")) and not video:
            video = url
    return photos, video


def _event(post, complete):
    username = str(post.username or "")
    post_id = str(post.post_id)
    if username.casefold() not in {name.casefold() for name in USERS} or not post_id.isdigit():
        return None
    if post.is_reply:
        return None
    repost = bool(post.is_repost)
    target = post.repost_of if repost else None
    if repost and (target is None or not str(target.post_id).isdigit()):
        return None
    owner_url = "https://x.com/{}/status/{}".format(username, post_id)
    target_url = (
        "https://x.com/{}/status/{}".format(target.username, target.post_id)
        if target is not None else owner_url
    )
    photos, video = _media(post)
    text = str(post.text or "")[:2800]
    title = "RT @{}: ".format(target.username) if target is not None else ""
    if title and text.casefold().startswith("rt @"):
        title = ""
    return {
        "id": post_id,
        "text": text,
        "url": owner_url,
        "source_link": target_url,
        "source": "bluebird-twscraper",
        "pub_date": datetime.fromtimestamp(int(post.created_at), timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT"),
        "created_at": int(post.created_at),
        "images": photos,
        "bluebird_video_url": video,
        "bluebird_media_verified": bool(complete and not repost),
        "rss_title": (title + text[:140]) if repost else text[:140],
        "rss_description": "",
        "repost": repost,
        "reply": False,
    }


def _update(state, username, feed, now):
    key = username.casefold()
    account = state["users"].get(key)
    if account is not None and (
        not isinstance(account, dict)
        or not isinstance(account.get("seen"), dict)
        or not isinstance(account.get("events"), list)
    ):
        raise ValueError("Corrupt account checkpoint; refusing historical replay")
    first = account is None
    if first:
        account = {"seen": {}, "events": [], "cursor": None}
    seen, events = account["seen"], account["events"]
    posts = tuple(feed.posts or ())
    new_events = 0
    for post in sorted(posts, key=lambda p: (int(p.created_at), int(p.post_id))):
        if str(post.username).casefold() != key:
            continue
        event_id = str(post.post_id)
        if event_id in seen:
            continue
        seen[event_id] = int(post.created_at)
        age = now - int(post.created_at)
        # Never publish historical/too-new events. First scan *only* seeds.
        if first or age < -300 or age > EVENT_MAX_AGE:
            continue
        item = _event(post, bool(feed.complete))
        if item is not None:
            events.append(item)
            new_events += 1
    if len(seen) > MAX_SEEN:
        ids = sorted(seen, key=lambda key_id: (seen[key_id], int(key_id)))
        for old_id in ids[:-MAX_SEEN]:
            del seen[old_id]
    if posts and feed.complete:
        latest = max(
            (p for p in posts if str(p.username).casefold() == key),
            key=lambda p: (int(p.created_at), int(p.post_id)),
            default=None,
        )
        if latest is not None:
            account["cursor"] = {"created_at": int(latest.created_at), "post_id": str(latest.post_id)}
    events[:] = sorted(
        (x for x in events if 0 <= now - int(x["created_at"]) <= EVENT_MAX_AGE),
        key=lambda x: (x["created_at"], int(x["id"])),
    )[-MAX_EVENTS:]
    state["users"][key] = account
    _health(state, username, now, "normal" if feed.complete else "partial",
            None if feed.complete else "unavailable")
    return first, new_events


def _health(state, username, now, status, reason=None):
    health = state.setdefault("health", {})
    key = username.casefold()
    previous = health.get(key, {})
    health[key] = {
        "checked_at": now, "status": status, "reason": reason,
        "last_success": now if status == "normal" else previous.get("last_success"),
        "failures": 0 if status == "normal" else int(previous.get("failures", 0)) + 1,
    }


def _snapshot(state, now):
    users = {}
    for username in USERS:
        item = state["users"].get(username.casefold())
        if not item:
            return None
        users[username.casefold()] = list(item["events"])
    return {"version": 1, "updated_at": now, "users": users,
            "health": {key: state.get("health", {}).get(key, {"status": "unknown"})
                       for key in users}}


def _diagnostic_reason(record):
    """Classify upstream messages without printing their contents."""
    import re
    message = str(record.get("message", "")).casefold()
    value = getattr(record.get("exception"), "value", None)
    seen = set()
    while value is not None and id(value) not in seen:
        seen.add(id(value))
        message += " " + type(value).__name__.casefold() + " " + str(value).casefold()
        value = getattr(value, "__cause__", None)
    if re.search(r"\b429\b|rate.limit|too many requests", message):
        return "rate_limit"
    if re.search(r"\b401\b|unauthorized|could not authenticate|invalid or expired token|authentication failed|login required|account.*(?:banned|suspended|locked)", message):
        return "authentication"
    if re.search(r"\b403\b|forbidden", message):
        return "unknown"
    if re.search(r"xclidparseerror|signing script|could not be parsed|malformed|jsondecodeerror", message):
        return "compatibility"
    if re.search(r"timeout|deadline|connecterror|connection error|network error", message):
        return "network"
    return None


def _apply_upstream_asset_url_fix(module):
    """Backport twscrape upstream #386 to the released 0.21.1 parser only."""
    import re
    pattern = getattr(module, "RESPONSIVE_WEB_URL_RE", None)
    original = r"https://[\w.-]+/responsive-web/client-web/[\w./-]+\.js"
    corrected = r"https://[\w.-]+/responsive-web/client-web/[\w./~-]+\.js"
    if getattr(pattern, "pattern", None) != original:
        return False
    module.RESPONSIVE_WEB_URL_RE = re.compile(corrected, pattern.flags)
    return True


def _bounded_cursor(stored, now, cursor_type):
    """Do not paginate into history that the existing event policy cannot deliver."""
    if not isinstance(stored, dict):
        return None
    created_at, post_id = int(stored["created_at"]), str(stored["post_id"])
    # Keep the on-disk cursor and seen IDs untouched; only bound this request.
    # The extra second includes every event at the oldest eligible second.
    floor = int(now) - EVENT_MAX_AGE - 1
    if created_at < floor:
        return cursor_type(floor, "0")
    return cursor_type(created_at, post_id)


def _observe_runtime(runtime, diagnostic):
    """Keep the upstream deadline/cancellation policy; retain actual exception categories."""
    original = runtime.run
    def observed(*args, **kwargs):
        try:
            return original(*args, **kwargs)
        except Exception as exc:
            # Runtime exceptions are otherwise collapsed into a None feed by the adapter.
            import types
            reason = _diagnostic_reason({"exception": types.SimpleNamespace(value=exc)})
            if reason:
                diagnostic.append(reason)
            print("X_RUNTIME_FETCH_EXCEPTION type="+type(exc).__name__+" reason="+(reason or "unknown"), flush=True)
            raise
    runtime.run = observed


def _response_metadata(response):
    """Bounded diagnostics only: no URL, headers containing credentials, or body."""
    status = getattr(response, "status_code", None)
    status = status if type(status) is int and 100 <= status <= 599 else None
    headers = getattr(response, "headers", {})
    content_type = str(headers.get("content-type", "")).lower()
    kind = "json" if "json" in content_type else "html" if "html" in content_type else "other"
    data_present = errors_present = None
    codes = []
    if kind == "json":
        try:
            body = response.json()
            if isinstance(body, dict):
                data_present = isinstance(body.get("data"), dict)
                errors = body.get("errors")
                errors_present = isinstance(errors, list) and bool(errors)
                if errors_present:
                    codes = [e["code"] for e in errors[:5] if isinstance(e, dict)
                             and type(e.get("code")) is int and 0 <= e["code"] <= 9999]
        except (ValueError, TypeError, AttributeError):
            kind = "invalid_json"
    return {"status": status, "kind": kind, "data": data_present,
            "errors": errors_present, "codes": codes}


def _observe_requests(module):
    """Observe existing requests, without retrying or changing request behavior."""
    import functools
    queue = getattr(module, "_TwscraperQueueClient", None)
    if queue is None:
        queue = getattr(module, "QueueClient", None)
    method = getattr(queue, "_check_rep", None)
    if method is None:
        print("X_HTTP_OBSERVER unavailable", flush=True)
        return
    @functools.wraps(method)
    async def observed(self, rep, *args, **kwargs):
        try:
            metadata = _response_metadata(rep)
            print("X_HTTP_RESPONSE "+json.dumps(metadata,separators=(",",":")), flush=True)
        except Exception:
            print("X_HTTP_OBSERVER metadata_unavailable", flush=True)
        return await method(self, rep, *args, **kwargs)
    queue._check_rep = observed
    print("X_HTTP_OBSERVER enabled", flush=True)



FANART_SNAPSHOT = Path("/results/bluebird_fanart_search.json")
FANART_TAGS = {"hanayo": "hiyoriart_", "sakihane": "huyart"}
FANART_INTERVAL = 7200
FANART_DEADLINE = 8


def _fanart_post(tweet, tag):
    """Convert public original photo posts only; consumer revalidates all fields."""
    import re
    user = getattr(tweet, "user", None)
    if user is None or getattr(user, "protected", True) is not False:
        return None
    if getattr(tweet, "retweetedTweet", None) is not None:
        return None
    text = str(getattr(tweet, "rawContent", "") or "")
    if not re.search(r"(?<![\w])#" + re.escape(tag) + r"(?![\w])", text, re.I):
        return None
    if re.search(r"^\s*RT\s+@", text, re.I):
        return None
    handle = str(getattr(user, "username", "") or "")
    sid = str(getattr(tweet, "id", "") or "")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle) or not re.fullmatch(r"[0-9]{2,20}", sid):
        return None
    photos = []
    for photo in getattr(getattr(tweet, "media", None), "photos", ()) or ():
        url = str(getattr(photo, "url", "") or "")
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname == "pbs.twimg.com" and parts.path.startswith("/media/") and url not in photos:
            photos.append(url)
        if len(photos) == 4:
            break
    if not photos:
        return None
    return {"type": "status", "id": sid, "author": {"screen_name": handle},
            "text": text[:2800], "media": {"photos": [{"type": "photo", "url": u} for u in photos]}}


async def _search_fanart(tag):
    """Use the existing authorized DB and library limits; never add accounts or unlock."""
    import asyncio
    import inspect
    from contextlib import aclosing
    from twscrape import API
    options = inspect.signature(API).parameters
    if "raise_when_no_account" not in options:
        raise RuntimeError("unsupported search account policy")
    api = API(str(DB_FILE), raise_when_no_account=True)
    posts = []
    async def collect():
        async with aclosing(api.search("#" + tag, limit=20, kv={"product": "Media"})) as stream:
            async for tweet in stream:
                item = _fanart_post(tweet, tag)
                if item is not None:
                    posts.append(item)
                if len(posts) >= 20:
                    break
    await asyncio.wait_for(collect(), timeout=FANART_DEADLINE)
    return posts


def _fanart_has_headroom():
    """Optional requests must leave host and container memory for alert work."""
    try:
        available = next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
                         if line.startswith("MemAvailable:"))
        if available < 256 * 1024:
            return False
        current = int(Path("/sys/fs/cgroup/memory.current").read_text())
        maximum = int(Path("/sys/fs/cgroup/memory.max").read_text())
        return maximum - current >= 64 * 1024 * 1024
    except (OSError, ValueError, StopIteration):
        return False


def _fanart_slot(now, diagnostic, path=FANART_SNAPSHOT):
    """At most one group per idle cycle; persistent per-group two-hour cooldown."""
    import asyncio
    import types
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        if snapshot.get("version") != 1 or not isinstance(snapshot.get("groups"), dict):
            return
    except FileNotFoundError:
        snapshot = {"version": 1, "groups": {}}
    except (OSError, ValueError, AttributeError):
        return  # corrupt cooldown: fail closed
    groups = snapshot["groups"]
    # Stop both searches after an authentication or rate-limit failure.
    for row in groups.values():
        if not isinstance(row, dict) or type(row.get("checked_at")) is not int or row["checked_at"] > now:
            return
        if row.get("reason") in ("authentication", "rate_limit", "unknown") and now - row["checked_at"] < FANART_INTERVAL:
            return
    due = [g for g in FANART_TAGS if now - groups.get(g, {}).get("checked_at", 0) >= FANART_INTERVAL]
    if not due:
        return
    group = min(due, key=lambda g: groups.get(g, {}).get("checked_at", 0))
    # Persist attempt before making any request; a restart cannot reset cooldown.
    groups[group] = {"checked_at": now, "status": "unavailable", "reason": "unknown", "posts": []}
    _atomic_json(path, snapshot)
    diagnostic.clear()
    try:
        posts = asyncio.run(_search_fanart(FANART_TAGS[group]))
        reason = next((x for x in ("authentication", "rate_limit", "compatibility", "network", "unknown") if x in diagnostic), None)
        groups[group] = {"checked_at": now, "status": "unavailable" if reason else "ok" if posts else "empty",
                         "reason": reason, "posts": [] if reason else posts}
    except Exception as exc:
        reason = next((x for x in ("authentication", "rate_limit", "compatibility", "network", "unknown") if x in diagnostic), None)
        reason = reason or _diagnostic_reason({"exception": types.SimpleNamespace(value=exc)})
        if type(exc).__name__ in ("NoAccountError", "NoAccountAvailableError"):
            reason = "rate_limit"
        groups[group] = {"checked_at": now, "status": "unavailable", "reason": reason or "unknown", "posts": []}
    _atomic_json(path, snapshot)
    print("X_FANART_SEARCH group={} status={} reason={} count={}".format(
        group, groups[group]["status"], groups[group]["reason"], len(groups[group]["posts"])), flush=True)


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", type=int, default=90)
    parser.add_argument("--healthy-interval", type=int, default=60)
    parser.add_argument("--fanart-search", action="store_true", help="Opt in to bounded optional public hashtag search")
    args = parser.parse_args()
    if not 60 <= args.healthy_interval <= 1800:
        raise SystemExit("Safe healthy interval range: 60-1800s")
    if args.interval < 60 or args.interval > 1800:
        raise SystemExit("Safe interval range: 60-1800s")
    os.umask(0o077)
    os.environ["TWS_TELEMETRY"] = "0"
    from loguru import logger
    logger.remove()
    diagnostic = []
    def safe_sink(message):
        record = message.record
        reason = _diagnostic_reason(record)
        if reason:
            diagnostic.append(reason)
        error = getattr(record.get("exception"), "value", None)
        if error is not None:
            chain = []
            visited = set()
            while error is not None and id(error) not in visited and len(chain)<5:
                visited.add(id(error))
                chain.append(type(error).__name__)
                error = getattr(error, "__cause__", None)
            print("X_ADAPTER_EXCEPTION types="+",".join(chain)+" reason="+(reason or "unknown"), flush=True)
    logger.add(safe_sink, level="WARNING", backtrace=False, diagnose=False, catch=True)
    from twscrape import xclid
    print("X_LIBRARY_ASSET_URL_FIX", "applied" if _apply_upstream_asset_url_fix(xclid) else "not_needed", flush=True)
    import core.twscraper as adapter
    from core.twscraper import Twscraper, TwscraperRuntime, validate_cookies
    _observe_requests(adapter)
    from importlib.metadata import version, PackageNotFoundError
    for package in ("twscrape", "httpx", "curl_cffi", "loguru"):
        try:
            print("X_LIBRARY_VERSION",package,version(package),flush=True)
        except PackageNotFoundError:
            print("X_LIBRARY_VERSION",package,"not_installed",flush=True)
    from core.service import ServiceCircuitBreaker
    from core.state import XCursor
    if not COOKIE_FILE.is_file():
        print("X_BRIDGE_DISABLED cookie_file_missing", flush=True)
        return 2
    cookies = COOKIE_FILE.read_text(encoding="utf-8").strip()
    try:
        validate_cookies(cookies)
    except Exception:
        print("X_BRIDGE_DISABLED cookie_names_invalid", flush=True)
        return 2
    try:
        state = _read_state()
    except (ValueError, OSError, json.JSONDecodeError):
        print("X_BRIDGE_DISABLED unreadable_checkpoint", flush=True)
        return 3
    runtime = TwscraperRuntime(DB_FILE)
    _observe_runtime(runtime, diagnostic)
    try:
        try:
            runtime.start(cookies)
        except Exception as exc:
            print("X_BRIDGE_DISABLED auth_init_error_type="+type(exc).__name__, flush=True)
            return 4
        finally:
            cookies = None
        source = Twscraper(ServiceCircuitBreaker("TwscraperBridge", 3, 1800, 10), runtime)
        source.retries = 0
        source.retry_delay = 0
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        print("X_BRIDGE_STARTED accounts=2 interval={} discord=false paid_api=false".format(args.interval), flush=True)
        while not STOP:
            cycle_started = time.monotonic()
            all_healthy = True
            for username in USERS:
                if STOP:
                    break
                account = state["users"].get(username.casefold(), {})
                stored = account.get("cursor") if isinstance(account, dict) else None
                cursor = None
                if isinstance(stored, dict):
                    try:
                        cursor = _bounded_cursor(stored, int(time.time()), XCursor)
                        if cursor.created_at != int(stored["created_at"]):
                            print("X_BRIDGE_CURSOR_BOUNDED creator="+username, flush=True)
                    except (KeyError, ValueError, TypeError):
                        print("X_BRIDGE_CHECKPOINT_INVALID creator="+username, flush=True)
                        return 5
                started = time.monotonic()
                diagnostic.clear()
                try:
                    print("X_BRIDGE_FETCH_BEGIN creator="+username, flush=True)
                    feed = source.fetch_user(username, cursor)
                    if feed is None:
                        all_healthy = False
                        reason = next((x for x in ("authentication", "rate_limit", "compatibility", "network", "unknown") if x in diagnostic), "unavailable")
                        _health(state, username, int(time.time()), "failed", reason)
                        print("X_BRIDGE_FETCH_UNAVAILABLE creator="+username+" reason="+reason, flush=True)
                    else:
                        first, new_count = _update(state, username, feed, int(time.time()))
                        complete = bool(feed.complete)
                        all_healthy = all_healthy and complete
                        _atomic_json(STATE_FILE, state)
                        print(
                            "X_BRIDGE_FETCH creator={} seconds={:.2f} posts={} new={} baseline={} complete={}".format(
                                username, time.monotonic()-started, len(feed.posts), new_count, first, feed.complete
                            ),
                            flush=True,
                        )
                except Exception as exc:
                    all_healthy = False
                    _health(state, username, int(time.time()), "failed", "unavailable")
                    print("X_BRIDGE_FETCH_ERROR creator={} type={}".format(username, type(exc).__name__), flush=True)
                # Publish each account as soon as possible; the other account's
                # slow request must not hold successful events until cycle end.
                output = _snapshot(state, int(time.time()))
                if output is not None:
                    try:
                        _atomic_json(SNAPSHOT_FILE, output)
                    except OSError as exc:
                        print("X_BRIDGE_SNAPSHOT_ERROR type="+type(exc).__name__, flush=True)
            now = int(time.time())
            output = _snapshot(state, now)
            if output is not None:
                try:
                    _atomic_json(SNAPSHOT_FILE, output)
                    print("X_BRIDGE_SNAPSHOT updated={} hiyori={} huya={}".format(
                        now, len(output["users"]["hanayohiyori"]), len(output["users"]["sakihanehuya"])
                    ), flush=True)
                except OSError as exc:
                    print("X_BRIDGE_SNAPSHOT_ERROR type="+type(exc).__name__, flush=True)
            interval = min(args.interval, args.healthy_interval) if all_healthy else args.interval
            # Optional search uses only idle time after BOTH notification feeds succeed.
            if (args.fanart_search and all_healthy and not STOP and _fanart_has_headroom()
                    and interval - (time.monotonic()-cycle_started) >= FANART_DEADLINE + 15):
                try:
                    _fanart_slot(int(time.time()), diagnostic)
                except (OSError, ValueError, TypeError):
                    print("X_FANART_SEARCH state_unavailable", flush=True)
            remaining = max(0, interval - (time.monotonic()-cycle_started))
            while not STOP and remaining > 0:
                delay = min(1.0, remaining)
                time.sleep(delay)
                remaining -= delay
        return 0
    finally:
        runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())
