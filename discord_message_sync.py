"""Edit an existing Discord message without ever posting a replacement.

Bot-owned messages use the channel PATCH API. Webhook-owned messages require
a matching webhook token; reject credentials for a different webhook.
"""
import json
import logging
import re
import os
from urllib.parse import urlsplit
import requests


def _matching_webhook(channel, message_id, headers, get):
    if not any(os.getenv(name, "").strip() for name in (
            "SERVER_BANNER_INFO_WEBHOOK_URL", "CHZZK_CLIP_WEBHOOK_URL",
            "DISCORD_WEBHOOK_URL")):
        return None, "webhook_credential_missing"
    url = f"https://discord.com/api/v10/channels/{channel}/messages/{message_id}"
    try:
        response = get(url, headers=headers, timeout=10)
        if response.status_code != 200:
            return None, "message_not_readable"
        data = response.json()
        if not isinstance(data, dict):
            return None, "invalid_message"
        webhook_id = str(data.get("webhook_id") or "")
        if not webhook_id.isdigit():
            return None, "non_webhook_author"
        candidates = ("SERVER_BANNER_INFO_WEBHOOK_URL", "CHZZK_CLIP_WEBHOOK_URL",
                      "DISCORD_WEBHOOK_URL")
        for name in candidates:
            configured = os.getenv(name, "").strip()
            parsed = urlsplit(configured)
            if parsed.scheme != "https" or parsed.hostname not in ("discord.com", "discordapp.com"):
                continue
            chunks = parsed.path.strip("/").split("/")
            if len(chunks) == 4 and chunks[0:2] == ["api", "webhooks"]:
                wid, token = chunks[2], chunks[3]
            elif len(chunks) == 5 and chunks[0:3] == ["api", "v10", "webhooks"]:
                wid, token = chunks[3], chunks[4]
            else:
                continue
            if wid == webhook_id and token:
                return f"https://discord.com/api/v10/webhooks/{wid}/{token}/messages/{message_id}", "matching_webhook"
        return None, "webhook_credential_missing"
    except (requests.RequestException, ValueError, TypeError):
        return None, "message_lookup_failed"



def _components_v2_payload(payload):
    """Convert a simple existing-message update into Components V2.

    A message already marked IS_COMPONENTS_V2 cannot be edited with embeds
    or content. Preserve its original message ID and the information supplied.
    """
    parts = []
    text = str(payload.get("content") or "").strip()
    if text:
        parts.append({"type": 10, "content": text[:2000]})
    for embed in payload.get("embeds") or []:
        if not isinstance(embed, dict):
            continue
        caption = []
        if embed.get("title"):
            caption.append("## " + str(embed["title"])[:200])
        if embed.get("description"):
            caption.append(str(embed["description"])[:2000])
        if embed.get("footer") and isinstance(embed["footer"], dict):
            caption.append("-# " + str(embed["footer"].get("text") or "")[:300])
        if caption:
            parts.append({"type": 10, "content": "\n\n".join(caption)[:3500]})
        image = (embed.get("image") or {}).get("url") if isinstance(embed.get("image"), dict) else ""
        if isinstance(image, str) and image.startswith("https://"):
            parts.append({"type": 12, "items": [{"media": {"url": image}}]})
    # Nonempty components, keep at most 35 components per card.
    if not parts:
        raise ValueError("No display content for existing Components V2 message")
    return {"flags": 32768, "components": [{"type": 17, "components": parts[:30]}],
            "allowed_mentions": {"parse": []}}


def _safe_discord_error(result, message_id):
    try:
        error = result.json()
        if isinstance(error, dict):
            code = error.get("code", "unknown")
            # Numeric code only; Discord free-text messages may echo URLs.
            logging.warning("DISCORD_ORIGINAL_REJECTED message=%s http=%s code=%s",
                            message_id, result.status_code,
                            code if isinstance(code, int) else "unknown")
    except (ValueError, TypeError):
        pass


