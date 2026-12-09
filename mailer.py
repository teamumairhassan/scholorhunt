"""Emails subscribers about new posts through Resend (https://resend.com).

Needs the RESEND_API_KEY environment variable (the Vercel Resend integration creates it; RESEND_API is
accepted too). Mails go out from MAIL_FROM, default "ScholarHunt <admin@scholarhunt.site>", which must be
on a domain verified in Resend. Each subscriber gets their own mail with a personal unsubscribe link.
"""
import hashlib
import hmac
import html
import os
import re
import time
from datetime import datetime
from urllib.parse import quote

import requests

BASE = os.environ.get("RESEND_BASE_URL", "https://api.resend.com")
DEFAULT_FROM = "ScholarHunt <admin@scholarhunt.site>"
BATCH = 100          # Resend accepts up to 100 mails per batch call
TIME_BUDGET = 40     # seconds; Vercel stops a request at 60. Unsent people are picked up by "Email subscribers".
BRAND = "#0f2a5c"
ACCENT = "#1d4ed8"


class MailError(Exception):
    pass


def api_key():
    return (os.environ.get("RESEND_API_KEY") or os.environ.get("RESEND_API") or "").strip()


def sender():
    return os.environ.get("MAIL_FROM") or DEFAULT_FROM


def unsubscribe_token(secret, email):
    return hmac.new(str(secret).encode(), email.lower().encode(), hashlib.sha256).hexdigest()[:32]


def valid_token(secret, email, token):
    return hmac.compare_digest(unsubscribe_token(secret, email), token or "")


def excerpt(content_html, limit=300):
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", content_html or "")
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(".,;:!?-") + " […]"


def build(post, categories, base_url, to_email, secret):
    """Return (subject, html, text, unsubscribe_url) for one recipient."""
    e = html.escape
    post_url = f"{base_url}/post/{post['slug']}"
    unsub = f"{base_url}/unsubscribe?e={quote(to_email)}&t={unsubscribe_token(secret, to_email)}"
    image = f"{base_url}/media/{quote(post['thumb'])}"
    category = categories.get(post["category"], post["category"])
    d = datetime.fromisoformat(post["published_at"] or post["created_at"])
    when = f"{d:%B} {d.day}, {d.year}"
    summary = excerpt(post["content_html"])
    subject = post["title"]
    body = f"""<!doctype html>
<html><body style="margin:0;padding:0;background:#f3f4f6;">
<span style="display:none;max-height:0;overflow:hidden;opacity:0;">{e(summary[:120])}</span>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f3f4f6;">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#ffffff;border-radius:6px;font-family:Arial,Helvetica,sans-serif;color:#222222;">
<tr><td style="padding:14px 30px 0;font-size:12px;line-height:18px;color:#777777;">
  Tip: if this landed in Promotions, drag it to your Primary tab so you never miss a scholarship.
</td></tr>
<tr><td style="padding:14px 30px 6px;">
  <a href="{e(base_url)}" style="font-size:20px;font-weight:bold;color:{BRAND};text-decoration:none;">ScholarHunt</a>
</td></tr>
<tr><td style="padding:14px 30px 0;">
  <a href="{e(post_url)}" style="font-size:26px;line-height:32px;font-weight:bold;color:#222222;text-decoration:none;">{e(post['title'])}</a>
</td></tr>
<tr><td style="padding:10px 30px 0;font-size:14px;color:#555555;">{e(category)} &middot; {e(when)}</td></tr>
<tr><td style="padding:18px 30px 0;">
  <a href="{e(post_url)}"><img src="{e(image)}" alt="{e(post['title'])}" width="420" style="display:block;width:100%;max-width:420px;height:auto;border:0;border-radius:4px;"></a>
</td></tr>
<tr><td style="padding:18px 30px 0;font-size:15px;line-height:24px;color:#333333;">{e(summary)}</td></tr>
<tr><td style="padding:24px 30px 0;">
  <a href="{e(post_url)}" style="display:inline-block;background:{ACCENT};color:#ffffff;font-weight:bold;font-size:15px;text-decoration:none;padding:14px 26px;border-radius:4px;">Read More</a>
  <a href="{e(post_url)}#comments" style="display:inline-block;margin-left:22px;font-size:15px;color:{ACCENT};">Comment</a>
</td></tr>
<tr><td style="padding:26px 30px 24px;font-size:12px;line-height:18px;color:#777777;border-top:0;">
  You can also reply to this email if you have a question.<br>
  You are receiving this because you subscribed on ScholarHunt.
  <a href="{e(unsub)}" style="color:#777777;">Unsubscribe</a>
</td></tr>
</table>
</td></tr></table></body></html>"""
    text = (f"Tip: if this landed in Promotions, drag it to your Primary tab.\n\n{post['title']}\n{category} - {when}\n\n{summary}\n\nRead more: {post_url}\n"
            f"Comment: {post_url}#comments\n\nReply to this email if you have a question.\n"
            f"Unsubscribe: {unsub}\n")
    return subject, body, text, unsub


def _post(path, payload, idem=None):
    headers = {"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json",
               "User-Agent": "scholarhunt/1.0"}
    if idem:
        headers["Idempotency-Key"] = idem
    r = requests.post(BASE + path, json=payload, headers=headers, timeout=20)
    if r.status_code >= 400:
        try:
            detail = r.json().get("message") or r.text
        except ValueError:
            detail = r.text
        raise MailError(f"Resend said {r.status_code}: {str(detail)[:200]}")
    return r.json()


def send_one(post, categories, base_url, to_email, secret, reply_to=None):
    """Send a single mail (used for the admin 'Send test email' button)."""
    subject, body, text, unsub = build(post, categories, base_url, to_email, secret)
    payload = {"from": sender(), "to": [to_email], "subject": subject, "html": body, "text": text,
               "headers": {"List-Unsubscribe": f"<{unsub}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}}
    if reply_to:
        payload["reply_to"] = reply_to
    _post("/emails", payload)


def send_post(post, categories, base_url, recipients, secret, reply_to=None, done=None):
    """Mail one post to many people, 100 per call. done(emails) is called after each successful call.

    Returns (sent, left_over, error). Stops early on an error or when the time budget is used up.
    """
    started, sent = time.time(), 0
    for i in range(0, len(recipients), BATCH):
        chunk = recipients[i:i + BATCH]
        if i and time.time() - started > TIME_BUDGET:
            return sent, len(recipients) - sent, None
        items = []
        for to in chunk:
            subject, body, text, unsub = build(post, categories, base_url, to, secret)
            item = {"from": sender(), "to": [to], "subject": subject, "html": body, "text": text,
                    "headers": {"List-Unsubscribe": f"<{unsub}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}}
            if reply_to:
                item["reply_to"] = reply_to
            items.append(item)
        idem = "scholarhunt-%s-%s" % (post["id"], hashlib.sha1("|".join(chunk).encode()).hexdigest()[:20])
        try:
            _post("/emails/batch", items, idem)
        except (MailError, OSError) as e:
            return sent, len(recipients) - sent, str(e)
        sent += len(chunk)
        if done:
            done(chunk)
        time.sleep(0.6)  # Resend allows 2 calls a second
    return sent, 0, None
