"""Admin-uploaded images, independent of all automatic collection indexes."""
import hashlib
import io
import json
import os
import re
import random
import logging
import shutil
import tempfile
import time
from pathlib import Path
from PIL import Image, ImageOps

GROUPS = ("hanayo", "sakihane")
KINDS = ("profile", "notification", "guild", "hub")
MAX_UPLOAD = 8_000_000
MAX_STORED = 1_200_000
MAX_PER_KIND = 200
SHA = re.compile(r"[a-f0-9]{64}")

def _folder(root, group, kind):
    if group not in GROUPS or kind not in KINDS:
        raise ValueError("invalid category")
    base = Path(root).resolve()
    folder = base / "manual_uploads" / group / kind
    if not folder.resolve().is_relative_to(base):
        raise ValueError("invalid upload storage")
    return folder

def _atomic(path, data):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)

def entries(root, group, kind):
    folder = _folder(root, group, kind)
    result = []
    for meta in folder.glob("*.json"):
        try:
            if not SHA.fullmatch(meta.stem) or meta.is_symlink():
                continue
            data = json.loads(meta.read_text("utf-8"))
            path = folder / (meta.stem + ".jpg")
            if (not isinstance(data, dict) or data.get("sha256") != meta.stem
                    or path.is_symlink() or not path.is_file()
                    or not 0 < path.stat().st_size <= MAX_STORED):
                continue
            result.append((path, data))
        except (OSError, ValueError, TypeError):
            continue
    return sorted(result, key=lambda item: (item[1].get("created", 0), item[0].name), reverse=True)

def store(root, group, kind, raw, artist="", source=""):
    folder = _folder(root, group, kind)
    if not 0 < len(raw) <= MAX_UPLOAD:
        raise ValueError("image size limit")
    from fanart_usage import canonical_post, character_mismatch_post
    artist = artist.strip()
    source = source.strip()
    if len(artist) > 60 or not re.fullmatch(r"[\w@ .-]{0,60}", artist):
        raise ValueError("invalid artist")
    if source and (not source.startswith("https://x.com/") or not canonical_post(source)
                   or character_mismatch_post(source)):
        raise ValueError("invalid original X post")
    if kind == "guild" and (not source or not re.fullmatch(r"@[A-Za-z0-9_]{1,15}", artist)):
        raise ValueError("server banner requires original X link and @artist")
    if source and not artist:
        raise ValueError("artist required with source")
    try:
        with Image.open(io.BytesIO(raw)) as original:
            if (original.format not in ("JPEG", "PNG", "WEBP")
                    or getattr(original, "is_animated", False)
                    or original.width * original.height > 20_000_000):
                raise ValueError("unsupported image")
            image = ImageOps.exif_transpose(original).convert("RGB")
            if kind == "guild":
                from guild_server_banner import kind as framing
                if not framing(*image.size) or (group == "sakihane" and image.width / image.height < 1.25):
                    raise ValueError("image does not meet server banner dimensions")
            image.thumbnail((1920, 1920))
            for quality in (90, 80, 65, 45):
                output = io.BytesIO()
                image.save(output, "JPEG", quality=quality, optimize=True)
                data = output.getvalue()
                if len(data) <= MAX_STORED:
                    break
            else:
                raise ValueError("image too large after processing")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("invalid image") from exc
    digest = hashlib.sha256(data).hexdigest()
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder).used / shutil.disk_usage(folder).total >= .95:
        raise ValueError("storage protection threshold")
    path = folder / (digest + ".jpg")
    metadata = folder / (digest + ".json")
    if metadata.exists() and path.exists():
        return digest, False
    if kind in ("guild", "notification"):
        other = "notification" if kind == "guild" else "guild"
        for _, existing in entries(root, group, other):
            if (existing["sha256"] == digest or (source and
                    canonical_post(source) == canonical_post(existing.get("post_url")))):
                raise ValueError("image already assigned to the other banner type")
    if len(entries(root, group, kind)) >= MAX_PER_KIND:
        raise ValueError("category full")
    _atomic(path, data)
    _atomic(metadata, json.dumps({"sha256": digest, "artist": artist or "직접 등록",
                                  "post_url": source, "group": group,
                                  "created": time.time()}, ensure_ascii=False).encode())
    return digest, True

