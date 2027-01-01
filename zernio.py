"""Small client for the Zernio API (https://docs.zernio.com)."""
import mimetypes
import os
import re
from concurrent.futures import ThreadPoolExecutor

import requests

BASE = os.environ.get("ZERNIO_BASE_URL", "https://zernio.com/api/v1")
TIMEOUT = 180  # publishNow publishes inside the request, so it can be slow

# Character limits of the short-text networks. Longer text is shortened for these only.
LIMITS = {"twitter": 280, "bluesky": 300, "threads": 500, "pinterest": 500, "googlebusiness": 1500,
          "instagram": 2200, "tiktok": 2200, "linkedin": 3000, "telegram": 1024}
# These cannot take a plain image post.
UNSUPPORTED = {"youtube": "needs a video", "whatsapp": "needs message templates"}
# Platforms that can receive the reel-style video (image + sound) made by video.py. YouTube only takes videos,
# so it is skipped for images but works here.
VIDEO_PLATFORMS = ("facebook", "instagram", "tiktok", "youtube", "linkedin", "twitter", "threads", "bluesky", "snapchat", "telegram")
# Platforms that take a 24-hour Story (image only through the API: no caption, no link sticker).
STORY_PLATFORMS = ("facebook", "instagram")


class ZernioError(Exception):
    pass


def _headers(key, extra=None):
    h = {"Authorization": f"Bearer {key}"}
    h.update(extra or {})
    return h


def _json(resp):
    try:
        return resp.json()
    except ValueError:
        return {}


def _check(resp):
    if resp.status_code >= 300:
        data = _json(resp)
        msg = data.get("error") or data.get("message") or resp.text[:300]
        raise ZernioError(f"{resp.status_code}: {msg}")
    return _json(resp)


def list_accounts(key):
    data = _check(requests.get(f"{BASE}/accounts", headers=_headers(key), timeout=30))
    return [{"id": a["_id"], "platform": a.get("platform", ""),
             "name": a.get("username") or a.get("displayName") or a["_id"]}
            for a in data.get("accounts", [])
            if a.get("isActive", True) and a.get("enabled", True)]


def upload_media(key, filename, data):
    ctype = mimetypes.guess_type(filename)[0] or "image/jpeg"
    pre = _check(requests.post(f"{BASE}/media/presign", headers=_headers(key), timeout=30,
                               json={"filename": filename, "contentType": ctype, "size": len(data)}))
    put = requests.put(pre["uploadUrl"], data=data, headers={"Content-Type": ctype}, timeout=TIMEOUT)
    if put.status_code >= 300:
        raise ZernioError(f"File upload failed ({put.status_code})")
    return pre["publicUrl"]


def _units(ch):
    # Emoji and the Unicode bold letters count double on X; counting that way everywhere is safe.
    return 2 if ord(ch) > 0x2FFF else 1


def shorten(text, limit, link=""):
    tail = f"\n\n{link}" if link else ""
    if sum(map(_units, text + tail)) <= limit:
        return text + tail
    room = limit - sum(map(_units, tail)) - 1
    out, used = [], 0
    for ch in text:
        used += _units(ch)
        if used > room:
            break
        out.append(ch)
    cut = "".join(out)
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip() + "…" + tail


def build_payload(accounts, text, link, title, media_url, tiktok_privacy, video=False, pinterest_board="", story=False, media_urls=None):
    """A caption may hold {link}: the website address of the post goes there (and is not added again at the end).
    Platforms with a short limit get the caption without it and the link at the end, as before."""
    short_text = text.replace("{link}", "").rstrip()
    if "{link}" in text:
        text, link_tail = text.replace("{link}", link), ""
    else:
        link_tail = link
    link, link_full = link_tail, link
    platforms = []
    for a in accounts:
        p = {"platform": a["platform"], "accountId": a["id"]}
        limit = LIMITS.get(a["platform"])
        if limit:
            custom = shorten(short_text, limit, link_full)
            full = f"{text}\n\n{link}" if link else text
            if custom != full:
                p["customContent"] = custom
        if a["platform"] == "pinterest":
            p["platformSpecificData"] = {"title": title[:100], **({"link": link} if link else {}),
                                         **({"boardId": pinterest_board} if pinterest_board else {})}
        if video:
            extra = {"facebook": {"contentType": "reel"}, "instagram": {"shareToFeed": True},
                     "youtube": {"title": title[:100], "visibility": "public"}}.get(a["platform"])
            if extra:
                p["platformSpecificData"] = extra
        if story:
            p["platformSpecificData"] = {"contentType": "story"}
        platforms.append(p)
    payload = {"content": f"{text}\n\n{link}" if link else text, "platforms": platforms,
               "mediaItems": [{"type": "video" if video else "image", "url": u} for u in (media_urls or [media_url])], "publishNow": True}
    if tiktok_privacy and any(a["platform"] == "tiktok" for a in accounts):
        payload["tiktokSettings"] = {"privacy_level": tiktok_privacy, "content_preview_confirmed": True,
                                     "express_consent_given": True}
    return payload


