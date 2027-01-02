"""Shared Discord delivery, persistent state and throttled operator alerts."""
import json
import logging
import os
import random
import threading
import time
from pathlib import Path
import requests
from discord_v2 import X_PLATFORM_LABEL, has_x_platform_label

BASE_DIR = Path(os.getenv("BOT_DATA_DIR", "/home/ubuntu/chzzk-bot"))
ADMIN_WEBHOOK = os.getenv("ADMIN_DISCORD_WEBHOOK_URL", "").strip()
BROADCAST_WEBHOOK = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
_last_alert = {}
_alert_lock = threading.Lock()

def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)

def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default

def _image_kind(raw):
    """Validate attachment bytes, including truncated and non-image responses."""
    import io
    from PIL import Image
    try:
        with Image.open(io.BytesIO(raw)) as im:
            kind = im.format
            if kind not in ("JPEG", "PNG", "WEBP") or im.width * im.height > 24_000_000:
                raise ValueError("Unsupported X image")
            im.verify()
    except Image.DecompressionBombError as exc:
        raise ValueError("Oversized X image dimensions") from exc
    return {"JPEG": (".jpg", "image/jpeg"), "PNG": (".png", "image/png"),
            "WEBP": (".webp", "image/webp")}[kind]


def _x_image_cache_path(source):
    import hashlib
    return BASE_DIR / "notification_media" / (hashlib.sha256(source.encode()).hexdigest() + ".img")


def _read_x_image_cache(source):
    path = _x_image_cache_path(source)
    try:
        if path.is_symlink() or path.parent.is_symlink() or not 0 < path.stat().st_size <= 8_000_000:
            return None
        raw = path.read_bytes()
        return raw, _image_kind(raw)
    except (OSError, ValueError, SyntaxError):
        return None


def _preserve_x_image(source, raw):
    """Never let cache or low disk space block delivery; retain existing files."""
    import shutil
    import tempfile
    path = _x_image_cache_path(source)
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.is_symlink() or path.is_symlink():
            return
        usage = shutil.disk_usage(path.parent)
        if usage.free - len(raw) < 1024**3 or (usage.used + len(raw)) / usage.total >= .95:
            logging.info("X_MEDIA_CACHE_DEFERRED_DISK_PRESSURE")
            return
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            handle.write(raw)
        temp.replace(path)
    except OSError as exc:
        logging.warning("X_MEDIA_CACHE_WRITE_FAILED reason=%s", type(exc).__name__)
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def _read_selected_fanart_cache(source, paths):
    """Use only an exact URL mapping supplied by the already-eligible post."""
    from fanart_discovery import BASE
    relative = (paths or {}).get(source)
    if not isinstance(relative, str) or not relative.startswith("fanart_candidates/"):
        return None
    try:
        candidate = (BASE / relative).resolve()
        root = (BASE / "fanart_candidates").resolve()
        if root not in candidate.parents or BASE.resolve() not in root.parents:
            return None
        if not 0 < candidate.stat().st_size <= 8_000_000:
            return None
        raw = candidate.read_bytes()
        return raw, _image_kind(raw)
    except (OSError, ValueError, SyntaxError):
        return None


