"""X retweet/repost notifications: no mentions, dedicated Discord thread."""
import os
import re
import logging
import time
from urllib.parse import urlsplit,urlunsplit,parse_qsl,urlencode
from discord_v2 import alert
from resilience import send_webhook
from banner_manager import get_banner
from creator_profiles import handle,avatar

THREAD_ID="1566509366591627344"

def is_repost(title, description="", source=""):
    """Recognize repost labels used by Nitter, FxEmbed and RSS mirrors."""
    import re
    t=str(title or "").strip()
    d=str(description or "")
    if re.search(r"^(?:RT by|Retweet(?:ed)? by|Repost(?:ed)? by|Boosted by)\b", t, re.I):
        return True
    if re.search(r"^(?:RT|Retweet|Repost)\s*[:：]", t, re.I):
        return True
    if re.search(r"^(?:RT\s+@|🔁\s*(?:RT\b|Repost\b|@))", t, re.I):
        return True
    if re.search(r"\b(?:retweeted|reposted)\s+by\b", t[:180], re.I):
        return True
    if re.search(r"\b(?:retweeted|reposted)\s+by\b", d[:250], re.I):
        return True
    return False


def original_status_from_feed(url):
    """Resolve a real status author from RSS mirrors, not only x.com links.

    RSS feeds commonly expose the ORIGINAL author's status using a Nitter URL.
    Failure to recognize that URL routed retweets as creator originals.
    """
    import re
    try:
        parsed = urlsplit(str(url or ""))
        hostname = (parsed.hostname or "").lower()
    except ValueError:
        return None
    trusted = (hostname in ("x.com", "www.x.com", "twitter.com",
                            "www.twitter.com", "fxtwitter.com", "www.fxtwitter.com")
               or hostname.startswith("nitter."))
    if parsed.scheme not in ("http", "https") or not trusted:
        return None
    match = re.fullmatch(r"/([A-Za-z0-9_]{1,15})/status/([0-9]+)(?:/)?", parsed.path)
    return match.groups() if match else None


def is_repost_post(post, username):
    """One source of truth for repost routing across Nitter and Fx RSS."""
    from x_post_classification import classify
    kind = classify(post, username)
    if kind == "repost":
        return True
    # Preserve explicit mirror labels when the URL is malformed/omitted.
    return kind == "unknown" and is_repost(
        post.get("rss_title", ""), post.get("rss_description", ""))



def thread_url(webhook):
    p=urlsplit(webhook)
    if p.scheme!="https" or not p.hostname:raise ValueError("Webhook missing")
    query=dict(parse_qsl(p.query,keep_blank_values=True))
    query["thread_id"]=THREAD_ID
    return urlunsplit((p.scheme,p.netloc,p.path,urlencode(query),p.fragment))

_RT_PREFIX = re.compile(r"^\s*(?:🔁\s*)?RT\s+@([A-Za-z0-9_]{1,15})\s*[:：]\s*", re.I)


def _repost_display(group, post):
    """Keep the repost header short and use the verified original status link."""
    owner = {"hanayo": "hanayohiyori", "sakihane": "sakihanehuya"}.get(group, "")
    body = str(post.get("text") or "")
    rss_title = str(post.get("rss_title") or "")
    prefix = _RT_PREFIX.match(body)
    title_prefix = _RT_PREFIX.match(rss_title)
    marker = prefix or title_prefix
    marker_author = marker.group(1) if marker else ""
    candidates = [original_status_from_feed(post.get(field)) for field in ("source_link", "url")]
    originals = [value for value in candidates if value and value[0].casefold() != owner]
    original = next((value for value in originals
                     if marker_author and value[0].casefold() == marker_author.casefold()), None)
    original = original or next(iter(originals), None)
    target = original or next((value for value in candidates if value), None)
    author = original[0] if original else marker_author
    title = "🔁 X 리트윗" + (" · @" + author if author else "")
    if not body.strip() and title_prefix:
        body = rss_title
        prefix = title_prefix
    # Strip only the collector's prefixed attribution; do not remove nested
    # RT text belonging to the actual original or truncate URLs into a title.
    if prefix and (not original or prefix.group(1).casefold() == original[0].casefold()):
        body = body[prefix.end():]
    url = ("https://x.com/%s/status/%s" % target) if target else ""
    return title, body.strip()[:2800], url, target, bool(original)