def update_original(channel, message_id, payload, bot_token, *,
                    get=requests.get, patch=requests.patch, files=None):
    """Return status only, never credentials; do not create Discord messages."""
    if not channel.isdigit() or not message_id.isdigit() or not bot_token:
        return "not_configured"
    url = f"https://discord.com/api/v10/channels/{channel}/messages/{message_id}"
    headers = {"Authorization": "Bot " + bot_token}
    # Explicitly set V2 flag and clear legacy fields when converting a message.
    if payload.get("components") and not payload.get("content") and not payload.get("embeds"):
        payload = {**payload, "flags": int(payload.get("flags", 0)) | 32768,
                   "content": None, "embeds": []}
    def edit(target, body, **kwargs):
        if files:
            return patch(target, data={"payload_json": json.dumps(body, ensure_ascii=False)},
                         files=files, timeout=30, **kwargs)
        return patch(target, json=body, timeout=12, **kwargs)

    result = edit(url, payload, headers=headers)
    if result.status_code in (200, 204):
        return "updated"
    if result.status_code == 400 and not files:
        # Most existing user-created information cards are Components V2.
        # Read its flags before trying a second format; never send a new post.
        try:
            original = get(url, headers=headers, timeout=10)
            if original.status_code == 200 and isinstance(original.json(), dict):
                details = original.json()
                if int(details.get("flags") or 0) & 32768:
                    v2 = _components_v2_payload(payload)
                    result = patch(url, headers=headers, json=v2, timeout=12)
                    if result.status_code in (200, 204):
                        logging.info("DISCORD_ORIGINAL_V2_UPDATED message=%s", message_id)
                        return "updated"
        except (requests.RequestException, ValueError, TypeError):
            logging.warning("DISCORD_ORIGINAL_FORMAT_CHECK_FAILED message=%s",message_id)
    if result.status_code not in (403, 404):
        _safe_discord_error(result, message_id)
        return "discord_rejected_" + str(result.status_code)
    webhook_url, reason = _matching_webhook(message_id=message_id, channel=channel,
                                           headers=headers, get=get)
    if not webhook_url:
        logging.warning("DISCORD_ORIGINAL_EDIT_BLOCKED message=%s reason=%s http=%s",
                        message_id, reason, result.status_code)
        return reason
    # Webhook edits require component opt-in just like webhook creates.
    if payload.get("components"):
        webhook_url += ("&" if "?" in webhook_url else "?") + "with_components=true"
    result = edit(webhook_url, payload)
    if result.status_code in (403, 404):
        logging.warning("DISCORD_ORIGINAL_WEBHOOK_EDIT_BLOCKED message=%s http=%s",
                        message_id, result.status_code)
        return "webhook_uneditable"
    result.raise_for_status()
    return "updated"


# Cafe correction path: only the original webhook's message, never POST.
def cafe_webhook_identity(configured):
    from urllib.parse import parse_qs
    import re
    p=urlsplit(configured or "")
    if p.scheme!="https" or p.netloc not in ("discord.com","discordapp.com"): return None
    m=re.fullmatch(r"/api/(?:v\d+/)?webhooks/(\d+)/([A-Za-z0-9._-]+)",p.path)
    if not m: return None
    query=parse_qs(p.query)
    thread=query.get("thread_id",[""])[0]
    if thread and not thread.isdigit(): return None
    return m[1], "https://discord.com/api/v10/webhooks/"+m[1]+"/"+m[2], thread

_CAFE_TAG = "**🟢 NAVER CAFE**"


def _cafe_title_line(value):
    """Return the title from either the original or compact platform row."""
    value = str(value or "")
    if value.startswith(_CAFE_TAG + "\n"):
        value = value[len(_CAFE_TAG)+1:]
    return value if value.startswith("## [") and "\n" not in value else ""


def _cafe_title_in_layout(old, title):
    return (_CAFE_TAG + "\n" if str(old).startswith(_CAFE_TAG + "\n") else "") + title


def _cafe_parts(components,source):
    """Require exactly one matching Cafe title in a single V2 container."""
    if not isinstance(components,list): return None
    boxes=[c for c in components if isinstance(c,dict) and c.get("type")==17]
    if len(boxes)!=1: return None
    parts=boxes[0].get("components")
    if not isinstance(parts,list): return None
    if not any(c.get("type")==10 and str(c.get("content","")).split("\n",1)[0]==_CAFE_TAG for c in parts): return None
    titles=[i for i,c in enumerate(parts) if c.get("type")==10
            and _cafe_title_line(c.get("content")).endswith("]("+source+")")]
    if len(titles)!=1: return None
    return parts,titles[0]

def _cafe_body_index(parts,index):
    if index+1>=len(parts): return None
    row=parts[index+1]
    if row.get("type")!=10: return None
    value=str(row.get("content",""))
    if re.match(r"^<t:\d+:[a-zA-Z]>에 (?:작성됨|수정됨)(?:$| · )", value):
        return None
    if value.startswith(("작성 · ","작성 시간 정보 없음","-# 공식 채널","-# 🎨 FAN ART","## ")):
        return None
    # Merged body/footer is not a known editable layout.
    if "\n작성 · " in value or "\n-# 공식 채널" in value or "\n-# 🎨 FAN ART" in value:
        raise ValueError("merged body")
    return index+1