def _outcome(resp):
    """Turn a create/retry response into (status, detail, zernio_post_id)."""
    data = _json(resp)
    post = data.get("post") or {}
    post_id = post.get("_id") or ""
    results = data.get("platformResults") or post.get("platforms") or []
    lines = []
    for r in results:
        err = r.get("error") or r.get("errorMessage")
        lines.append(f"{r.get('platform')}: {r.get('status', '?')}" + (f" ({err})" if err else ""))
    detail = "; ".join(lines)
    if resp.status_code == 207:
        state = post.get("status")
        status = {"partial": "partial", "failed": "failed", "scheduled": "pending"}.get(state, "partial")
    elif resp.status_code == 202:
        status = "pending"
    elif resp.status_code < 300:
        status = "sent"
    else:
        status = "failed"
        detail = f"{resp.status_code}: {data.get('error') or data.get('message') or resp.text[:300]}"
    return status, detail or data.get("message", ""), post_id


# Well-known employers tagged (blue @mentions) on America Jobs LinkedIn posts, like Saudi Recruitment Firm.
# Zernio resolves at most 10 company *URL* mentions per post, so we resolve each company once to its
# @[Name](urn:li:organization:ID) markup (published exactly as written, no lookup) and cache it.
JOB_MENTION_COMPANIES = (
    "google", "microsoft", "amazon", "apple", "meta", "netflix", "salesforce", "adobe", "oracle", "ibm",
    "intel-corporation", "cisco", "nvidia", "uber-com", "airbnb", "spotify", "shopify", "zoom", "slack",
    "linkedin", "indeed", "glassdoor", "ziprecruiter", "databricks", "snowflake", "hubspot", "canva", "figma",
    "openai", "anthropic", "deloitte", "accenture", "kpmg", "ey", "pwc", "jpmorganchase",
)


def _mention_format(data):
    """Find an @[Name](urn:li:...) string anywhere in a resolve response."""
    if isinstance(data, str):
        return data if data.startswith("@[") and "urn:li:" in data else ""
    if isinstance(data, dict):
        for v in data.values():
            found = _mention_format(v)
            if found:
                return found
    if isinstance(data, list):
        for v in data:
            found = _mention_format(v)
            if found:
                return found
    return ""


def resolve_mention(key, account_id, slug):
    """Resolve one LinkedIn company slug to @[Name](urn:li:organization:ID) markup, or ''."""
    try:
        data = _check(requests.get(f"{BASE}/accounts/{account_id}/linkedin-mentions", headers=_headers(key),
                                   timeout=30, params={"url": f"https://www.linkedin.com/company/{slug}"}))
    except Exception:
        return ""
    return _mention_format(data)


def job_mentions(key, account_id, cache):
    """(mention line, updated cache) with 30+ blue company mentions for a job post.

    cache maps slug -> mention markup and is persisted by the caller, so resolving
    only happens the first time. Companies that do not resolve are skipped."""
    cache = dict(cache or {})
    missing = [s for s in JOB_MENTION_COMPANIES if s not in cache]
    if missing and key and account_id:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for slug, markup in zip(missing, pool.map(lambda s: resolve_mention(key, account_id, s), missing)):
                if markup:
                    cache[slug] = markup
    marks = [cache[s] for s in JOB_MENTION_COMPANIES if cache.get(s)]
    if len(marks) < 10:  # resolution unavailable: URL form, capped at Zernio's 10-per-post limit
        marks = [f"@[https://www.linkedin.com/company/{s}]" for s in JOB_MENTION_COMPANIES[:10]]
    return " ".join(marks), cache


