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
DEFAULT_FROM = "Umair from ScholarHunt <admin@scholarhunt.site>"
BATCH = 100          # Resend accepts up to 100 mails per batch call
TIME_BUDGET = 40     # seconds; Vercel stops a request at 60. Unsent people are picked up by "Email subscribers".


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


def build(post, categories, base_url, to_email, secret, style="plain"):
    """Return (subject, html, text, unsubscribe_url) for one recipient: a short, plain, personal-looking mail."""
    e = html.escape
    post_url = f"{base_url}/post/{post['slug']}"
    unsub = f"{base_url}/unsubscribe?e={quote(to_email)}&t={unsubscribe_token(secret, to_email)}"
    summary = excerpt(post["content_html"], 300)
    title = post["title"]
    body = f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"></head><body>
<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:24px;color:#222222;">
<p>Hi,</p>
<p>I just added this on ScholarHunt: <b>{e(title)}</b></p>
<p>{e(summary)}</p>
<p>Details are here: <a href="{e(post_url)}">{e(post_url)}</a></p>
<p>Best,<br>Umair</p>
<p style="margin-top:32px;font-size:12px;line-height:18px;color:#777777;">You get this because you subscribed on ScholarHunt. <a href="{e(unsub)}" style="color:#777777;">Unsubscribe</a></p>
</div></body></html>"""
    text = (f"Hi,\n\nI just added this on ScholarHunt: {title}\n\n{summary}\n\nDetails are here: {post_url}\n\n"
            f"Best,\nUmair\n\nYou get this because you subscribed on ScholarHunt. Unsubscribe: {unsub}\n")
    return title, body, text, unsub


def build_comment_reply(base_url, to_email, name, post, comment, reply):
    """Return (subject, html, text) for a comment-reply mail."""
    e = html.escape
    post_url = f"{base_url}/post/{post['slug']}"
    logo, avatar = f"{base_url}/static/logo-header.png", f"{base_url}/static/author.jpg"
    first = (name or "").strip().split(" ")[0] or "there"
    font = "font-family:Arial,Helvetica,sans-serif;color:#1e1e1e;"
    btn = "display:inline-block;background:#1d4ed8;color:#ffffff;font-size:16px;line-height:20px;text-decoration:none;padding:14px 26px;border-radius:2px;"
    quote_text = e(comment[:400] + ("..." if len(comment) > 400 else "")).replace("\n", "<br>")
    body = f"""<!doctype html>
<html><body style="margin:0;padding:0;background:#ffffff;{font}">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td align="center" style="padding:16px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:560px;{font}">
<tr><td style="padding:0 0 22px;"><table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>
<td style="padding-right:18px;"><a href="{e(base_url)}/"><img src="{e(logo)}" alt="ScholarHunt" height="56" style="display:block;height:56px;width:auto;border:0;"></a></td>
<td style="font-size:17px;font-weight:bold;"><a href="{e(base_url)}/" style="color:#1e1e1e;text-decoration:none;">ScholarHunt</a></td></tr></table></td></tr>
<tr><td style="padding:0 0 16px;font-size:24px;line-height:30px;font-weight:bold;">Our reply to your comment</td></tr>
<tr><td style="padding:0 0 18px;font-size:16px;line-height:25px;">Hi {e(first)},<br><br>Thank you for your comment on <a href="{e(post_url)}" style="color:#1d4ed8;">{e(post['title'])}</a>.</td></tr>
<tr><td style="padding:0 0 20px;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr><td style="border-left:4px solid #d0d5dd;padding:6px 14px;font-size:15px;line-height:23px;color:#555555;">{quote_text}</td></tr></table></td></tr>
<tr><td style="padding:0 0 30px;font-size:17px;line-height:27px;">{e(reply).replace(chr(10), '<br>')}</td></tr>
<tr><td style="padding:0 0 30px;"><a href="{e(post_url)}" style="{btn}">Read the full post</a></td></tr>
<tr><td style="padding:0 0 22px;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border-top:1px solid #e3e3e3;"><tr>
<td width="76" valign="top" style="padding:18px 14px 0 0;"><img src="{e(avatar)}" alt="Engr. Umair Hassan" width="64" height="64" style="display:block;width:64px;height:64px;border-radius:50%;border:0;"></td>
<td valign="top" style="padding-top:18px;font-size:14px;line-height:22px;color:#444444;"><b style="color:#1e1e1e;">Engr. Umair Hassan</b><br>Founder of ScholarHunt. Reply to this email if you have another question.</td></tr></table></td></tr>
<tr><td style="font-size:12px;line-height:18px;color:#888888;">You get this because you left a comment on ScholarHunt.</td></tr>
</table></td></tr></table></body></html>"""
    text = (f"Hi {first},\n\nThank you for your comment on {post['title']}.\n\nYour comment:\n{comment[:400]}\n\n"
            f"Our reply:\n{reply}\n\nRead the full post: {post_url}\n\nEngr. Umair Hassan\nFounder of ScholarHunt\n")
    return f"Re: your comment on {post['title']}"[:200], body, text


def send_comment_reply(base_url, to_email, name, post, comment, reply, reply_to=None):
    subject, body, text = build_comment_reply(base_url, to_email, name, post, comment, reply)
    item = {"from": sender(), "to": [to_email], "subject": subject, "text": text, "html": body}
    if reply_to:
        item["reply_to"] = reply_to
    _post("/emails", item)


def build_confirm(base_url, to_email, secret, style="plain"):
    """The 'please confirm your subscription' mail. Returns (subject, html, text)."""
    e = html.escape
    link = f"{base_url}/confirm?e={quote(to_email)}&t={unsubscribe_token(secret, 'confirm:' + to_email)}"
    if style != "rich":
        text = (f"Hi,\n\nThanks for subscribing to ScholarHunt. Please confirm your email address with this link, "
                f"then we will email you new scholarships, internships and opportunities:\n\n{link}\n\n"
                f"You can reply to this email with a short hello. It helps our emails reach your inbox.\n\n"
                f"If you did not ask for this, ignore this email and you will not be subscribed.\n\nUmair\nScholarHunt\n")
        return "Please confirm your email for ScholarHunt", None, text
    font = "font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:24px;color:#222222;"
    body = f"""<!doctype html>
