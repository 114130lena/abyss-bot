"""Local schedule invariants; conflicting claims are not published as facts."""
import logging
from datetime import date, timedelta

def validate_events(events, posted):
    buckets = {}
    for event in events:
        try:
            day = date.fromisoformat(event["date"])
            status = event["status"]
            topic = event["topic"]
            if not posted.date() <= day <= posted.date()+timedelta(days=30):
                continue
            if status not in ("scheduled","break","cancelled","space"):
                continue
            if status == "space" and topic != "x_space":
                continue
            key = (day.isoformat(), "x" if topic=="x_space" else "chzzk")
            buckets.setdefault(key, []).append(event)
        except (KeyError, ValueError, TypeError):
            continue
    output = []
    for key, group in buckets.items():
        statuses = {e["status"] for e in group}
        if len(statuses)>1:
            logging.warning("NOTICE_CONFLICT date=%s platform=%s statuses=%s", *key, sorted(statuses))
            continue
        # Prefer explicit time and existing topic metadata over contextual time-TBD.
        seen = set()
        for event in sorted(group,key=lambda e: (bool(e.get("time")),e.get("confidence")!="contextual"), reverse=True):
            topic = event["topic"]
            if topic in seen or (topic=="unspecified" and seen):
                continue
            seen.add(topic)
            output.append(event)
    return sorted(output,key=lambda e:e["date"])
