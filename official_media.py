"""Append-only public creator image archive; independent of X post collection."""
import hashlib
import io
import logging
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import requests
from PIL import Image

HANDLES = {"hanayo": "HanayoHiyori", "sakihane": "SakihaneHuya"}
FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
MAX_BYTES = 8_000_000
SOURCES = ("youtube", "x")


def _valid_url(url, source, kind):
    if not isinstance(url, str) or len(url) > 3000:
        return False
    try:
        p = urlsplit(url)
        if p.scheme != "https" or p.username or p.password or p.port not in (None, 443):
            return False
    except ValueError:
        return False
    if source == "x":
        prefix = "/profile_images/" if kind == "profile" else "/profile_banners/"
        return p.hostname == "pbs.twimg.com" and p.path.startswith(prefix)
    return source == "youtube" and p.hostname in (
        "yt3.googleusercontent.com", "yt3.ggpht.com", "yt3.google.com")


def x_urls(group):
    """FxEmbed public profile endpoint; no X tokens or extra Bluebird requests."""
    handle = HANDLES[group]
    with requests.get("https://api.fxtwitter.com/2/profile/" + handle,
                      timeout=(5, 8), allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("profile endpoint unavailable")
        data = response.json()
    user = data.get("user")
    if (data.get("code") != 200 or not isinstance(user, dict)
            or str(user.get("screen_name", "")).casefold() != handle.casefold()
            or user.get("protected") is True):
        raise ValueError("unexpected X profile")
    result = {}
    for kind, field in (("profile", "avatar_url"), ("banner", "banner_url")):
        url = user.get(field)
        if _valid_url(url, "x", kind):
            if kind == "profile":
                p = urlsplit(url)
                # Ask for the original rather than the tiny _normal rendition.
                url = urlunsplit(p._replace(path=re.sub(
                    r"_normal(?=\.[A-Za-z0-9]+$)", "", p.path)))
            result[kind] = url
    return result


def archive_candidates(root, group, kind):
    """Return only locally preserved, content-addressed official images."""
    if group not in HANDLES or kind not in ("profile", "banner"):
        return []
    base = Path(root) / "official_archive" / group / kind
    found = {}
    for source in SOURCES:
        folder = base / source
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            try:
                if (path.is_symlink() or not path.is_file()
                        or path.suffix not in FORMATS.values()
                        or not re.fullmatch(r"[a-f0-9]{64}", path.stem)
                        or not 0 < path.stat().st_size <= MAX_BYTES
                        or Path(root).resolve() not in path.resolve().parents):
                    continue
                found.setdefault(path.stem, (path, path.stem))
            except OSError:
                continue
    if kind == "profile":
        from manual_media import profile_candidates
        for path, sha in profile_candidates(root, group):
            found.setdefault(sha, (path, sha))
    return list(found.values())


def _download(url, source, kind):
    if not _valid_url(url, source, kind):
        raise ValueError("untrusted image URL")
    started = time.monotonic()
    with requests.get(url, stream=True, timeout=(5, 8),
                      allow_redirects=False) as response:
        if response.status_code != 200 or not response.headers.get(
                "Content-Type", "").lower().startswith("image/"):
            raise ValueError("image unavailable")
        buf = bytearray()
        for chunk in response.iter_content(65536):
            if time.monotonic() - started > 20 or len(buf) + len(chunk) > MAX_BYTES:
                raise ValueError("image download limit")
            buf.extend(chunk)
    raw = bytes(buf)
    with Image.open(io.BytesIO(raw)) as image:
        ext = FORMATS.get(image.format)
        if not ext or image.width * image.height > 20_000_000:
            raise ValueError("unsupported image")
        image.verify()
    return raw, ext


def add_image(root, group, kind, source, url):
    if group not in HANDLES or kind not in ("profile", "banner") or source not in SOURCES:
        raise ValueError("invalid image category")
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(root)
    if usage.used / usage.total >= .95:
        raise ValueError("storage protection threshold")
    raw, ext = _download(url, source, kind)
    sha = hashlib.sha256(raw).hexdigest()
    for path, existing in archive_candidates(root, group, kind):
        if existing == sha:
            return path, False
    directory = root / "official_archive" / group / kind / source
    directory.mkdir(parents=True, exist_ok=True)
    if root.resolve() not in directory.resolve().parents:
        raise ValueError("archive outside media root")
    target = directory / (sha + ext)
    # Atomic publish; never expose partially written files to notifications.
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
        pending = Path(temp.name)
        try:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            pending.unlink(missing_ok=True)
            raise
    try:
        os.replace(pending, target)
    finally:
        pending.unlink(missing_ok=True)
    return target, True


def refresh(root, youtube_profiles, youtube_banners):
    """Best-effort append; failed/removed remote images never clear candidates."""
    for group in HANDLES:
        urls = {"youtube": {"profile": youtube_profiles.get(group),
                            "banner": youtube_banners.get(group)}}
        try:
            urls["x"] = x_urls(group)
        except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
            logging.warning("OFFICIAL_X_PROFILE_UNAVAILABLE group=%s type=%s",
                            group, type(exc).__name__)
        for source, images in urls.items():
            for kind, url in images.items():
                if not url:
                    continue
                try:
                    _, added = add_image(root, group, kind, source, url)
                    logging.info("OFFICIAL_MEDIA group=%s source=%s kind=%s added=%s",
                                 group, source, kind, added)
                except (requests.RequestException, ValueError, OSError, Image.DecompressionBombError) as exc:
                    logging.warning("OFFICIAL_MEDIA_UNAVAILABLE group=%s source=%s kind=%s type=%s",
                                    group, source, kind, type(exc).__name__)
