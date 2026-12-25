"""Read-only operational checks and conservative cache housekeeping for Abyss."""
import argparse
import json
import os
import shutil
import subprocess
import time
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(os.getenv("BOT_DATA_DIR", "/home/ubuntu/chzzk-bot"))
MEDIA = BASE / "creator_media"
CANDIDATES = MEDIA / "fanart_candidates"
MAX_AGE_DAYS = 45

def service_active(name):
    p = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True, timeout=8)
    return p.returncode == 0 and p.stdout.strip() == "active"

def safe_clean(dry_run=True):
    """Only delete stale, unreferenced candidate cache images; never official or approved art."""
    protected = set()
    for name in ("index.json", "fanart_discovery_queue.json", "fanart_queue.json"):
        p = MEDIA / name
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        def walk(v):
            if isinstance(v, str) and ("fanart_candidates/" in v):
                protected.add(v.split("fanart_candidates/", 1)[1])
            elif isinstance(v, dict):
                for x in v.values(): walk(x)
            elif isinstance(v, list):
                for x in v: walk(x)
        walk(data)
    summary = {"dry_run": dry_run, "candidates": 0, "deleted": 0, "bytes": 0}
    if not CANDIDATES.exists():
        return summary
    now = time.time()
    for path in sorted(CANDIDATES.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
            continue
        if path.is_symlink():
            continue
        relative = str(path.relative_to(CANDIDATES))
        if relative in protected or now - path.stat().st_mtime < MAX_AGE_DAYS * 86400:
            continue
        summary["candidates"] += 1
        if summary["deleted"] >= 100 or summary["bytes"] + path.stat().st_size > 500 * 1024 * 1024:
            break
        summary["bytes"] += path.stat().st_size
        if not dry_run:
            path.unlink()
        summary["deleted"] += 1
    return summary


def _read_dict(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _minutes_since(raw, now=None):
    if not isinstance(raw, str) or not raw:
        return None
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
        current = now or datetime.now(timezone.utc)
        return round(max(0, (current - stamp.astimezone(timezone.utc)).total_seconds()) / 60, 1)
    except (OverflowError, ValueError, TypeError):
        return None


def source_check_summary(state=None, now=None):
    """Use actual poll timestamps; seen-post file ages are not poll health."""
    state = state if state is not None else _read_dict(BASE / "source_health_state.json")
    summary = {}
    for name in ("네이버 카페", "히요리 X", "후야 X"):
        value = state.get(name, {})
        value = value if isinstance(value, dict) else {}
        checked = _minutes_since(value.get("last_check"), now)
        successful = _minutes_since(value.get("last_success"), now)
        try:
            failures = max(0, min(9999, int(value.get("consecutive_failures") or 0)))
        except (ValueError, TypeError):
            failures = 0
        if checked is None:
            status = "unverified"
        elif checked > 30:
            status = "stale"
        elif failures >= 3:
            status = "repeated_failures"
        elif failures:
            status = "retrying"
        elif successful is None:
            status = "no_success_record"
        elif successful > 30:
            status = "stale_success"
        else:
            status = "ok"
        summary[name] = {
            "status": status, "last_check_age_minutes": checked,
            "last_success_age_minutes": successful,
            "consecutive_failures": failures
        }
    return summary


def notice_difference_diagnostics(root, *, limit=80, budget=2.0):
    """Read-only server-side comparison. Only categorical evidence leaves host."""
    from collections import Counter
    from notice_intelligence import (analyze_schedule, _event_signature, _notice_revision,
                                     replay_context_explanation)
    from notice_ai import _verified_event
    root = Path(root)
    report = {"status": "unverified", "sampled": 0, "matched": 0, "different": 0,
              "conflicts": 0, "contextual": 0, "skipped": 0, "errors": 0, "categories": {},
              "recorded_ai_evidence_valid": 0, "recorded_ai_evidence_invalid": 0,
              "exact_revision_preserved": 0, "checked_cases": []}
    path = root / "notice_analysis_evidence.json"
    try:
        if path.is_symlink() or path.stat().st_size > 8 * 1024 * 1024:
            return report
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("version") != 1 or not isinstance(payload.get("notices"), list):
            return report
    except (OSError, ValueError, TypeError, AttributeError):
        return report
    revisions = {}
    try:
        rp = root / "notice_ai_revisions.json"
        if not rp.is_symlink() and rp.stat().st_size <= 8 * 1024 * 1024:
            parsed = json.loads(rp.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                revisions = parsed
    except (OSError, ValueError):
        pass
    limit = max(1, min(80, int(limit)))
    rows = payload["notices"]
    report["bounded"] = len(rows) > limit
    until = time.monotonic() + max(0, min(2.0, float(budget)))
    categories = Counter()
    for row in reversed(rows[-limit:]):
        if time.monotonic() >= until:
            report["bounded"] = True
            break
        if (not isinstance(row, dict) or row.get("truncated") is not False
                or row.get("group") not in ("hanayo", "sakihane")
                or any(not isinstance(row.get(k), str) for k in ("title", "body", "published", "source"))
                or len(row["title"]) >= 300 or len(row["body"]) > 4000
                or not isinstance(row.get("final"), list) or len(row["final"]) > 30
                or any(not isinstance(e, dict) or any(not isinstance(e.get(k),str)
                    for k in ("date","status","topic","time","time_note")) for e in row["final"])):
            report["skipped"] += 1
            continue
        try:
            diag = {}
            actual = analyze_schedule(row["title"], row["body"], row["published"],
                                      group=row["group"], diagnostics=diag)
            if row.get("comparison") == "conflict" or any(diag.get(k) for k in
                    ("conflicting_days","cross_conflicts","missing_publication","analysis_exception")):
                report["sampled"] += 1
                report["conflicts"] += 1
                continue
            old = Counter(map(_event_signature, row["final"]))
            new = Counter(map(_event_signature, actual))
            report["sampled"] += 1
            if old == new:
                report["matched"] += 1
                continue
            if replay_context_explanation(row, actual, payload):
                report["contextual"] += 1
                categories["reproduced_midnight_weekly_context"] += 1
                if len(report["checked_cases"]) < 12:
                    report["checked_cases"].append({"creator": row["group"],
                        "category": "reproduced_midnight_weekly_context",
                        "changed_fields": ["date"], "historical_state_complete": False})
                continue
            report["different"] += 1
            missing = old - new
            extra = new - old
            case = {"creator": row["group"], "missing_facts": sum(missing.values()),
                    "extra_facts": sum(extra.values()), "verified_ai_additions": 0,
                    "invalid_ai_evidence": 0, "exact_revision_preserved": False,
                    "stored_contextual": any(e.get("confidence") == "contextual" for e in row["final"])}
            if sum(missing.values()) == sum(extra.values()) == 1:
                before, after = next(iter(missing)), next(iter(extra))
                case["changed_fields"] = [field for field, a, b in zip(
                    ("date","status","topic","time","time_note"), before, after) if a != b]
            for e in row["final"]:
                signature = _event_signature(e)
                if not missing[signature] or e.get("confidence") != "ai_verified":
                    continue
                verified = _verified_event(e, row["title"], row["body"], row["published"])
                if verified and _event_signature(verified) == signature:
                    report["recorded_ai_evidence_valid"] += 1
                    case["verified_ai_additions"] += 1
                else:
                    report["recorded_ai_evidence_invalid"] += 1
                    case["invalid_ai_evidence"] += 1
            rev = revisions.get(row["group"]+"|"+row["source"], {})
            if isinstance(rev, dict) and rev.get("digest") == _notice_revision(
                    row["group"],row["title"],row["body"],row["published"],row["source"]):
                events = rev.get("events")
                if isinstance(events,list) and all(isinstance(e,dict) for e in events):
                    case["exact_revision_preserved"] = Counter(map(_event_signature,events)) == old
                    report["exact_revision_preserved"] += int(case["exact_revision_preserved"])
            if case["verified_ai_additions"] == case["missing_facts"] and not extra and missing:
                category = "verified_ai_addition_not_extracted"
            elif case["invalid_ai_evidence"]:
                category = "recorded_ai_evidence_needs_review"
            elif missing and extra:
                category = "changed_interpretation"
            elif missing:
                category = "recorded_fact_not_extracted"
            else:
                category = "new_local_candidate"
            categories[category] += 1
            case["category"] = category
            if len(report["checked_cases"]) < 12:
                report["checked_cases"].append(case)
        except Exception:
            report["errors"] += 1
    report["categories"] = dict(categories)
    if report["sampled"] or report["errors"]:
        report["status"] = "observed"
    return report


def component_check_summary():
    """Summarize live disk/cache/clip/banner state without exposing URLs or tokens."""
    from dotenv import load_dotenv
    load_dotenv(BASE / ".env")
    if str(BASE) not in sys.path:
        sys.path.insert(0, str(BASE))
    from health_monitor import snapshot, health_warnings
    raw = snapshot()
    from recovery_manager import local_notice_status, read_local_reliability
    from resource_guard import public_resource_state
    resource = public_resource_state(BASE)
    local_engine = local_notice_status(BASE, resource)
    if resource.get("state") == "normal":
        local_engine["difference_diagnostics"] = notice_difference_diagnostics(BASE)
    else:
        local_engine["difference_diagnostics"] = {"status": "deferred"}
    reliability = read_local_reliability(BASE)
    week = reliability.get("week", {}) if isinstance(reliability, dict) else {}
    # 15-minute observation coverage is not proof of continuous uptime.
    local_observation = {k: week.get(k) for k in ("expected", "observed", "missing", "services")}

    art = raw.get("fanart", {})
    banner = raw.get("banner", {})
    clip = raw.get("clip", {})
    source_groups = art.get("hashtag_search", {})
    artist_groups = art.get("known_artist_fallback", {})
    profile_groups = art.get("profile_feeds", {})
    global_groups = art.get("global_sources", {})
    groups = {}
    for name in ("hanayo", "sakihane"):
        item = art.get(name, {})
        src = source_groups.get(name, {}) if isinstance(source_groups, dict) else {}
        artist = artist_groups.get(name, {}) if isinstance(artist_groups, dict) else {}
        profile = profile_groups.get(name, {}) if isinstance(profile_groups, dict) else {}
        global_status = global_groups.get(name, {}) if isinstance(global_groups, dict) else {}
        global_status = global_status if isinstance(global_status, dict) else {}
        artist = artist if isinstance(artist, dict) else {}
        profile = profile if isinstance(profile, dict) else {}
        groups[name] = {
            "posts": int(item.get("posts") or 0),
            "verified_cached_images": int(item.get("verified_cached_images") or 0),
            "missing_cached_images": int(item.get("missing_cached_images") or 0),
            "hashtag_source_status": str(src.get("status") or "unverified")
                if isinstance(src, dict) else "unverified",
            "hashtag_returned_posts": int(src.get("returned_posts") or 0)
                if isinstance(src, dict) else 0,
            "hashtag_valid_photo_posts": int(src.get("matched") or 0)
                if isinstance(src, dict) else 0,
            "hashtag_new_artists": int(src.get("new_artists") or 0)
                if isinstance(src, dict) else 0,
            "hashtag_added_posts": int(src.get("added") or 0)
                if isinstance(src, dict) else 0,
            "artist_fallback_status": str(artist.get("status") or "unverified"),
            "artist_fallback_checked": int(artist.get("checked") or 0),
            "artist_fallback_successful": int(artist.get("successful") or 0),
            "creator_profile_status": str(profile.get("status") or "unverified"),
            "global_search_status": str(global_status.get("status") or "unverified"),
            "global_search_coverage_verified": bool(global_status.get("coverage_verified", False)),
        }
    return {
        "local_notice_engine": local_engine,
        "local_observation": local_observation,
        "fanart": {
            "groups": groups, "search_age_hours": art.get("search_age_hours"),
            "queue_age_hours": art.get("queue_age_hours"),
        },
        "banner": {
            "enabled": bool(banner.get("bot_rotation_enabled")),
            "legacy_timer_active": banner.get("legacy_timer_active"),
            "total_candidates": banner.get("total_eligible_candidates"),
            "unused_candidates": banner.get("unused_candidates"),
            "vision_enabled": bool(banner.get("vision_enabled")),
            "vision_ready": bool(banner.get("vision_ready")),
        },
        "clip": {
            "configured": bool(clip.get("configured")),
            "state_exists": bool(clip.get("state_exists")),
            "cached_clips": int(clip.get("cached_clips") or 0),
            "collected_age_hours": clip.get("collected_age_hours"),
            "published_age_hours": clip.get("published_age_hours"),
        },
        "spaces": {"configured": bool(raw.get("spaces", {}).get("configured"))},
        "discord_uncertain_deliveries": int(raw.get("discord_uncertain_deliveries") or 0),
        "warning_codes": sorted(health_warnings(raw)),
    }


def delivery_integrity():
    """Read-only unresolved delivery claims and privacy-safe latency."""
    from datetime import datetime, timezone
    records = {}
    stale_pending = {}
    now = datetime.now(timezone.utc)
    for label, filename in (("global", "discord_event_delivery_ledger.json"),
                            ("x_repost", "x_repost_delivery_ledger.json")):
        data = _read_dict(BASE / filename)
        counts = {"pending": 0, "uncertain": 0}
        seen = set()
        stale_pending[label] = 0
        for key, row in data.items():
            if not isinstance(row,dict): continue
            status=row.get("status")
            if label=="x_repost" and status=="needs_review": status="uncertain"
            if status not in counts: continue
            identity=(key.split(":")[1:2],str(row.get("post_id") or key)) if label=="x_repost" else key
            if isinstance(identity,tuple): identity=(tuple(identity[0]),identity[1])
            if identity in seen:
                continue
            seen.add(identity)
            counts[status] += 1
            if status=="pending":
                try:
                    at=datetime.fromisoformat(row.get("at") or row["time"])
                    aged=at.tzinfo is None or (now-at).total_seconds()>=900
                except (ValueError,TypeError,KeyError): aged=True
                stale_pending[label]+=int(aged)
        records[label] = counts
    lag = _read_dict(BASE / "discord_source_delivery_latency.json")
    summaries = {}
    for platform, samples in lag.items():
        if not isinstance(samples, list):
            continue
        values = sorted(x for x in samples if isinstance(x, (int, float))
                        and not isinstance(x, bool) and 0 <= x <= 7*86400)
        if values:
            summaries[platform] = {
                "samples": len(values),
                "p50_seconds": round(values[(len(values)-1)//2], 2),
                "p95_seconds": round(values[max(0, (95*len(values)+99)//100-1)], 2),
            }
    stage_summary={}
    for platform,stages in _read_dict(BASE/"discord_delivery_stages.json").items():
        if not isinstance(stages,dict): continue
        for stage,values in stages.items():
            if not isinstance(values,list): continue
            valid=sorted(v for v in values if type(v) in (int,float) and 0<=v<=7*86400)
            if valid:
                stage_summary.setdefault(platform,{})[stage]={"samples":len(valid),"p50_seconds":round(valid[(len(valid)-1)//2],2),"p95_seconds":round(valid[max(0,(95*len(valid)+99)//100-1)],2)}
    return {"unresolved": records, "stale_pending":stale_pending, "source_to_discord": summaries,"observed_stages":stage_summary}


def bluebird_integrity(now=None):
    """Read bridge freshness without exposing tweets, cookies or secrets."""
    now = time.time() if now is None else now
    path = Path("/home/ubuntu/bluebird-shadow/data/bluebird_bridge_events.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        updated, users = data.get("updated_at"), data.get("users")
        if not isinstance(updated, int) or not isinstance(users, dict):
            raise ValueError("invalid snapshot")
        age = now - updated
        present = all(isinstance(users.get(user), list)
                      for user in ("hanayohiyori", "sakihanehuya"))
        return {"status": "ok" if present and 0 <= age <= 240 else "stale_or_incomplete",
                "snapshot_age_seconds": round(age), "both_creators_present": present}
    except FileNotFoundError:
        return {"status": "missing"}
    except (OSError, ValueError, TypeError, AttributeError):
        return {"status": "invalid"}


def inspect():
    report = {"checked_at": int(time.time()), "services": {}, "files": {}, "disk": {}, "findings": []}
    for service in ("chzzk-bot.service", "abyss-media-refresh.timer"):
        report["services"][service] = service_active(service)
        if not report["services"][service]:
            report["findings"].append("inactive " + service)
    for filename in ("channels.txt", "live_state.json", "x_seen_posts.json", "creator_media/index.json"):
        p = BASE / filename
        exists = p.is_file()
        age = int(time.time() - p.stat().st_mtime) if exists else None
        report["files"][filename] = {"exists": exists, "age_seconds": age}
        if not exists:
            report["findings"].append("missing " + filename)
    usage = shutil.disk_usage(BASE)
    report["disk"] = {"free_bytes": usage.free, "percent_used": round(100 * usage.used / usage.total, 1)}
    if usage.free < 1024 * 1024 * 1024:
        report["findings"].append("less than 1GiB free")
    report["cache"] = safe_clean(dry_run=True)
    report["delivery_integrity"] = delivery_integrity()
    report["bluebird"] = bluebird_integrity()
    if report["bluebird"]["status"] != "ok":
        report["findings"].append("bluebird_" + report["bluebird"]["status"])
    unresolved = report["delivery_integrity"]["unresolved"]
    if sum(sum(x.values()) for x in unresolved.values()):
        report["findings"].append("unresolved_discord_deliveries")
    report["sources"] = source_check_summary()
    # Degrade the diagnostic, not the live service, if a read-only module is
    # unavailable. Do not dump raw exceptions, posts or tokens into Actions.
    try:
        report["components"] = component_check_summary()
    except Exception as exc:
        report["components"] = {"status": "unavailable", "error_type": type(exc).__name__}
        report["findings"].append("component_health_unavailable")
    for name, state in report["sources"].items():
        if state["status"] in ("stale", "repeated_failures", "no_success_record", "stale_success"):
            report["findings"].append("source_health_" + name)
    for name in report.get("components", {}).get("warning_codes", []):
        report["findings"].append("component_" + name)
    return report

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--prune", action="store_true", help="Remove only old unreferenced candidate files")
    args = parser.parse_args()
    report = inspect()
    if args.prune:
        report["cleanup"] = safe_clean(dry_run=False)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report["services"].get("chzzk-bot.service"):
        raise SystemExit(2)
    # Scheduled Actions must fail visibly on a stale Bluebird producer or
    # an ambiguous Discord delivery; never repair by blindly resending.
    if report.get("bluebird", {}).get("status") != "ok":
        raise SystemExit(3)
    if (any(item.get("uncertain", 0) for item in
           report.get("delivery_integrity", {}).get("unresolved", {}).values())
           or any(report.get("delivery_integrity", {}).get("stale_pending", {}).values())):
        raise SystemExit(4)