def _writable_cafe_components(components,attachments):
    """Strip Discord's response-only properties without losing media or buttons."""
    by_url={}
    for a in attachments:
        if not isinstance(a,dict) or not str(a.get("id","")).isdigit() or not a.get("filename"): raise ValueError("attachment identity")
        for key in ("url","proxy_url"):
            if a.get(key): by_url[a[key]]=a["filename"]
    def media(value):
        url=value.get("url")
        # Existing CDN references are already resolved by Discord. Do not\n        # convert retained attachments into upload-only filename references.
        if not isinstance(url,str) or not url.startswith(("https://","attachment://")):
            raise ValueError("media URL")
        if url.startswith("attachment://") and url[13:] not in by_url.values():
            raise ValueError("unverified attachment")
        return {"url":url}
    def clean(c):
        kind=c.get("type")
        fields={10:("content",),14:("divider","spacing"),17:("accent_color","spoiler"),
                9:(),11:("description","spoiler"),12:(),1:(),2:("style","label","url","emoji","disabled")}
        if kind not in fields: raise ValueError("unsupported component")
        out={"type":kind,**{k:c[k] for k in fields[kind] if k in c and c[k] is not None}}
        if kind in (17,9,1): out["components"]=[clean(x) for x in c["components"]]
        if kind==9: out["accessory"]=clean(c["accessory"])
        if kind==11: out["media"]=media(c["media"])
        if kind==12:
            out["items"]=[{"media":media(x["media"]),**{k:x[k] for k in ("description","spoiler") if k in x and x[k] is not None}} for x in c["items"]]
        if kind==2 and (c.get("style")!=5 or not str(c.get("url","")).startswith("https://")):
            raise ValueError("non-link button")
        return out
    return [clean(c) for c in components]

def _cafe_media_identity(components, attachments):
    """Compare retained media by identity, not short-lived CDN signatures."""
    by_name = {}
    for attachment in attachments:
        by_name.setdefault(attachment["filename"], []).append(attachment)
    def key(url):
        if url.startswith("attachment://"):
            matches = by_name.get(url[13:], [])
            if len(matches) != 1:
                raise ValueError("ambiguous attachment")
            url = matches[0]["url"]
        parsed = urlsplit(url)
        if (parsed.scheme == "https" and parsed.hostname in
                ("cdn.discordapp.com", "media.discordapp.net")
                and parsed.path.startswith("/attachments/")):
            return ("discord_attachment", parsed.path)
        return ("external", url)
    def walk(parts):
        result = []
        for part in parts:
            kind = part["type"]
            if kind == 11:
                result.append(("thumbnail", key(part["media"]["url"])))
            elif kind == 12:
                result.extend(("gallery", key(item["media"]["url"]))
                              for item in part["items"])
            elif kind in (17, 9, 1):
                result.extend(walk(part["components"]))
                if kind == 9:
                    result.extend(walk([part["accessory"]]))
        return result
    return walk(_writable_cafe_components(components, attachments))


