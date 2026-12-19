"""Scheduled fanart candidate collection. Private review queue only, never auto-post."""
import logging
import os
import time
import requests
from datetime import datetime, timezone

_LAST_SUPPLEMENTAL = float("-inf")
_SUPPLEMENTAL_INTERVAL = 7200


def check_fanart():
    from resource_guard import defer_optional
    if defer_optional():
        logging.info("FANART_DISCOVERY_DEFERRED_RESOURCE_PRESSURE")
        return
    global _LAST_SUPPLEMENTAL
    bluebird_ok = False
    # Primary broad search import first; independent searches remain bounded
    # supplemental coverage instead of a required per-cycle dependency.
    try:
        from fanart_fx_search import discover_bluebird
        from fanart_global_sources import update as update_global
        bluebird_result = discover_bluebird()
        bluebird_ok = bluebird_result.get("status") == "ok"
        update_global("bluebird_search", bluebird_result)
        logging.info("FANART_BLUEBIRD_IMPORT result=%s", bluebird_result)
    except (OSError, ValueError, TypeError, requests.RequestException):
        logging.warning("FANART_BLUEBIRD_IMPORT_FAILED; existing queue preserved")
        try:
            from fanart_global_sources import update as update_global
            update_global("bluebird_search", {"status": "unavailable"})
        except (OSError, ValueError, TypeError):
            logging.warning("FANART_GLOBAL_HEALTH_WRITE_FAILED")

    started = time.monotonic()
    supplemental_due = not bluebird_ok or started - _LAST_SUPPLEMENTAL >= _SUPPLEMENTAL_INTERVAL
    if supplemental_due:
        _LAST_SUPPLEMENTAL = started
        try:
            from fanart_fx_rss import run as fetch_profile_feeds
            results = fetch_profile_feeds()
            logging.info("FANART_DISCOVERY_PROFILE elapsed_seconds=%.2f result=%s",
                         time.monotonic() - started, results)
            from fanart_discovery import BASE, write
            groups = {name: {"status": ("unavailable" if value.get("error") else "ok"),
                             "added": int(value.get("added") or 0),
                             "error": str(value.get("error") or "")}
                      for name, value in results.items() if isinstance(value, dict)}
            write(BASE / "fanart_profile_state.json", {
                "checked_at": datetime.now(timezone.utc).isoformat(), "groups": groups})
        except (OSError, ValueError, TypeError, requests.RequestException):
            (logging.info if bluebird_ok else logging.warning)("FANART_SECONDARY_PROFILE_UNAVAILABLE")
    # Search all public authors, not just creator profile feeds.
    # Keep the profile-RSS and optional official-X-API sources as fallbacks.
    if supplemental_due and os.getenv("FANART_FX_SEARCH_ENABLED", "1") == "1":
        try:
            from fanart_fx_search import discover as search_hashtag
            result = search_hashtag()
            logging.info("FANART_DISCOVERY_HASHTAG result=%s", result)
            from fanart_global_sources import update as update_global
            update_global("fx_search", result)
        except (OSError, ValueError, TypeError, requests.RequestException):
            (logging.info if bluebird_ok else logging.warning)("FANART_SECONDARY_FX_UNAVAILABLE; existing queue preserved")
            try:
                from fanart_global_sources import update as update_global
                update_global("fx_search", {"status": "unavailable"})
            except (OSError, ValueError, TypeError):
                logging.warning("FANART_GLOBAL_HEALTH_WRITE_FAILED")

    # Free indexes are supplementary and bounded (once / 2 hours). They may
    # discover new artists, but only verified original X posts with photos
    # enter the same canonical, group:post_id-deduplicated queue.
    if os.getenv("FANART_FREE_INDEX_SEARCH_ENABLED", "1") == "1":
        try:
            from fanart_free_search import discover as search_free_indexes
            free_result = search_free_indexes()
            logging.info("FANART_FREE_INDEX result=%s", free_result)
        except (OSError, ValueError, TypeError, requests.RequestException):
            logging.info("FANART_SECONDARY_FREE_INDEX_UNAVAILABLE; existing queue preserved")

    # Even responding global indexes can miss newer posts. Always run the
    # bounded artist watch to backfill verified authors, including new ones.
    if os.getenv("FANART_ARTIST_WATCH_ENABLED", "1") == "1":
        try:
            from fanart_artist_watch import discover as watch_artists
            logging.info("FANART_DISCOVERY_ARTIST_FALLBACK result=%s", watch_artists())
        except (OSError, ValueError, TypeError, requests.RequestException):
            logging.info("FANART_SECONDARY_ARTIST_UNAVAILABLE; queue preserved")

    # Hard stop on chargeable X-wide fanart search. Existing X notification
    # workers use their own independent settings; only fanart search is disabled.
    if os.getenv("FANART_USE_X_API", "0") == "1":
        logging.warning("FANART_OFFICIAL_X_SEARCH_DISABLED reason=zero_cost_policy")
    try:
        from fanart_global_sources import update as update_global
        update_global("official_x", {"status": "disabled"})
    except (OSError, ValueError, TypeError):
        logging.warning("FANART_GLOBAL_HEALTH_WRITE_FAILED")

    if os.getenv("FANART_CACHE_CANDIDATES", "0") == "1":
        from fanart_candidate_cache import run as cache_candidates
        try:
            from resource_guard import allow_background
            if not allow_background():
                logging.info("FANART_CACHE_DEFERRED_RESOURCE_PRESSURE")
                return
            result = cache_candidates()
            logging.info("FANART_REVIEW_CACHE result=%s", result)
        except Exception:
            logging.exception("FANART_REVIEW_CACHE failed; existing queue preserved")