def _collect_x_image_attachments(prepared, cached_media=None):
    """Attach verified X photos, recover cached bytes, and avoid dead image tiles."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from urllib.parse import urlsplit

    candidates = []
    for container in prepared.get("components", []):
        for block in container.get("components", []):
            if block.get("type") != 12:
                continue
            for item in block.get("items", []):
                media = item.get("media", {})
                source = media.get("url", "")
                parsed = urlsplit(source)
                if parsed.scheme == "https" and parsed.hostname == "pbs.twimg.com" and parsed.path.startswith("/media/"):
                    candidates.append((container, block, item, media, source))
                if len(candidates) >= 4:
                    break
            if len(candidates) >= 4:
                break
        if len(candidates) >= 4:
            break
    if not candidates:
        return []

    def fetch(index, source):
        try:
            with requests.get(source, stream=True, timeout=(2, 5), allow_redirects=False) as res:
                res.raise_for_status()
                if not res.headers.get("Content-Type", "").lower().startswith("image/"):
                    raise ValueError("Not an image")
                raw = bytearray()
                for part in res.iter_content(65536):
                    raw.extend(part)
                    if len(raw) > 8_000_000:
                        # Discord may still render a live oversized remote image.
                        return index, None, "oversize"
            raw = bytes(raw)
            kind = _image_kind(raw)
            _preserve_x_image(source, raw)
            return index, (raw, kind), "downloaded"
        except (requests.RequestException, ValueError, OSError, TypeError, SyntaxError) as exc:
            cached = _read_x_image_cache(source)
            if cached is None and cached_media:
                cached = _read_selected_fanart_cache(source, cached_media)
            if cached is not None:
                return index, cached, "recovered"
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            # Only explicit missing media is removed. A CDN failure is NOT
            # proof the underlying post was deleted. Transient failures keep
            # the original URL and all source metadata.
            if status in (404, 410):
                return index, None, "missing"
            logging.warning("X photo fetch failed, retaining original URL: %s", type(exc).__name__)
            return index, None, "unavailable"

    results = {}
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=min(4, len(candidates))) as pool:
        futures = [pool.submit(fetch, index, source)
                   for index, (_, _, _, _, source) in enumerate(candidates)]
        for future in as_completed(futures):
            index, data, status = future.result()
            results[index] = (data, status)
    attachments = []
    missing = {}
    recovered = 0
    for index in sorted(results):
        data, status = results[index]
        container, block, item, media, _ = candidates[index]
        if data is not None:
            raw, (ext, mime) = data
            name = "abyss_x_media_" + str(index) + ext
            media["url"] = "attachment://" + name
            attachments.append((name, raw, mime))
            recovered += status == "recovered"
        elif status == "missing":
            block["items"].remove(item)
            key = id(block)
            missing[key] = (container, block, missing.get(key, (None, None, 0))[2] + 1)
    for container, block, count in missing.values():
        parts = container["components"]
        position = next(i for i, part in enumerate(parts) if part is block)
        notice = {"type": 10, "content": "-# 원본 이미지 확인 불가 · " + str(count) + "장"}
        if block["items"]:
            parts.insert(position + 1, notice)
        else:
            parts[position] = notice
    logging.info("X_MEDIA_DOWNLOAD count=%d success=%d recovered=%d missing=%d elapsed_seconds=%.2f",
                 len(candidates), len(attachments), recovered,
                 sum(entry[2] for entry in missing.values()), time.monotonic() - started)
    return attachments

def _collect_x_video_attachments(prepared):
    """Attach a small X MP4 to Discord for reliable in-app playback.

    Large, rejected, or unavailable videos retain their original remote URL.
    No redirects; no untrusted hosts; bounded downloads and no extra video API.
    """
    import io
    from urllib.parse import urlsplit
    maximum = 5_500_000
    for container in prepared.get("components", []):
        for block in container.get("components", []):
            if block.get("type") != 12:
                continue
            for item in block.get("items", []):
                media = item.get("media") or {}
                source = media.get("url", "")
                parsed = urlsplit(str(source))
                if not (parsed.scheme == "https"
                        and parsed.hostname == "video.twimg.com"
                        and parsed.path.lower().endswith(".mp4")):
                    continue
                started = time.monotonic()
                try:
                    with requests.get(source, stream=True, timeout=(2, 4),
                                      allow_redirects=False) as response:
                        response.raise_for_status()
                        if response.status_code != 200:
                            continue
                        mime = response.headers.get("Content-Type", "").split(";", 1)[0].lower().strip()
                        if mime != "video/mp4":
                            continue
                        length = response.headers.get("Content-Length", "")
                        if length.isdigit() and int(length) > maximum:
                            logging.info("X_VIDEO_ATTACHMENT_SKIP reason=too_large bytes=%s", length)
                            continue
                        raw = bytearray()
                        for chunk in response.iter_content(65536):
                            raw.extend(chunk)
                            if len(raw) > maximum:
                                raise ValueError("video size exceeds Discord small-clip limit")
                    if not raw:
                        continue
                    _preserve_original_media(source, bytes(raw), "video/mp4")
                    name = "abyss_x_video.mp4"
                    media["url"] = "attachment://" + name
                    logging.info("X_VIDEO_ATTACHMENT_READY bytes=%d elapsed_seconds=%.2f",
                                 len(raw), time.monotonic() - started)
                    return [(name, bytes(raw), "video/mp4")]
                except (requests.RequestException, OSError, ValueError, TypeError) as exc:
                    cached = _read_preserved_media(source, maximum, video_only=True)
                    if cached:
                        media["url"] = "attachment://abyss_x_video.mp4"
                        logging.info("X_VIDEO_ATTACHMENT_CACHE_RECOVERED")
                        return [("abyss_x_video.mp4", cached[0], "video/mp4")]
                    logging.info("X_VIDEO_ATTACHMENT_FALLBACK reason=%s", type(exc).__name__)
    return []



def _cafe_media_kind(raw, content_type=""):
    """Recognize image bytes without re-encoding animations, or an MP4 container."""
    import io
    from PIL import Image
    if content_type == "video/mp4":
        if len(raw) < 16 or raw[4:8] != b"ftyp":
            raise ValueError("invalid MP4 header")
        return ".mp4", "video/mp4"
    try:
        with Image.open(io.BytesIO(raw)) as image:
            fmt = image.format
            if image.width * image.height > 24_000_000:
                raise ValueError("oversized image dimensions")
            image.verify()
    except Image.DecompressionBombError as exc:
        raise ValueError("oversized image dimensions") from exc
    kinds = {"JPEG": (".jpg", "image/jpeg"), "PNG": (".png", "image/png"),
             "WEBP": (".webp", "image/webp"), "GIF": (".gif", "image/gif")}
    if fmt not in kinds:
        raise ValueError("unsupported Cafe media")
    return kinds[fmt]



def _preserved_media_path(source):
    import hashlib
    return BASE_DIR / "notification_original_media" / (hashlib.sha256(source.encode()).hexdigest() + ".bin")


def _read_preserved_media(source, maximum, video_only=False):
    path = _preserved_media_path(source)
    try:
        if path.is_symlink() or path.parent.is_symlink() or not 0 < path.stat().st_size <= maximum:
            return None
        raw = path.read_bytes()
        kind = _cafe_media_kind(raw, "video/mp4" if video_only or raw[4:8] == b"ftyp" else "")
        return raw, kind
    except (OSError, ValueError, TypeError, SyntaxError):
        return None


def _preserve_original_media(source, raw, mime):
    """Bounded best-effort cache: never delete existing originals or delay text delivery."""
    import fcntl
    import shutil
    import tempfile
    path = _preserved_media_path(source)
    temporary = None
    try:
        _cafe_media_kind(raw, mime)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.is_symlink() or path.is_symlink():
            return
        with os.fdopen(os.open(path.parent/".lock", os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW, 0o600), "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            if path.is_file() and _read_preserved_media(source, 7_500_000):
                return
            usage = shutil.disk_usage(path.parent)
            if usage.free-len(raw) < 1024**3 or (usage.used+len(raw))/usage.total >= .95:
                return
            total = 0
            for index, item in enumerate(path.parent.glob("*.bin")):
                if index >= 512 or total > 256*1024**2:
                    return
                if item.is_file() and not item.is_symlink():
                    total += item.stat().st_size
            if total+len(raw) > 256*1024**2:
                return
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(raw)
            temporary.replace(path)
    except (OSError, ValueError, TypeError, SyntaxError) as exc:
        logging.info("ORIGINAL_MEDIA_CACHE_DEFERRED reason=%s",type(exc).__name__)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _cafe_cdn_url(source):
    """Only fetch public Naver CDN URLs; never follow arbitrary redirects."""
    from urllib.parse import urlsplit
    try:
        p = urlsplit(str(source))
        host = p.hostname or ""
        return (p.scheme == "https" and not p.username and not p.password
                and p.port in (None, 443)
                and (host.endswith(".pstatic.net") or host.endswith(".vod.naver.com")))
    except ValueError:
        return False


def _download_cafe_media(source, maximum, deadline):
    from urllib.parse import urlsplit
    media_type = ""
    for attempt in range(2):
        if time.monotonic() >= deadline:
            raise ValueError("Cafe media time budget")
        try:
            with requests.get(source, stream=True, timeout=(4, 4), allow_redirects=False,
                              headers={"Referer": "https://cafe.naver.com/",
                                       "User-Agent": "Mozilla/5.0"}) as response:
                if response.status_code != 200:
                    if response.status_code in (408, 500, 502, 503, 504) and attempt == 0:
                        continue
                    raise ValueError("Cafe media HTTP status")
                media_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if not (media_type.startswith("image/") or media_type == "video/mp4"
                        or media_type == "application/octet-stream"):
                    raise ValueError("unexpected Cafe media content type")
                size = response.headers.get("Content-Length", "")
                if size.isdigit() and int(size) > maximum:
                    raise ValueError("Cafe media size")
                raw = bytearray()
                for chunk in response.iter_content(65536):
                    if time.monotonic() >= deadline:
                        raise ValueError("Cafe media time budget")
                    raw.extend(chunk)
                    if len(raw) > maximum:
                        raise ValueError("Cafe media size")
            if not raw:
                raise ValueError("empty Cafe media")
            raw = bytes(raw)
            if media_type == "application/octet-stream" and urlsplit(source).path.lower().endswith(".mp4"):
                media_type = "video/mp4"
            return raw, _cafe_media_kind(raw, media_type)
        except requests.RequestException:
            if attempt:
                raise
    raise ValueError("Cafe media unavailable")


def _collect_cafe_media_attachments(prepared):
    """Attach native Cafe galleries only; preserve banner/profile and text delivery."""
    from concurrent.futures import ThreadPoolExecutor
    deadline = time.monotonic() + 12
    remaining = 7_500_000
    attachments = []
    skipped = 0
    media_errors = (requests.RequestException, OSError, ValueError, TypeError, SyntaxError)

    def fetch(source, limit):
        if limit <= 0:
            raise ValueError("Cafe total size budget")
        try:
            return _download_cafe_media(source, limit, deadline)
        except media_errors:
            cached = _read_preserved_media(source, limit)
            if not cached:
                raise
            logging.info("CAFE_MEDIA_CACHE_RECOVERED")
            return cached

    for container in prepared.get("components", []):
        if container.get("type") != 17:
            continue
        parts = container.get("components", [])
        for block in list(parts):
            if block.get("type") != 12:
                continue
            items = block.get("items", [])
            if not items or not all(item.get("description") == "첨부 이미지" for item in items):
                continue
            keep = []
            # Bounded batches avoid exhausting the shared time budget on serial CDN
            # requests. Keep the original gallery order and total upload size limit.
            with ThreadPoolExecutor(max_workers=4) as executor:
                for offset in range(0, len(items), 4):
                    batch = []
                    for item in items[offset:offset + 4]:
                        media = item.get("media") or {}
                        source = media.get("url", "")
                        future = executor.submit(fetch, source, remaining) if _cafe_cdn_url(source) else None
                        batch.append((item, media, source, future))
                    for item, media, source, future in batch:
                        if future is None:
                            # Preserve the established behavior for other remote image hosts.
                            keep.append(item)
                            continue
                        try:
                            raw, (extension, mime) = future.result()
                            if len(raw) > remaining:
                                raise ValueError("Cafe total size budget")
                            _preserve_original_media(source, raw, mime)
                            name = "abyss_cafe_original_" + str(len(attachments)) + extension
                            media["url"] = "attachment://" + name
                            attachments.append((name, raw, mime))
                            remaining -= len(raw)
                            keep.append(item)
                        except media_errors as exc:
                            skipped += 1
                            logging.info("CAFE_MEDIA_FALLBACK reason=%s", type(exc).__name__)
            block["items"] = keep
            if not keep:
                parts.remove(block)
    if skipped:
        for container in prepared.get("components", []):
            if container.get("type") == 17:
                parts = container.get("components", [])
                index = next((i for i, part in enumerate(parts)
                              if part.get("type") == 10 and "공식 채널" in str(part.get("content", ""))), len(parts))
                parts.insert(index, {"type": 10, "content": "-# 일부 첨부 미디어는 게시글 원문에서 확인해 주세요."})
                break
    logging.info("CAFE_MEDIA_ATTACHMENT_READY count=%d skipped=%d", len(attachments), skipped)
    return attachments


def _role_mention_expectations(payload):
    """Only roles explicitly allowed and rendered in Text Display can be pinged."""
    allowed = payload.get("allowed_mentions") or {}
    roles = [str(r) for r in allowed.get("roles", []) if str(r).isdigit()]
    texts = []
    def visit(items):
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("type") == 10:
                texts.append(str(item.get("content", "")))
            visit(item.get("components") or [])
    visit(payload.get("components") or [])
    content = "\\n".join(texts)
    return [role for role in roles if "<@&" + role + ">" in content]


def _audit_role_mention(response, payload):
    """Verify whether Discord parsed the configured role; never resend to test."""
    expected = _role_mention_expectations(payload)
    allowed = (payload.get("allowed_mentions") or {}).get("roles", [])
    if allowed and not expected:
        logging.warning("DISCORD_ROLE_MENTION_PAYLOAD_INVALID roles_allowed=%d", len(allowed))
        return
    if not expected:
        return  # Reposts and test previews intentionally have no role ping.
    if response.status_code != 200:
        logging.warning("DISCORD_ROLE_MENTION_UNVERIFIED reason=no_message_response http=%s",
                        response.status_code)
        return
    try:
        data = response.json()
    except (ValueError, TypeError):
        logging.warning("DISCORD_ROLE_MENTION_UNVERIFIED reason=invalid_response")
        return
    if not isinstance(data, dict):
        logging.warning("DISCORD_ROLE_MENTION_UNVERIFIED reason=missing_message")
        return
    actual = [str(role) for role in data.get("mention_roles", [])]
    missing = [role for role in expected if role not in actual]
    if missing:
        logging.warning("DISCORD_ROLE_MENTION_MISSING expected=%s actual=%s message_id=%s",
                        ",".join(expected), ",".join(actual), str(data.get("id", "")))
    else:
        logging.info("DISCORD_ROLE_MENTION_RECOGNIZED count=%d message_id=%s",
                     len(expected), str(data.get("id", "")))
    if data.get("flags", 0) & 4096:
        logging.warning("DISCORD_ROLE_MENTION_SUPPRESSED flag=SUPPRESS_NOTIFICATIONS")


def native_gallery_count(message):
    """Counts only source post media, not avatar/banner/fanart.
    Missing response components is unknown rather than zero.
    """
    if not isinstance(message,dict) or not isinstance(message.get("components"),list):
        return None
    def walk(parts):
        count=0
        for part in parts:
            if not isinstance(part,dict): continue
            if part.get("type")==12 and isinstance(part.get("items"),list):
                for item in part["items"]:
                    if (isinstance(item,dict) and item.get("description")=="첨부 이미지"
                            and isinstance(item.get("media"),dict) and item["media"].get("url")):
                        count+=1
            children=part.get("components")
            if isinstance(children,list):count+=walk(children)
        return count
    n=walk(message["components"])
    return n if n<=10 else None


def send_webhook(url, payload, attempts=3):
    """Send once per explicit source event across restarts and concurrent workers.

    The identity is internal-only. In an ambiguous failure the claim is left
    pending for review, never blindly re-sent with duplicate role mentions.
    """
    key = payload.get("_abyss_event_key")
    # Public preview metadata is internal only and must not reach Discord.
    title = payload.get("_abyss_activity_title")
    if "_abyss_activity_title" in payload:
        payload = {k:v for k,v in payload.items() if k != "_abyss_activity_title"}
    if key is None:
        return _send_webhook_transport(url, payload, attempts)
    from discord_event_dedup import claim, update
    if not claim(key):
        return None
    cleaned = {k: v for k, v in payload.items() if k != "_abyss_event_key"}
    try:
        outcome = _send_webhook_transport(url, cleaned, attempts)
        media_check=outcome.pop("media_check",None) if isinstance(outcome,dict) else None
        if media_check is None:
            update(key, "sent", receipt=outcome, public_title=title)
        else:
            update(key, "sent", receipt=outcome, public_title=title, media_check=media_check)
        return outcome
    except requests.ConnectTimeout:
        # The transport only raises ConnectTimeout when no connection succeeded
        # after its bounded retries. Release for a safe future source poll.
        try:
            from discord_event_dedup import release_preconnect
            release_preconnect(key)
        except (OSError, ValueError, TypeError):
            logging.exception("DISCORD_PRECONNECT_RELEASE_FAILED key=%s", key)
        raise
    except Exception:
        # Could have been accepted by Discord before failure or process death.
        try:
            update(key, "uncertain")
        except (OSError, ValueError, TypeError):
            logging.exception("DISCORD_EVENT_UNCERTAIN_LEDGER_UPDATE_FAILED key=%s", key)
        raise


def _fit_optional_media(prepared, original, chosen, native_count, native_bytes):
    """Keep only referenced optional files within the native-first transport budget."""
    if not chosen:
        return None
    group, selected = chosen
    budget = max(0, min(1_500_000, 7_500_000 - native_bytes))
    slots = max(0, 10 - native_count - len(prepared.get("attachments") or []))

    def media_refs(obj):
        if isinstance(obj, dict):
            if isinstance(obj.get("url"), str):
                yield obj
            for value in obj.values():
                yield from media_refs(value)
        elif isinstance(obj, list):
            for value in obj:
                yield from media_refs(value)

    def fallback(kind):
        for box in original.get("components", []):
            parts = box.get("components", [])
            for i, part in enumerate(parts):
                if kind == "profile" and part.get("type") == 9:
                    url = part.get("accessory", {}).get("media", {}).get("url")
                    if url:
                        return url
                if (kind == "banner" and part.get("type") == 10
                        and ("공식 채널" in part.get("content", "") or "OFFICIAL LINKS" in part.get("content", ""))
                        and i + 1 < len(parts)):
                    items = parts[i+1].get("items", [])
                    if items:
                        return items[0].get("media", {}).get("url")
        return None

    kept = {}
    for kind in ("profile", "banner"):
        if kind not in selected:
            continue
        path, _ = selected[kind]
        name = "attachment://abyss_" + kind + path.suffix
        refs = [ref for ref in media_refs(prepared.get("components", [])) if ref["url"] == name]
        if not refs:
            continue  # fanart replaced the optional banner
        try:
            size = path.stat().st_size
            valid = slots > 0 and 0 < size <= budget
            if valid:
                _image_kind(path.read_bytes())
        except (OSError, ValueError, SyntaxError):
            valid = False
        if valid:
            kept[kind] = selected[kind]
            budget -= size
            slots -= 1
            continue
        url = fallback(kind)
        if not url:
            raise ValueError("Optional image has no original fallback")
        for ref in refs:
            ref["url"] = url
        if kind == "banner":
            for box in prepared.get("components", []):
                for part in box.get("components", []):
                    if part.get("type") == 10 and "공식 채널" in part.get("content", ""):
                        part["content"] = part["content"].split("\n-# 🎨 FAN ART ·", 1)[0]
    return (group, kept) if kept else None


def _send_webhook_transport(url, payload, attempts=3):
    """Retry transient HTTP/network failures, respecting Discord retry_after."""
    if not url.startswith("https://"):
        raise ValueError("Invalid Discord webhook URL")
    if payload.get("flags", 0) & 32768:
        separator = "&" if "?" in url else "?"
        url = url + separator + "with_components=true"
    # Discord normally returns 204. wait=true returns the message object, letting
    # us distinguish a visible @role from a role that Discord actually parsed.
    if "wait=" not in url:
        url += ("&" if "?" in url else "?") + "wait=true"
    for attempt in range(attempts):
        delivery_started = time.monotonic()
        try:
            # Internal metadata is stripped before the Discord API request.
            photo_unknown = bool(payload.get('_abyss_photo_unknown'))
            media_incomplete = bool(payload.get('_abyss_media_incomplete'))
            has_video = bool(payload.get('_abyss_has_video'))
            verified_text_only = bool(payload.get('_abyss_verified_text_only'))
            prepared = dict(payload)
            prepared.pop('_abyss_photo_unknown', None)
            prepared.pop('_abyss_media_incomplete', None)
            prepared.pop('_abyss_has_video', None)
            prepared.pop('_abyss_verified_text_only', None)
            detected_at = prepared.pop('_abyss_detected_at', None)
            source_lag_platform = prepared.pop('_abyss_source_platform', None)
            source_lag_time = prepared.pop('_abyss_source_time', None)
            source_collector = prepared.pop('_abyss_source_collector', None)
            original_gallery_count=native_gallery_count(prepared) if source_lag_platform in ("cafe","x-original","x-repost") else None
            source_complete=source_lag_platform=="cafe" and not photo_unknown and not media_incomplete
            original_prepared = prepared
            chosen = None
            selected_urls = None
            # X/Cafe posts with their own photos keep the original official banner.
            # Skip randomized local attachments entirely for those notifications.
            native_post_photo = photo_unknown or has_video
            try:
                from fanart_url_media import has_post_photos
                native_post_photo = native_post_photo or has_post_photos(payload)
                tag = " ".join(c.get("content","") for box in payload.get("components",[]) if box.get("type")==17 for c in box.get("components",[]) if c.get("type")==10)
                native_post_photo = native_post_photo or "YOUTUBE" in tag or ("CHZZK" in tag and "다시보기" in tag)
                # X may list a photo-free item before its photo metadata arrives.
                # Only confirmed original-media absence can authorize fanart.
                if has_x_platform_label(tag) and not verified_text_only:
                    native_post_photo = True
                    logging.info("X_FANART_BLOCKED reason=unverified_media")
            except Exception as exc:
                logging.warning("게시글 이미지 확인 실패: %s", exc)
                native_post_photo = True
            if not native_post_photo and os.getenv("ABYSS_RANDOM_MEDIA", "0").lower() in ("1", "true", "yes"):
                try:
                    from random_media import prepare_payload
                    prepared, chosen = prepare_payload(prepared)
                except Exception as exc:
                    logging.warning("랜덤 이미지 준비 실패, 기존 이미지 사용: %s", exc)
            if not native_post_photo and os.getenv("ABYSS_NOTIFICATION_FANART", "1").lower() not in ("0", "false", "no"):
                try:
                    from fanart_url_media import apply as apply_fanart_urls
                    linked, selected_urls = apply_fanart_urls(prepared)
                    if selected_urls:
                        # Keep 'chosen' so the randomized official profile file is attached.
                        # Fanart replaces only the footer URL, not the profile attachment.
                        prepared = linked
                        logging.info('FANART_SELECTED group=%s source=%s', selected_urls.get('group'), selected_urls.get('banner', ('','',''))[2])
                except Exception as exc:
                    logging.warning("팬아트 링크 선택 실패: %s", exc)
            # Sanitize after all media decorators: they may return the original
            # payload, which still contains internal classification markers.
            import copy
            prepared = copy.deepcopy(prepared)
            for private_key in ("_abyss_photo_unknown","_abyss_has_video","_abyss_verified_text_only"):
                prepared.pop(private_key,None)
            # A curated local fanart image requires a real Discord attachment;
            # using attachment:// without uploading the file leaves a blank card.
            local_fanart = None
            if selected_urls and selected_urls.get("local_path"):
                from fanart_discovery import BASE as fanart_base
                candidate = Path(selected_urls["local_path"]).resolve()
                root = fanart_base.resolve()
                if (root in candidate.parents and candidate.is_file()
                        and candidate.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
                        and 0 < candidate.stat().st_size <= 8_000_000):
                    try:
                        _image_kind(candidate.read_bytes())
                        local_fanart = candidate
                    except (OSError, ValueError, SyntaxError):
                        logging.warning("FANART_LOCAL_CORRUPT")
                if local_fanart is None:
                    # Do not send an invalid dangling attachment reference.
                    logging.warning("FANART_LOCAL_INVALID; restoring original footer")
                    prepared = copy.deepcopy(original_prepared)
                    selected_urls = None
                    chosen = None
            x_photos = _collect_x_image_attachments(
                prepared, (selected_urls or {}).get("cached_media"))
            x_videos = _collect_x_video_attachments(prepared)
            cafe_media = _collect_cafe_media_attachments(prepared) if source_lag_platform == "cafe" else []
            # Native-media and video notices keep their official-only footer.
            # Optional image attachments must not crowd out the original post.
            original_bytes = sum(len(data) for _, data, _ in x_photos + x_videos + cafe_media)
            if local_fanart:
                original_bytes += local_fanart.stat().st_size
            if (chosen is None and original_bytes < 7_500_000
                    and os.getenv("ABYSS_RANDOM_MEDIA", "0").lower() in ("1", "true", "yes")):
                try:
                    from random_media import prepare_official_payload
                    prepared, chosen = prepare_official_payload(
                        prepared, allow_banner=not bool(selected_urls),
                        max_bytes=min(1_500_000, 7_500_000 - original_bytes))
                except Exception as exc:
                    logging.warning("공식 이미지 준비 실패, 기존 이미지 사용: %s", exc)
            chosen = _fit_optional_media(
                prepared, original_prepared, chosen,
                len(x_photos) + len(x_videos) + len(cafe_media) + int(bool(local_fanart)),
                original_bytes)
            if chosen or x_photos or x_videos or cafe_media or local_fanart:
                from contextlib import ExitStack
                import io
                with ExitStack() as stack:
                    uploaded = {}
                    offset = 0
                    if chosen:
                        group, selected = chosen
                        for i, kind in enumerate(k for k in ("profile", "banner") if k in selected):
                            path = selected[kind][0]
                            mime = ("image/png" if path.suffix.lower() == ".png"
                                    else "image/webp" if path.suffix.lower() == ".webp" else "image/jpeg")
                            uploaded[f"files[{i}]"] = ("abyss_" + kind + path.suffix,
                                                       stack.enter_context(path.open("rb")), mime)
                        offset = len(selected)
                    for i,(filename,data,mime) in enumerate(x_photos):
                        uploaded[f"files[{i+offset}]"] = (filename,io.BytesIO(data),mime)
                    for i,(filename,data,mime) in enumerate(x_videos):
                        uploaded[f"files[{i+offset+len(x_photos)}]"] = (filename,io.BytesIO(data),mime)
                    for i,(filename,data,mime) in enumerate(cafe_media):
                        uploaded[f"files[{i+offset+len(x_photos)+len(x_videos)}]"] = (filename,io.BytesIO(data),mime)
                    if local_fanart:
                        extension = local_fanart.suffix.lower()
                        mime = ("image/png" if extension == ".png" else
                                "image/webp" if extension == ".webp" else "image/jpeg")
                        filename = "abyss_notification_fanart" + extension
                        uploaded[f"files[{offset + len(x_photos) + len(x_videos) + len(cafe_media)}]"] = (
                            filename, stack.enter_context(local_fanart.open("rb")), mime)
                    http_started=time.time()
                    response = requests.post(url, data={"payload_json": json.dumps(prepared, ensure_ascii=False)},
                                             files=uploaded, timeout=35)
            else:
                http_started=time.time()
                response = requests.post(url, json=prepared, timeout=12)
            http_finished=time.time()
            # A 5xx response does not prove the Discord write failed. Retrying
            # could create a second message or ping users twice. Fail closed:
            # the caller retains its pre-send claim as uncertain for review.
            if response.status_code in (500, 502, 503, 504):
                logging.warning("DISCORD_DELIVERY_UNCERTAIN_HTTP status=%d; automatic_retry_blocked",
                                response.status_code)
                try:
                    from delivery_review import record
                    record(payload, "HTTP_" + str(response.status_code))
                except (OSError, ValueError, TypeError) as exc:
                    logging.warning("Delivery review journal unavailable: %s", type(exc).__name__)
                response.raise_for_status()
                raise requests.HTTPError("Ambiguous Discord 5xx delivery")
            if response.status_code != 429:
                response.raise_for_status()
                try:
                    from delivery_latency import record_stages
                    record_stages(source_lag_platform,source_lag_time,detected_at,http_started,http_finished)
                except (OSError,ValueError,TypeError,ImportError):
                    logging.warning("DISCORD_STAGE_METRICS_UNAVAILABLE")
                if selected_urls:
                    try:
                        from fanart_url_media import mark_delivered as mark_fanart_delivered
                        mark_fanart_delivered(selected_urls)
                    except Exception as exc:
                        logging.warning("팬아트 사용 기록 저장 실패: %s", exc)
                if chosen:
                    try:
                        from random_media import mark_delivered
                        group, local_selection = chosen
                        # An attributed X fanart gallery replaces the random
                        # footer banner. Record only images actually shown,
                        # not a hidden local banner attachment.
                        if selected_urls:
                            local_selection = {key: value for key, value in local_selection.items()
                                               if key != "banner"}
                        if local_selection:
                            mark_delivered(group, local_selection)
                    except Exception as exc:
                        logging.warning("최근 랜덤 이미지 기록 실패: %s", exc)
                _audit_role_mention(response, prepared)
                # Only a confirmed HTTP success contributes to source-to-Discord timing.
                try:
                    if source_lag_platform and source_lag_time:
                        from delivery_latency import record_source_lag
                        record_source_lag(source_lag_platform, source_lag_time)
                        if source_lag_platform in ("x-original","x-repost") and source_collector in ("bluebird","legacy"):
                            record_source_lag(source_lag_platform+"-"+source_collector, source_lag_time)
                except (OSError, ValueError, TypeError) as exc:
                    logging.warning("DISCORD_SOURCE_LAG_UNAVAILABLE reason=%s", type(exc).__name__)
                logging.info("DISCORD_WEBHOOK_DELIVERED attempt=%d elapsed_seconds=%.2f files=%d",
                             attempt + 1, time.monotonic() - delivery_started,
                             len(x_photos) + len(x_videos) + len(cafe_media) + (len(chosen[1]) if chosen else 0) + (1 if local_fanart else 0))
                if time.monotonic() - delivery_started > 15:
                    logging.warning("DISCORD_DELIVERY_SLOW elapsed_seconds=%.2f x_photos=%d x_videos=%d",
                                    time.monotonic() - delivery_started, len(x_photos), len(x_videos))
                # Best-effort, privacy-safe timing; telemetry must never block alerts.
                try:
                    from delivery_latency import record_transport
                    record_transport(time.monotonic() - delivery_started,
                                     len(x_photos) + len(x_videos) + len(cafe_media)
                                     + (len(chosen[1]) if chosen else 0) + (1 if local_fanart else 0))
                except (ImportError, OSError, ValueError, TypeError) as exc:
                    logging.warning("DISCORD_LATENCY_METRICS_UNAVAILABLE reason=%s",
                                    type(exc).__name__)
                # Keep the existing transport acknowledgement; no extra request.
                try:
                    message=response.json()
                    if isinstance(message,dict):
                        fields=("id","channel_id","webhook_id")
                        if all(isinstance(message.get(k),str) and message[k].isdigit() for k in fields):
                            receipt={k:message[k] for k in fields}
                            if original_gallery_count is not None and (source_complete or original_gallery_count>0):
                                receipt["media_check"]={"expected":original_gallery_count,"received":native_gallery_count(message),"source_complete":source_complete}
                            return receipt
                except (ValueError,TypeError,AttributeError):
                    pass
                return
            if attempt == attempts - 1:
                response.raise_for_status()
            if response.status_code == 429:
                try:
                    delay = float(response.json().get("retry_after", 1))
                except (ValueError, TypeError, AttributeError):
                    delay = 1.0
            else:
                delay = 2 ** attempt
            time.sleep(min(max(delay, 0.5), 30))
        except requests.ReadTimeout:
            # Discord may have accepted the post even when its response was lost.
            # Blind retry could ping members twice; leave it unread for operator review.
            logging.warning("Discord response timed out; delivery uncertain, suppressing immediate retry")
            try:
                from delivery_review import record
                record(payload, "ReadTimeout")
            except (OSError, ValueError, TypeError) as exc:
                logging.warning("Delivery review journal unavailable: %s", type(exc).__name__)
            raise
        except requests.ConnectTimeout:
            # No TCP connection was established, so a retry is safe.
            if attempt == attempts - 1:
                raise
            time.sleep(min(2 ** attempt + random.random(), 15))
        except requests.ConnectionError:
            # The connection may have dropped after Discord accepted the post.
            # Do not blindly resend a role mention.
            logging.warning("Discord connection lost; delivery uncertain, suppressing retry")
            try:
                from delivery_review import record
                record(payload, "ConnectionError")
            except (OSError, ValueError, TypeError) as exc:
                logging.warning("Delivery review journal unavailable: %s", type(exc).__name__)
            raise

_ERROR_IMAGES = {
    "hanayo": ("하나요 히요리", "error_hanayo.png", "image/png"),
    "sakihane": ("사키하네 후야", "error_sakihane.webp", "image/webp"),
}


def _error_creator(service):
    """Use exact service identity, never a substring of exception text."""
    from creator_groups import CHZZK_GROUPS, YOUTUBE_GROUPS, CAFE_MENU_GROUPS
    exact = {"X RSS": "hanayo", "후야 X RSS": "sakihane",
             "히요리 이미지 분석": "hanayo", "clip_collection": "hanayo",
             "CHZZK replay": "hanayo", "치지직 다시보기": "hanayo"}
    if service in exact:
        return exact[service]
    for prefix, mapping in (("치지직 ", CHZZK_GROUPS),
                            ("YouTube ", YOUTUBE_GROUPS),
                            ("네이버 카페 ", CAFE_MENU_GROUPS)):
        if service.startswith(prefix):
            return mapping.get(service[len(prefix):])
    return None


def _error_platform(service):
    """Public labels only; never publish identifiers or exception details."""
    if service.startswith("네이버 카페"):
        return "네이버 카페"
    if service.startswith("YouTube") or service == "유튜브":
        return "YouTube"
    if service in ("X RSS", "후야 X RSS", "X 스페이스"):
        return "X"
    if service in ("CHZZK replay", "치지직 다시보기"):
        return "치지직 다시보기"
    if service.startswith("치지직"):
        return "치지직"
    if service == "clip_collection":
        return "치지직 클립"
    if service == "히요리 이미지 분석" or service.startswith("fanart"):
        return "팬아트"
    return "봇 운영"


def _error_operation(service, phase=None):
    """Describe the affected operation without exposing raw service identifiers."""
    platform = _error_platform(service)
    if platform == "YouTube" and phase in ("fetch", "delivery"):
        return "🔴 YOUTUBE · " + ("RSS 영상 수집 실패" if phase == "fetch" else "영상 알림 처리 실패")
    return {
        "네이버 카페": "🟢 NAVER CAFE · 게시물 처리 실패",
        "YouTube": "🔴 YOUTUBE · 영상 처리 실패",
        "X": X_PLATFORM_LABEL + " · 게시물 처리 실패",
        "치지직 다시보기": "🟢 CHZZK · 다시보기 처리 실패",
        "치지직": "🟢 CHZZK · 방송 알림 처리 실패",
        "치지직 클립": "🟢 CHZZK · 클립 처리 실패",
        "팬아트": "팬아트 · 처리 실패",
    }.get(platform, "봇 운영 · 처리 실패") if service != "X 스페이스" else X_PLATFORM_LABEL + " · 스페이스 처리 실패"


def _error_reason(error):
    """Only publish allowlisted error categories, never raw exception messages."""
    if isinstance(error, (requests.Timeout, TimeoutError)):
        return "응답 시간 초과"
    if isinstance(error, requests.ConnectionError):
        return "연결 오류"
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(error, requests.HTTPError) and type(status) is int:
        if status == 401:
            return "인증 실패 (HTTP 401)"
        if status == 403:
            return "접근 거부 (HTTP 403)"
        if status == 429:
            return "요청 제한 (HTTP 429)"
        if 500 <= status <= 599:
            return f"서버 응답 오류 (HTTP {status})"
        if 400 <= status <= 499:
            return f"HTTP 요청 오류 ({status})"
    if isinstance(error, PermissionError):
        return "파일 접근 권한 오류"
    if isinstance(error, FileNotFoundError):
        return "필요한 파일 없음"
    if isinstance(error, (ValueError, TypeError)):
        return "데이터 또는 설정 오류"
    return "원인 확인 필요"


def _send_error_alert(url, service, group, error, *, phase=None):
    """Use exactly the live notification route, without pings or raw errors."""
    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
    names = {"hanayo": "도리야! 오류가 났어요~", "sakihane": "바쿠야! 오류가 났어요~"}
    subject = names.get(group, "어비스봇에 오류가 났어요~")
    payload = {
        "content": f"{subject}\n-# {_error_operation(service, phase)} ({_error_reason(error)})",
        "allowed_mentions": {"parse": []},
    }
    uploaded = None
    if group in _ERROR_IMAGES:
        _, filename, mime = _ERROR_IMAGES[group]
        try:
            raw = Path(__file__).with_name(filename).read_bytes()
            if not 0 < len(raw) <= 2_000_000:
                raise ValueError("invalid error image size")
            _, actual_mime = _image_kind(raw)
            if actual_mime != mime:
                raise ValueError("invalid error image format")
            payload["attachments"] = [{"id": 0, "filename": filename}]
            uploaded = {"files[0]": (filename, raw, mime)}
        except (OSError, ValueError, SyntaxError):
            logging.warning("ERROR_IMAGE_UNAVAILABLE group=%s", group)
    parsed = urlsplit(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query["wait"] = "true"
    # Keep the live route's thread_id unchanged.
    target = urlunsplit(parsed._replace(query=urlencode(query)))
    # Only retry a definite rate-limit rejection; never blindly retry ambiguous
    # network timeouts or 5xx responses that may already have created a message.
    for attempt in range(2):
        if uploaded:
            response = requests.post(target, data={"payload_json": json.dumps(payload, ensure_ascii=False)},
                                     files=uploaded, timeout=15)
        else:
            response = requests.post(target, json=payload, timeout=15)
        if response.status_code == 429 and attempt == 0:
            try:
                delay = float(response.json().get("retry_after", 1))
            except (ValueError, TypeError, AttributeError):
                delay = 1
            time.sleep(min(max(delay, .5), 30))
            continue
        response.raise_for_status()
        # The normal route can be a webhook channel or an explicit thread.
        # Verify a Discord receipt when a thread is explicitly selected.
        if query.get("thread_id"):
            message = response.json()
            if str(message.get("channel_id")) != query["thread_id"]:
                raise ValueError("Error alert destination mismatch")
        return


def warn_failure(service, failures, error, *, creator=None, phase=None):
    """Send brief error notices to the same route as live notifications."""
    logging.warning("%s failure #%s: %s", service, failures, error)
    group = creator or _error_creator(service)
    minimum = 1 if group in _ERROR_IMAGES else 3
    if failures < minimum or not BROADCAST_WEBHOOK.startswith("https://"):
        return
    now = time.monotonic()
    with _alert_lock:
        if now - _last_alert.get(service, -100000) < 3600:
            return
        _last_alert[service] = now
    try:
        if phase is None:
            _send_error_alert(BROADCAST_WEBHOOK, service, group, error)
        else:
            _send_error_alert(BROADCAST_WEBHOOK, service, group, error, phase=phase)
    except Exception as exc:
        # Requests errors can include the private webhook URL.
        logging.warning("오류 알림 전송 실패: %s", type(exc).__name__)