def _cafe_media_slots(components):
    """Media objects in visual order, including component-only uploads."""
    result = []
    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("media"), dict):
                result.append(node["media"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(components)
    return result


def _discord_attachment_url(url):
    p = urlsplit(str(url or ""))
    return (p.scheme == "https" and p.hostname in ("cdn.discordapp.com", "media.discordapp.net")
            and p.path.startswith("/attachments/"))


def _read_cafe_image(url, get):
    """Fetch only Discord-owned attachment URLs; fail before any PATCH on loss."""
    from resilience import _cafe_media_kind
    if not _discord_attachment_url(url):
        raise ValueError("unsupported attachment origin")
    with get(url, stream=True, timeout=12, allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("attachment download")
        content_type = getattr(response, "headers", {}).get("Content-Type", "")
        content_type = content_type.split(";", 1)[0].lower().strip() if isinstance(content_type, str) else ""
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > 8_000_000:
                raise ValueError("attachment size")
    raw = bytes(data)
    if urlsplit(url).path.lower().endswith(".mp4") and content_type in ("", "application/octet-stream"):
        content_type = "video/mp4"
    extension, mime = _cafe_media_kind(raw, content_type)
    return raw, (extension.lstrip("."), mime)


def _prepare_cafe_uploads(original_components, writable, attachments, get):
    """Discord V2 consumes component uploads, so attachments can be empty.
    Recover the bytes BEFORE editing instead of treating a CDN URL as durable.
    """
    raw_slots = _cafe_media_slots(original_components)
    slots = _cafe_media_slots(writable)
    if len(raw_slots) != len(slots):
        raise ValueError("media layout")
    files = {}
    replaced = set()
    total = 0
    for source, dest in zip(raw_slots, slots):
        url = source.get("url", "")
        candidates = [url, source.get("proxy_url", "")]
        if url.startswith("attachment://"):
            matches = [a for a in attachments if a.get("filename") == url[13:]]
            if len(matches) != 1:
                raise ValueError("ambiguous attachment")
            candidates = [matches[0].get("url"), matches[0].get("proxy_url")]
        if not any(_discord_attachment_url(u) for u in candidates):
            continue  # external images remain unchanged
        data = None
        for candidate in dict.fromkeys(candidates):
            if not _discord_attachment_url(candidate):
                continue
            try:
                data, (ext, mime) = _read_cafe_image(candidate, get)
                break
            except (requests.RequestException, OSError, ValueError):
                continue
        if data is None:
            raise ValueError("original media unavailable")
        total += len(data)
        if total > 20_000_000:
            raise ValueError("attachment total size")
        for a in attachments:
            if a.get("filename") == url.removeprefix("attachment://") and url.startswith("attachment://"):
                replaced.add(str(a["id"]))
            elif any(_discord_attachment_url(v) and urlsplit(v).path == urlsplit(a.get("url","")).path
                     for v in candidates):
                replaced.add(str(a["id"]))
        index = len(files)
        filename = "abyss_cafe_media_" + str(index) + "." + ext
        files["files[%d]" % index] = (filename, data, mime)
        dest["url"] = "attachment://" + filename
    return files, replaced


def _verify_cafe_uploaded_media(expected, actual, get):
    """Prove each upload displays and is readable, not merely a matching URL."""
    from pathlib import PurePosixPath
    left = _cafe_media_slots(expected)
    right = _cafe_media_slots(actual)
    if len(left) != len(right):
        return False
    for old, new in zip(left, right):
        url = old["url"]
        observed = new.get("url", "")
        if url.startswith("attachment://"):
            name = url[13:]
            if not (_discord_attachment_url(observed)
                    and PurePosixPath(urlsplit(observed).path).name == name):
                return False
            # Confirm the new upload is retrievable before accepting the edit.
            try:
                _, (_, mime) = _read_cafe_image(observed, get)
                if mime.startswith("image/") and not (new.get("width") and new.get("height")):
                    return False
            except (requests.RequestException, OSError, ValueError):
                return False
        elif observed != url:
            return False
    return True


def cafe_existing_message(receipt,configured,source,target,*,get=requests.get,patch=requests.patch):
    """Read and edit only the exact known original message, preserving media.
    No POST, new mentions or new fanart selection; preserve component images via fresh uploads.
    """
    identity=cafe_webhook_identity(configured)
    if not identity or not isinstance(receipt,dict): return "identity_unverified"
    wid,base,thread=identity
    mid=receipt.get("id","")
    if receipt.get("webhook_id")!=wid or not isinstance(mid,str) or not mid.isdigit(): return "identity_unverified"
    url=base+"/messages/"+mid+("?thread_id="+thread if thread else "")
    try:
        response=get(url,timeout=10)
        if response.status_code!=200: return "read_"+str(response.status_code)
        original=response.json()
        if (str(original.get("id"))!=mid or str(original.get("webhook_id"))!=wid
                or str(original.get("channel_id"))!=receipt.get("channel_id")
                or not int(original.get("flags",0))&32768):
            return "identity_unverified"
        old=_cafe_parts(original.get("components"),source)
        desired=_cafe_parts(target.get("components"),source)
        if not old or not desired: return "layout_unverified"
        old_parts,oi=old; desired_parts,di=desired
        ob=_cafe_body_index(old_parts,oi); db=_cafe_body_index(desired_parts,di)
        old_body=old_parts[ob]["content"] if ob is not None else ""
        new_body=desired_parts[db]["content"] if db is not None else ""
        new_title = _cafe_title_line(desired_parts[di]["content"])
        same_text = _cafe_title_line(old_parts[oi]["content"])==new_title and old_body==new_body
        incomplete_media = any(_discord_attachment_url(v.get("url"))
                               and not (v.get("width") and v.get("height"))
                               for v in _cafe_media_slots(original.get("components", [])))
        if same_text and not incomplete_media:
            return "unchanged"
        old_parts[oi]["content"]=_cafe_title_in_layout(old_parts[oi]["content"], new_title)
        if ob is not None and db is not None: old_parts[ob]["content"]=new_body
        elif ob is not None: old_parts.pop(ob)
        elif db is not None:
            if len(old_parts)>=10:
                # Preserve both separators when adding a body to an older full
                # card. Only combine the exact adjacent platform/title rows.
                if oi<1 or old_parts[oi-1].get("content")!=_CAFE_TAG:
                    return "layout_unverified"
                old_parts[oi-1]["content"]=_CAFE_TAG+"\n"+new_title
                old_parts.pop(oi)
                oi-=1
            old_parts.insert(oi+1,{"type":10,"content":new_body})
        attachments=original.get("attachments") or []
        writable=_writable_cafe_components(original["components"],attachments)
        try:
            files,replaced=_prepare_cafe_uploads(original["components"],writable,attachments,get)
        except (ValueError,OSError,requests.RequestException):
            logging.warning("CAFE_NOTICE_MEDIA_PRECHECK_FAILED message=%s; no edit",mid)
            return "media_unavailable"
        retained=[{"id":str(a["id"]),"filename":a["filename"],
                   **({"description":a["description"]} if a.get("description") else {})}
                  for a in attachments if str(a["id"]) not in replaced]
        payload={"flags":32768,"components":writable,
                 "allowed_mentions":{"parse":[],"roles":[],"users":[],"replied_user":False}}
        if retained:
            payload["attachments"]=retained+[
                {"id":i,"filename":data[0]} for i,data in enumerate(files.values())]
        edit_url=url+("&" if "?" in url else "?")+"with_components=true"
        if files:
            import json
            result=patch(edit_url,data={"payload_json":json.dumps(payload,ensure_ascii=False)},files=files,timeout=30)
        else:
            result=patch(edit_url,json=payload,timeout=12)
        if result.status_code==200:
            ack=result.json()
            match=_cafe_parts(ack.get("components"),source)
            if str(ack.get("id"))!=mid or not match: return "edit_unverified"
            parts,j=match
            bi=_cafe_body_index(parts,j)
            if _cafe_title_line(parts[j]["content"])!=new_title or (parts[bi]["content"] if bi is not None else "")!=new_body:
                return "edit_unverified"
            actual_ids={str(a.get("id")) for a in ack.get("attachments") or []}
            if not {a["id"] for a in retained}.issubset(actual_ids):
                logging.warning("CAFE_NOTICE_ATTACHMENT_MISMATCH message=%s",mid)
                return "edit_unverified"
            if not _verify_cafe_uploaded_media(payload["components"],ack.get("components") or [],get):
                logging.warning("CAFE_NOTICE_MEDIA_MISMATCH message=%s",mid)
                return "edit_unverified"
            return "updated"
        return "edit_"+str(result.status_code)
    except (requests.RequestException,ValueError,TypeError,KeyError,AttributeError):
        return "edit_unverified"

def cafe_history_receipt(configured,source,bot_token,cache,*,get=requests.get):
    """Recover legacy receipts from one bounded channel read per reconciliation.
    Never guess or search unrelated channels, never send a replacement.
    """
    identity=cafe_webhook_identity(configured)
    if not identity or not bot_token: return None
    wid,base,thread=identity
    try:
        if wid not in cache:
            cache[wid]=[]
            response=get(base,timeout=10)
            if response.status_code!=200: return None
            webhook=response.json()
            channel=thread or str(webhook.get("channel_id",""))
            if str(webhook.get("id"))!=wid or not channel.isdigit(): return None
            response=get("https://discord.com/api/v10/channels/"+channel+"/messages",
                         params={"limit":100},headers={"Authorization":"Bot "+bot_token},timeout=10)
            if response.status_code!=200: return None
            rows=response.json()
            if isinstance(rows,list):
                cache[wid]=[m for m in rows if isinstance(m,dict) and str(m.get("webhook_id"))==wid
                            and str(m.get("channel_id"))==channel and str(m.get("id","")).isdigit()]
        matches=[m for m in cache[wid] if _cafe_parts(m.get("components"),source)]
        if len(matches)!=1: return None
        m=matches[0]
        return {k:str(m[k]) for k in ("id","channel_id","webhook_id")}
    except (requests.RequestException,ValueError,TypeError,KeyError,AttributeError):
        return None