def remove(root, group, kind, digest):
    folder = _folder(root, group, kind)
    if not SHA.fullmatch(digest):
        raise ValueError("invalid image ID")
    (folder / (digest + ".json")).unlink(missing_ok=True)
    # Remove only manually uploaded files; automatic indexes are untouched.
    (folder / (digest + ".jpg")).unlink(missing_ok=True)

HUB_ORIGINAL = "original"
HUB_ROTATION = "hub_rotation.json"
HUB_OVERRIDE = "hub_override.json"


def _hub_state(root):
    try:
        value = json.loads((Path(root) / HUB_ROTATION).read_text("utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def hub_selected_id(root, group, day):
    """Read the persisted selection without triggering rotation from the UI."""
    record = _hub_state(root).get(group)
    if isinstance(record, dict) and record.get("day") == day:
        return record.get("id")
    return None


def _hub_custom_path(root, group, digest):
    if not isinstance(digest, str) or not SHA.fullmatch(digest):
        return None
    folder = _folder(root, group, "hub")
    path = folder / (digest + ".jpg")
    metadata = folder / (digest + ".json")
    try:
        if (not path.is_symlink() and not metadata.is_symlink()
                and 0 < path.stat().st_size <= MAX_STORED
                and json.loads(metadata.read_text("utf-8")).get("sha256") == digest):
            return path
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def set_hub_override(root, group, digest, day):
    """Pin an uploaded image until the next Korean calendar day.

    This is a separate atomic file: the gallery writes it, the hub worker
    only reads it. Automatic daily rotation state remains independent.
    """
    if not _hub_custom_path(root, group, digest):
        raise ValueError("invalid hub image")
    root = Path(root)
    _atomic(root / HUB_OVERRIDE, json.dumps(
        {"group": group, "id": digest, "day": day}).encode())


def hub_override(root, day):
    """Return an active (group, image ID, path), never yesterday's selection."""
    try:
        record = json.loads((Path(root) / HUB_OVERRIDE).read_text("utf-8"))
        if not isinstance(record, dict) or record.get("day") != day:
            return None
        group, digest = record.get("group"), record.get("id")
        if group not in GROUPS:
            return None
        path = _hub_custom_path(root, group, digest)
        if path:
            return group, digest, path
    except (OSError, ValueError, TypeError):
        pass
    return None


def hub_image(root, group, day):
    """One stable random cover per creator's KST day; None is the original.

    New uploads join the next draw, not the currently displayed image.
    A deleted selection is replaced from remaining candidates. Persist the
    daily choice before returning it so normal restarts cannot reroll it.
    """
    root = Path(root)
    _folder(root, group, "hub")
    state = _hub_state(root)
    previous = state.get(group)
    previous = previous if isinstance(previous, dict) else {}
    if previous.get("day") == day:
        selected = previous.get("id")
        if selected == HUB_ORIGINAL:
            return None
        path = _hub_custom_path(root, group, selected)
        if path:
            return path
    custom = {meta["sha256"]: path for path, meta in entries(root, group, "hub")}
    choices = [HUB_ORIGINAL, *custom]
    picked = random.SystemRandom().choice(choices)
    state[group] = {"day": day, "id": picked}
    try:
        root.mkdir(parents=True, exist_ok=True)
        _atomic(root / HUB_ROTATION, json.dumps(state).encode())
    except OSError:
        logging.warning("HUB_COVER_STATE_WRITE_FAILED")
        return _hub_custom_path(root, group, previous.get("id"))
    return custom.get(picked)


def profile_candidates(root, group):
    return [(path, meta["sha256"]) for path, meta in entries(root, group, "profile")]

def guild_candidates(root):
    from guild_server_banner import kind
    result = []
    for group in GROUPS:
        for path, meta in entries(root, group, "guild"):
            try:
                with Image.open(path) as image:
                    framing = kind(*image.size)
                if framing:
                    result.append((path, {**meta, "banner_format": framing, "manual_upload": True}))
            except (OSError, ValueError):
                continue
    return result