<html><body style="margin:0;padding:16px;background:#ffffff;{font}">
<div style="max-width:560px;{font}">
<p style="margin:0 0 18px;font-size:22px;font-weight:bold;color:#0f2a5c;">ScholarHunt</p>
<h1 style="margin:0 0 18px;font-size:26px;line-height:32px;font-weight:normal;">Confirm your subscription</h1>
<p style="margin:0 0 16px;">Hi there,</p>
<p style="margin:0 0 16px;">Thanks for subscribing to ScholarHunt! Please confirm your email address by clicking the button below. After that we will email you new scholarships, internships and opportunities as soon as we post them.</p>
<p style="margin:0 0 20px;"><a href="{e(link)}" style="display:inline-block;background:#1d4ed8;color:#ffffff;font-size:15px;text-decoration:none;padding:13px 24px;border-radius:4px;">Confirm email</a></p>
<p style="margin:0 0 16px;font-size:13px;line-height:20px;color:#666666;">If the button does not work, copy this link into your browser:<br>{e(link)}</p>
<p style="margin:0 0 16px;font-size:13px;line-height:20px;color:#666666;">Tip: to get our emails in your inbox, drag this email to your Primary tab or reply to it with a short hello.</p>
<p style="margin:0;font-size:12px;line-height:18px;color:#888888;">If you did not ask for this, just ignore this email and you will not be subscribed.</p>
</div></body></html>"""
    text = (f"Confirm your subscription\n\nHi there,\n\nThanks for subscribing to ScholarHunt! Confirm your email address "
            f"here, then we will email you new scholarships, internships and opportunities:\n{link}\n\n"
            f"Tip: to get our emails in your inbox, drag this email to your Primary tab or reply to it with a short hello.\n\n"
            f"If you did not ask for this, just ignore this email and you will not be subscribed.\n")
    return "Confirm your subscription to ScholarHunt", body, text


def send_confirmation(base_url, to_email, secret, reply_to=None, style="plain"):
    subject, body, text = build_confirm(base_url, to_email, secret, style)
    payload = {"from": sender(), "to": [to_email], "subject": subject, "text": text}
    if body:
        payload["html"] = body
    if reply_to:
        payload["reply_to"] = reply_to
    _post("/emails", payload)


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


def _item(post, categories, base_url, to, secret, reply_to, style):
    subject, body, text, unsub = build(post, categories, base_url, to, secret, style)
    item = {"from": sender(), "to": [to], "subject": subject, "text": text}
    if body:  # the rich version is HTML and carries the one-click unsubscribe header
        item["html"] = body
        item["headers"] = {"List-Unsubscribe": f"<{unsub}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
    if reply_to:
        item["reply_to"] = reply_to
    return item


def send_one(post, categories, base_url, to_email, secret, reply_to=None, style="plain"):
    """Send a single mail (used for the admin 'Send test email' button)."""
    payload = _item(post, categories, base_url, to_email, secret, reply_to, style)
    _post("/emails", payload)


def send_post(post, categories, base_url, recipients, secret, reply_to=None, done=None, style="plain"):
    """Mail one post to many people, 100 per call. done(emails) is called after each successful call.

    Returns (sent, left_over, error). Stops early on an error or when the time budget is used up.
    """
    started, sent = time.time(), 0
    for i in range(0, len(recipients), BATCH):
        chunk = recipients[i:i + BATCH]
        if i and time.time() - started > TIME_BUDGET:
            return sent, len(recipients) - sent, None
        items = [_item(post, categories, base_url, to, secret, reply_to, style) for to in chunk]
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