def _repost_clock(post, detected_at):
    """Use only an authenticated repost-event clock; otherwise show observed time."""
    if post.get("source") == "bluebird-twscraper":
        from delivery_latency import parse_source_time
        # Prefer the bridge's validated epoch. Older bridge events only have RFC2822.
        for value in (post.get("created_at"), post.get("pub_date")):
            parsed = parse_source_time(value)
            if parsed is not None and 2000 <= parsed.year <= 2100:
                stamp = int(parsed.timestamp())
                if stamp <= detected_at + 300:
                    return str(stamp), "리트윗", str(stamp)
    return str(int(detected_at)), "리트윗 감지", ""


def notify(group,post,webhook):
    detected_at = time.time()
    started_total=time.monotonic()
    creator="하나요 히요리" if group=="hanayo" else "사키하네 후야"
    title, body, original_url, match, verified_original = _repost_display(group, post)
    from x_post_media import resolve_media
    # Repost URLs can point to the original author's tweet. Resolve that author
    # from the URL instead of querying the retweeter's account.
    # Prefer the original author's X status even when the feed links to
    # a Nitter mirror. Never attribute the original to the retweeting creator.
    resolved_images=list(post.get("images") or [])
    photo_known=bool(resolved_images)
    video_preview=""
    has_video=False
    if match:
        found,video_preview,has_video,photo_known=resolve_media(
            dict(post,id=match[1]),match[0])
        if found:resolved_images=found
    logging.info("X_REPOST_MEDIA_RESOLVED creator=%s id=%s elapsed_seconds=%.2f",group,post.get("id"),time.monotonic()-started_total)
    display_date, date_label, source_time = _repost_clock(post, detected_at)
    payload=alert("x",creator,get_banner(group),role_id="",title=title,
        body=body,url=original_url,images=resolved_images,media_url=video_preview,date=display_date, date_label=date_label,
        handle=handle(group),avatar=avatar(group),ping=False,
        source_button_label="원문 보기" if verified_original else "리트윗 보기")
    if has_video:
        payload["_abyss_has_video"] = True
    if not photo_known:
        payload["_abyss_photo_unknown"] = True
    if photo_known and not resolved_images and not has_video and not video_preview:
        payload["_abyss_verified_text_only"] = True
    logging.info("X_SEND_MEDIA_GUARD creator=%s post=%s photos=%d video=%s known=%s text_only=%s",
                 group,post.get("id"),len(resolved_images),has_video,photo_known,
                 bool(payload.get("_abyss_verified_text_only")))
    payload["allowed_mentions"]={"parse":[]}
    payload["_abyss_source_platform"] = "x-repost"
    payload["_abyss_source_collector"] = "bluebird" if post.get("source") == "bluebird-twscraper" else "legacy"
    # Fx/Nitter original-author timestamps are not necessarily repost times.
    # Only an authenticated Bluebird repost event has a verified event clock.
    payload["_abyss_detected_at"] = detected_at
    payload["_abyss_source_time"] = source_time
    from x_repost_delivery_ledger import reserve, mark_sent, mark_uncertain
    if not reserve(group, post):
        return {"status": "duplicate_suppressed"}
    started=time.monotonic()
    try:
        send_webhook(thread_url(webhook),payload)
        mark_sent(group, post)
    except Exception as exc:
        # A webhook timeout may occur AFTER Discord accepted the message.
        # Keep the atomic reservation; do not cause an automatic duplicate.
        try:
            mark_uncertain(group, post, type(exc).__name__)
        except (OSError, ValueError, TypeError):
            logging.exception("X_REPOST_UNCERTAIN_LEDGER_WRITE_FAILED")
        raise
    logging.info("X_REPOST_DELIVERED creator=%s id=%s source=%s delivery_seconds=%.2f",group,post.get("id",""),post.get("source","?"),time.monotonic()-started)
    logging.info("X_REPOST_TOTAL creator=%s id=%s elapsed_seconds=%.2f",group,post.get("id"),time.monotonic()-started_total)
    return {"status": "sent"}

