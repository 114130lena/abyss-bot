import json
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import time
from pathlib import Path

import requests
from dotenv import load_dotenv
from resilience import send_webhook, warn_failure
from banner_manager import get_banner
from creator_profiles import handle as creator_handle, avatar as creator_avatar
from discord_v2 import alert as unified_alert
from creator_groups import cafe_group, role_for

BASE_DIR = Path("/home/ubuntu/chzzk-bot")
load_dotenv(BASE_DIR / ".env")

CAFE_ID = os.getenv("CAFE_ID", "29424353")
DEFAULT_MENU_ID = os.getenv("CAFE_MENU_ID", "431")
INTERVAL = max(30, int(os.getenv("CAFE_POLL_INTERVAL", "30")))
WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

BOARDS = [
    {
        "menu_id": DEFAULT_MENU_ID,
        "group": cafe_group(DEFAULT_MENU_ID),
        "seen_file": BASE_DIR / "cafe_seen_articles.json",
    },
    {
        "menu_id": "382",
        "group": cafe_group("382"),
        "seen_file": BASE_DIR / "cafe_seen_articles_382.json",
    },
]

session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36",
    "Referer": "https://cafe.naver.com/",
})

last_check = 0.0
_board_failures = {}


class CafeBoardCheckError(RuntimeError):
    """Board-specific warnings already handled by the board poller."""

_local_session = threading.local()


def _request_session():
    """Use isolated HTTP sessions for concurrent board fetches."""
    if threading.current_thread() is threading.main_thread():
        return session
    client = getattr(_local_session, "client", None)
    if client is None:
        client = requests.Session()
        client.headers.update(session.headers)
        _local_session.client = client
    return client



def get_articles(menu_id):
    url = (
        "https://apis.naver.com/cafe-web/cafe-boardlist-api/v1/"
        f"cafes/{CAFE_ID}/menus/{menu_id}/articles"
    )
    response = _request_session().get(url, timeout=15)
    response.raise_for_status()
    data = response.json()
    entries = (data.get("result") or {}).get("articleList") or []
    articles = []

    for entry in entries:
        item = entry.get("item") or {}
        article_id = item.get("articleId")
        if article_id is None or item.get("blindArticle"):
            continue
        # The board-list API may supply a preview image; no extra authenticated scraping.
        image_candidates = [
            item.get("representImage"), item.get("thumbnailImageUrl"), item.get("representImageUrl"),
            item.get("imageUrl"), item.get("thumbnailUrl"),
        ]
        images = []
        for candidate in image_candidates:
            if isinstance(candidate, str) and candidate.startswith("https://") and candidate not in images:
                images.append(candidate)
        articles.append({
            "id": str(article_id),
            "title": item.get("subject") or "제목 없음",
            "author": (item.get("writerInfo") or {}).get("nickName") or "작성자 미상",
            "summary": (item.get("summary") or "").strip(),
            "date": (item.get("writeDate") or item.get("createdAt") or
                     item.get("writeDateTimestamp") or item.get("createdDate") or
                     item.get("regDate") or ""),
            "images": images[:10],
            "url": (
                f"https://cafe.naver.com/f-e/cafes/{CAFE_ID}"
                f"/articles/{article_id}?menuid={menu_id}"
            ),
        })
    return articles