def _strip_mentions(payload):
    """Same payload with mention markup reduced to plain company names (fallback)."""
    import copy
    out = copy.deepcopy(payload)

    def plain(text):
        text = re.sub(r"@\[([^\]]+)\]\((?:urn:li:[^)]+|https?://[^)]+)\)", r"\1", text or "")
        return re.sub(r"@\[https?://www\.linkedin\.com/company/([^\]]+)\]", r"\1", text)

    out["content"] = plain(out.get("content", ""))
    for p in out.get("platforms", []):
        if p.get("customContent"):
            p["customContent"] = plain(p["customContent"])
    return out


def create_post(key, payload, idempotency_key):
    resp = requests.post(f"{BASE}/posts", json=payload, timeout=TIMEOUT,
                         headers=_headers(key, {"Idempotency-Key": idempotency_key}))
    if resp.status_code >= 300 and "mention" in resp.text.lower():
        # A mention problem must never lose the job post: retry once with plain names.
        resp = requests.post(f"{BASE}/posts", json=_strip_mentions(payload), timeout=TIMEOUT,
                             headers=_headers(key, {"Idempotency-Key": idempotency_key + "-plain"}))
    return _outcome(resp)


def retry_post(key, post_id):
    return _outcome(requests.post(f"{BASE}/posts/{post_id}/retry", headers=_headers(key), timeout=TIMEOUT))


# Zernio cannot remove published posts from the other platforms (Instagram, TikTok, Snapchat ...).
REMOVABLE = ("linkedin", "facebook", "twitter", "threads", "youtube", "pinterest", "bluesky", "telegram", "googlebusiness")


def unpublish_post(key, post_id, platform, account_id):
    """Delete an already published post from one account."""
    data = _check(requests.post(f"{BASE}/posts/{post_id}/unpublish", headers=_headers(key), timeout=TIMEOUT,
                                json={"platform": platform, "accountId": account_id}))
    if data.get("success") is False:
        raise ZernioError(data.get("message") or "The post was not removed.")


# ---- comments (inbox) ----
COMMENT_PLATFORMS = ("facebook", "instagram", "youtube", "linkedin", "threads", "tiktok", "twitter")


def commented_posts(key, limit=20):
    """Recent posts that have comments, across every account of this key."""
    data = _check(requests.get(f"{BASE}/inbox/comments", headers=_headers(key), timeout=60,
                               params={"minComments": 1, "limit": limit, "view": "summary"}))
    return data.get("data", [])


def post_comments(key, post_id, account_id, limit=50):
    data = _check(requests.get(f"{BASE}/inbox/comments/{post_id}", headers=_headers(key), timeout=60,
                               params={"accountId": account_id, "limit": limit}))
    return data.get("comments", [])


def reply_comment(key, post_id, account_id, comment_id, message, idem, mention_author=False):
    body = {"accountId": account_id, "commentId": comment_id, "message": message}
    if mention_author:  # LinkedIn: starts the reply with an @mention of the commenter
        body["mentionAuthor"] = True
    data = _check(requests.post(f"{BASE}/inbox/comments/{post_id}", headers=_headers(key, {"Idempotency-Key": idem}), timeout=60,
                                json=body))
    return (data.get("data") or {}).get("commentId", "")


def post_comment(key, post_id, account_id, message, idem):
    """Post a new top-level comment on a post, as the account (no commentId = not a reply)."""
    body = {"accountId": account_id, "message": message}
    data = _check(requests.post(f"{BASE}/inbox/comments/{post_id}", headers=_headers(key, {"Idempotency-Key": idem}), timeout=60,
                                json=body))
    return (data.get("data") or {}).get("commentId", "")


def create_webhook(key, name, url, secret, events):
    data = _check(requests.post(f"{BASE}/webhooks/settings", headers=_headers(key), timeout=30,
                                json={"name": name, "url": url, "secret": secret, "events": events}))
    return (data.get("webhook") or {}).get("_id", "")


# ---- analytics ----
def daily_metrics(key, from_date, to_date):
    """Day-by-day sums plus a per-platform breakdown for every account of this key (dates as YYYY-MM-DD)."""
    return _check(requests.get(f"{BASE}/analytics/daily-metrics", headers=_headers(key), timeout=60,
                               params={"fromDate": from_date, "toDate": to_date}))


def follower_stats(key, from_date, to_date):
    """Follower counts and growth per account (needs the analytics access of the Zernio plan)."""
    return _check(requests.get(f"{BASE}/accounts/follower-stats", headers=_headers(key), timeout=60,
                               params={"fromDate": from_date, "toDate": to_date}))