class _CafeHtmlParser(HTMLParser):
    """Extract readable paragraphs and image URLs from public Cafe article HTML."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = []
        self.images = []
        self.media = []
        self.has_video = False
        self.skip = 0

    def _add_media(self, value, video=False):
        if not isinstance(value, str) or not value.strip():
            return False
        try:
            url = urljoin("https://cafe.naver.com/", value.strip())
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                return False
            if video and not parsed.path.lower().endswith(".mp4"):
                return False
        except ValueError:
            return False
        if url not in self.media:
            self.media.append(url)
        if not video and url not in self.images:
            self.images.append(url)
        return True

    def _video_metadata(self, value, depth=0):
        if depth > 6:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if isinstance(item, (dict, list)):
                    self._video_metadata(item, depth+1)
                elif str(key).lower() in ("src", "url", "videourl", "playurl", "source", "sourceurl"):
                    self._add_media(item, video=True)
        elif isinstance(value, list):
            for item in value[:30]:
                self._video_metadata(item, depth+1)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("script", "style"):
            self.skip += 1
        if self.skip:
            return
        if tag in ("br", "p", "div", "li"):
            self.lines.append("\n")
        if tag == "img":
            for key in ("data-original", "data-src", "data-lazy-src", "src"):
                if self._add_media(attrs.get(key, "")):
                    break
        classes = set(str(attrs.get("class") or "").lower().split())
        video_marker = (tag == "video" or any(
            cls.startswith(("se-module-video", "se-video", "se-component-video"))
            for cls in classes))
        if tag == "iframe":
            try:
                iframe = urlsplit(urljoin("https://cafe.naver.com/", attrs.get("src") or ""))
                video_marker = video_marker or bool(iframe.hostname and (
                    iframe.hostname in ("tv.naver.com", "serviceapi.nmv.naver.com", "player.naver.com")
                    or "video" in iframe.path.lower()))
            except ValueError:
                pass
        if tag in ("video", "source"):
            for key in ("data-src", "src"):
                if self._add_media(attrs.get(key, ""), video=True):
                    video_marker = True
        if video_marker:
            self.has_video = True
            for key in ("data-video-url", "data-mp4-url"):
                self._add_media(attrs.get(key, ""), video=True)
            metadata = attrs.get("data-module") or ""
            if 0 < len(metadata) <= 50000:
                try:
                    self._video_metadata(json.loads(metadata))
                except (ValueError, TypeError, RecursionError):
                    pass

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in ("p", "div", "li") and not self.skip:
            self.lines.append("\n")

    def handle_data(self, value):
        if not self.skip:
            self.lines.append(value)

    def get_text(self):
        import re
        result = "".join(self.lines).replace("\xa0", " ")
        result = re.sub(r" *\n *", "\n", result)
        return re.sub(r"\n{3,}", "\n\n", result).strip()


def _article_html(data):
    """Find article content HTML in different Cafe API response envelopes."""
    if isinstance(data, dict):
        for key in ("contentHtml", "contentHTML", "articleContentHtml"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value
        for key in ("article", "result", "message", "content", "data"):
            if key in data:
                found = _article_html(data[key])
                if found:
                    return found
    return ""


def article_detail(article, require_full=False):
    """Try the public article detail API; fall back to the board preview on failure."""
    fallback_text = article.get("summary", "").strip()
    fallback_images = list(article.get("images") or [])[:10]
    article["_cafe_media_known"] = False
    article["_cafe_has_video"] = False
    article["_cafe_video_unresolved"] = False
    article["_cafe_media_overflow"] = False
    try:
        url = f"https://apis.naver.com/cafe-web/cafe-articleapi/v4/cafes/{CAFE_ID}/articles/{article['id']}"
        client = _request_session()
        response = client.get(url, timeout=12)
        # A transient API error must not permanently downgrade a rich post to its preview.
        if response.status_code in (500, 502, 503, 504):
            response = client.get(url, timeout=5)
        response.raise_for_status()
        html = _article_html(response.json())
        if not html:
            raise ValueError("Public article HTML not available")
        parser = _CafeHtmlParser()
        parser.feed(html)
        full_text=parser.get_text()
        if require_full and not full_text.strip(): raise ValueError("Article body unavailable")
        article["_cafe_media_known"] = True
        article["_cafe_has_video"] = parser.has_video
        article["_cafe_video_unresolved"] = parser.has_video and not any(
            urlsplit(value).path.lower().endswith(".mp4") for value in parser.media)
        article["_cafe_media_overflow"] = len(parser.media) > 10
        return full_text or fallback_text, (parser.media or fallback_images)[:10]
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        logging.info("카페 %s 상세 본문 접근 불가; 목록 미리보기 사용: %s",
                     article.get("id"), type(exc).__name__)
        if require_full: raise ValueError("Complete Cafe article unavailable") from None
        return fallback_text, fallback_images


def load_seen(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [str(value) for value in data]
    except FileNotFoundError:
        return None


def save_seen(path, ids):
    path.write_text(
        json.dumps(ids[:100], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def notify(article, role_id, menu_id, group):
    detected_at = time.time()
    role_id = role_for(group)
    creator = "하나요 히요리" if group == "hanayo" else "사키하네 후야"
    title = " ".join(article["title"].split())[:300]
    summary, images = article_detail(article)
    from notice_intelligence import analyze_schedule
    schedule_diagnostics={}
    try:
        schedule_events = analyze_schedule(title, summary, article.get("date", ""),group=group,diagnostics=schedule_diagnostics)
    except Exception:
        logging.exception("카페 공지 분석 실패")
        schedule_events = []
        schedule_diagnostics={"analysis_exception":True}
    display_summary = summary
    if article.get("_cafe_video_unresolved") or article.get("_cafe_media_overflow"):
        display_summary += "\n\n일부 미디어는 게시글 원문에서 확인해 주세요."
    payload = unified_alert(
        "cafe", creator, get_banner(group), role_id,
        title=title, body=display_summary,
        url=article["url"], author=article.get("author", ""),
        board="방송 공지" if str(menu_id) in ("431", "382") else "카페 게시글",
        date=article.get("date", ""), images=images,
        handle=creator_handle(group), avatar=creator_avatar(group), schedule_events=schedule_events)
    if article.get("_cafe_has_video"):
        payload["_abyss_has_video"] = True
    if not article.get("_cafe_media_known"):
        payload["_abyss_photo_unknown"] = True
    if article.get("_cafe_video_unresolved") or article.get("_cafe_media_overflow"):
        payload["_abyss_media_incomplete"] = True
    article_id = str(article.get("id") or "").strip()
    if article_id.isdigit():
        payload["_abyss_event_key"] = "cafe:" + str(menu_id) + ":" + article_id
        payload["_abyss_activity_title"] = title
    else:
        logging.warning("CAFE_DELIVERY_ID_MISSING menu=%s; transport event dedup unavailable",
                        menu_id)
    payload["_abyss_source_platform"] = "cafe"
    payload["_abyss_detected_at"] = detected_at
    payload["_abyss_source_time"] = article.get("date", "")
    send_webhook(WEBHOOK_URL, payload)
    try:
        from notice_intelligence import record_schedule
        record_schedule(group, title, summary, article.get("date", ""), article["url"], events=schedule_events,diagnostics=schedule_diagnostics)
    except Exception:
        logging.exception("카페 일정 추적 오류(알림은 정상 전송)")
    # Optional async analysis cannot delay or duplicate the original notice.
    if str(menu_id) in ("431", "382"):
        try:
            from notice_ai import maybe_enqueue
            maybe_enqueue(group, title, summary, article.get("date", ""),
                          article["url"], schedule_events, schedule_diagnostics)
        except Exception as exc:
            logging.warning("NOTICE_AI_QUEUE_FAILED class=%s", type(exc).__name__)
    logging.info("카페 게시판 %s 새 글 알림 전송: %s", menu_id, article["title"])


def _check_cafe_board(board):
    """One board's failure must not delay or discard another board's posts."""
    menu_id = board["menu_id"]
    articles = get_articles(menu_id)
    if not articles:
        logging.info("카페 게시판 %s 게시글 목록이 비어 있습니다.", menu_id)
        return
    seen = load_seen(board["seen_file"])
    current_ids = [article["id"] for article in articles]
    if seen is None:
        save_seen(board["seen_file"], current_ids)
        logging.info("카페 게시판 %s 초기 설정 완료: 기존 글 %d개", menu_id, len(current_ids))
        return
    seen_set = set(seen)
    new_articles = [article for article in articles if article["id"] not in seen_set]
    new_articles.reverse()
    if new_articles:
        try:
            from recovery_manager import observe_cafe_expected
            observe_cafe_expected(menu_id,new_articles)
        except Exception:
            logging.warning("CAFE_DELIVERY_OBSERVATION_UNAVAILABLE")
    for article in new_articles:
        notify(article, None, menu_id, board["group"])
        seen.insert(0, article["id"])
        seen = seen[:100]
        save_seen(board["seen_file"], seen)
    if not new_articles:
        logging.info("카페 게시판 %s 새 게시글 없음", menu_id)


def check_cafe():
    global last_check
    if time.monotonic() - last_check < INTERVAL:
        return
    if not WEBHOOK_URL.startswith("https://"):
        raise ValueError("DISCORD_WEBHOOK_URL이 설정되지 않았습니다.")
    if not BOARDS:
        return
    errors = []
    with ThreadPoolExecutor(max_workers=min(4, len(BOARDS))) as pool:
        pending = {pool.submit(_check_cafe_board, board): board for board in BOARDS}
        for future in as_completed(pending):
            try:
                future.result()
                _board_failures[pending[future]["menu_id"]] = 0
            except Exception as exc:
                menu_id = pending[future]["menu_id"]
                logging.warning("CAFE_BOARD_FAILURE menu=%s error=%s", menu_id,
                                type(exc).__name__)
                errors.append((menu_id, exc))
                _board_failures[menu_id] = _board_failures.get(menu_id, 0) + 1
                warn_failure("네이버 카페 " + str(menu_id), _board_failures[menu_id], exc)
    last_check = time.monotonic()
    if errors:
        # Both boards have been attempted, including when one failed.
        raise CafeBoardCheckError("Cafe board check failed: " + ",".join(
            str(menu_id) for menu_id, _ in errors)) from errors[0][1]
    try:
        from notice_intelligence import report_source
        report_source("네이버 카페", True)
    except Exception:
        logging.exception("카페 진단 기록 실패")
