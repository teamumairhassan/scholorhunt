"""Admin > Email: your own mailbox inside the admin area.

* Settings   the mail server details of an email address you own (cPanel "Set Up Mail Client" values: SMTP to send,
             IMAP to receive), your sender identity and postal address, and a connection test.
* Inbox      read the mailbox (INBOX, Sent, ...) and reply.
* Compose    write and send a single mail with the rich editor; a copy is saved in the Sent folder.
* Campaigns  upload an Excel/CSV list, write one mail in the rich editor ("{first_name}" is replaced per person) and
             send it in chunks: "chunk size" mails, then wait a random time between "wait from" and "wait to" minutes.
             Extras that protect your sender reputation: sending hours, a daily limit that grows (warm-up), a
             one-click unsubscribe link, an automatic do-not-email list, bounce detection and a spam check.
             The campaign page is a live dashboard (sent / waiting / failed / bounced, next batch, errors).

How a campaign keeps running: a hosting request (Vercel) cannot sleep for an hour, so the sending is driven by
"ticks". A tick sends what is due (for at most TIME_BUDGET seconds) and returns. Ticks come from (1) the campaign
page itself while it is open, (2) /api/cron/email, called every minute by a cron job, and (3) the built-in scheduler on
an own server (RUN_SCHEDULER=1). Progress lives in the database, so nothing is lost between ticks.
"""
import base64
import csv
import html
import imaplib
import io
import math
import os
import random
import re
import secrets
import smtplib
import ssl
import time
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formataddr, formatdate, make_msgid
from zoneinfo import ZoneInfo

from flask import Response, abort, flash, has_request_context, jsonify, redirect, render_template, request, url_for

import mailer
import analytics
import autopace
import listcare
import richtext

A = None  # the app module, set by init()

TIMEOUT = 20            # seconds for every network call to the mail server
TIME_BUDGET = 40        # seconds one tick may work (Vercel stops a request at 60)
LOCK_SECONDS = 90       # a crashed tick blocks the campaign for at most this long
PER_PAGE = 25           # inbox rows per page
RECIPIENT_PAGE = 100    # recipient rows per page on the campaign page
BAD_STREAK = 6          # this many problems in a row pause the campaign (protects the sender reputation)
THROTTLE_WAIT = 15      # minutes to wait when the server says "too many mails"
BOUNCE_LIMIT = 0.05     # pause when more than this share of a campaign's mails came back
BOUNCE_EVERY = 10       # minutes between automatic bounce checks while a campaign runs
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")
THROTTLE_RE = re.compile(r"exceed|max(imum)? (emails|defers)|quota|rate.?limit|too many|try again later|temporar|throttl|"
                         r"deferred|limit reached", re.I)

FIELDS = ("smtp_host", "smtp_port", "smtp_security", "imap_host", "imap_port", "imap_security", "username",
          "from_name", "from_email", "reply_to", "footer", "blocklist", "strict_tls", "postal_address", "font")
DEFAULTS = {"smtp_port": "465", "smtp_security": "ssl", "imap_port": "993", "imap_security": "ssl", "strict_tls": "1",
            "font": "Arial",
            "footer": "If you would rather not get these emails, you can unsubscribe here."}
SECURITY = ("ssl", "starttls", "none")
FONTS = (("Arial", "Arial, Helvetica, sans-serif"), ("Georgia", "Georgia, 'Times New Roman', serif"),
         ("Verdana", "Verdana, Geneva, sans-serif"), ("Trebuchet MS", "'Trebuchet MS', Helvetica, sans-serif"),
         ("Tahoma", "Tahoma, Geneva, sans-serif"), ("Times New Roman", "'Times New Roman', Times, serif"),
         ("Courier New", "'Courier New', Courier, monospace"))
TIMEZONES = (("Asia/Karachi", "Pakistan"), ("Europe/Berlin", "Germany"), ("UTC", "UTC"), ("Asia/Kolkata", "India"),
             ("Asia/Dhaka", "Bangladesh"), ("Asia/Dubai", "UAE"), ("Europe/London", "UK"), ("America/New_York", "US East"))

SAMPLE_BODY = """Helloooooooooo! 👋
So, your degree is almost overrrrr! 🎓
And now you're probably sitting there thinking...
"Okay, what's next?"
"Will I get a job in Pakistan?"
"Should I continue my studies?"
"Can I get a scholarship abroad?"
"How do I even start applying?"
And somewhere deep down, there's probably another thought:
"I don't really want to stay in Pakistan. I want to explore the world, study abroad, build my career, and experience something different."
But HOW?
Where do you start? Which country should you choose? How much money will you need? Are there scholarships available? What if your GPA isn't that good?
And the biggest question of all...
WHAT WILL HAPPEN TO ME AFTER MY DEGREE? 😭
Heyyyy, first of all, take a deep breath!
You're not alone in this. Trust me, thousands of students are going through exactly the same thoughts right now.
And you know what? I was once that student too!
Okay, let me tell you a little about myself!
I'm Umar Hassan. I graduated in F-24 with a Bachelor's degree in Computer Engineering, and I'm currently pursuing my Master's in Artificial Intelligence in Germany. 🇩🇪
But getting here wasn't as easy as it might look.
When I was in your position, I had so many questions too.
I wanted to go abroad, but I didn't know where to start. I used to search Google, visit different university websites, look for scholarships, contact people, and try to understand the whole process.
Sometimes I found an opportunity but didn't understand how to apply.
Sometimes I discovered a scholarship after its deadline had already passed.
And sometimes I didn't even know that an opportunity existed!
Honestly, it was frustrating.
But after all that searching, struggling, and learning, I realised something really important.
Going abroad isn't always as difficult as we imagine. Sometimes, we just don't have the right information at the right time.
Think about it.
How many students miss fully funded scholarships simply because they never hear about them?
How many students miss university admission deadlines because they don't know applications are open?
How many students think they cannot go abroad just because they have an average GPA?
And how many students end up paying agents for information they could actually find and use themselves?
There are SO MANY opportunities out there!
It's not just 10 or 100 ways to move abroad. There are potentially thousands of opportunities, different countries, scholarships, exchange programmes, fellowships, and alternative pathways.
And yes, even if your GPA is not perfect or your profile isn't exceptionally strong, you might still have options.
Don't reject yourself before even trying!
That's why I started something!
I didn't want other students to go through the same confusion I experienced.
I wanted to create one place where students could find useful and updated information about opportunities around the world.
So, I created ScholarHunt! 🌍
A platform where you can explore:
• 🎓 Scholarships and fully funded opportunities.
• 🌎 International university admissions.
• 🔬 PhD and Postdoctoral opportunities.
• ✈️ Semester exchange programmes and summer schools.
• 💼 International internships and fellowships.
• 📝 Application details, requirements, and deadlines.
The idea is simple: instead of spending hours searching across hundreds of websites, you can start exploring opportunities in one place.
And most importantly, I want you to learn how to apply yourself.
Please don't blindly trust agents or people promising guaranteed admissions and scholarships. Learn the process, understand the requirements, and take control of your own future.
One last thing, and I really mean it!
If you're reading this and still have no idea what to do after graduation, that's completely okay.
You don't need to have everything figured out today.
But please, don't wait until your degree is finished to start thinking about your future.
Start exploring now.
Start preparing your documents.
Start researching universities.
Start looking for scholarships.
And whenever you feel stuck, confused, or don't understand something, feel free to reach out to me.
Seriously!
I'm not saying I have all the answers, but I've been through this journey, and if my experience can save you even a little time, I'd be happy to help.
Just reply to this email or drop me a message. We can discuss your situation, and I'll try my best to guide you in the right direction.
Because I genuinely want to see more students from Pakistan exploring opportunities around the world.
You deserve to dream bigger, explore more, and give yourself a chance.
Your degree is ending, but your journey is just beginning! ❤️
So, what are you waiting forrrrr?
LET'SSSS START! 🚀
The world is yours. Go explore it!
Byeeeeee! 👋
Umar Hassan
Master's Student in Artificial Intelligence
Germany 🇩🇪
ScholarHunt – Discover. Apply. Achieve."""

TABLES = """CREATE TABLE IF NOT EXISTS email_campaigns(
  id {PK}, name TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, body_html TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'draft',
  chunk_size INTEGER NOT NULL DEFAULT 40, wait_min INTEGER NOT NULL DEFAULT 60, wait_max INTEGER NOT NULL DEFAULT 70,
  send_delay INTEGER NOT NULL DEFAULT 4, chunk_sent INTEGER NOT NULL DEFAULT 0, chunks_done INTEGER NOT NULL DEFAULT 0,
  fail_streak INTEGER NOT NULL DEFAULT 0, next_run_at TEXT, lock_until TEXT, last_tick_at TEXT, last_error TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '', win_on INTEGER NOT NULL DEFAULT 0, win_start INTEGER NOT NULL DEFAULT 10, win_end INTEGER NOT NULL DEFAULT 18,
  tz TEXT NOT NULL DEFAULT 'Asia/Karachi', warm_on INTEGER NOT NULL DEFAULT 0, warm_start INTEGER NOT NULL DEFAULT 60,
  warm_step INTEGER NOT NULL DEFAULT 40, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT);
CREATE TABLE IF NOT EXISTS email_recipients(
  id {PK}, campaign_id INTEGER NOT NULL, email TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
  error TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, sent_at TEXT, updated_at TEXT, UNIQUE(campaign_id, email));
CREATE INDEX IF NOT EXISTS email_recipients_idx ON email_recipients(campaign_id, status, id);
CREATE TABLE IF NOT EXISTS email_unsubscribed(
  email TEXT PRIMARY KEY, source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)"""
NEW_COLUMNS = (("body_html", "TEXT NOT NULL DEFAULT ''"), ("note", "TEXT NOT NULL DEFAULT ''"), ("win_on", "INTEGER NOT NULL DEFAULT 0"),
               ("win_start", "INTEGER NOT NULL DEFAULT 10"), ("win_end", "INTEGER NOT NULL DEFAULT 18"),
               ("tz", "TEXT NOT NULL DEFAULT 'Asia/Karachi'"), ("warm_on", "INTEGER NOT NULL DEFAULT 0"),
               ("warm_start", "INTEGER NOT NULL DEFAULT 60"), ("warm_step", "INTEGER NOT NULL DEFAULT 40"),
               ("bounce_paused", "INTEGER NOT NULL DEFAULT 0"),
               ("auto_pace", "INTEGER NOT NULL DEFAULT 0"), ("hour_cap", "INTEGER NOT NULL DEFAULT 45"),
               ("daily_limit", "INTEGER NOT NULL DEFAULT 30"), ("limit_day", "TEXT NOT NULL DEFAULT ''"),
               ("trouble", "INTEGER NOT NULL DEFAULT 0"), ("pace_log", "TEXT NOT NULL DEFAULT ''"),
               ("track_opens", "INTEGER NOT NULL DEFAULT 0"), ("invite", "INTEGER NOT NULL DEFAULT 0"),
               ("seed_to", "TEXT NOT NULL DEFAULT ''"), ("seed_day", "TEXT NOT NULL DEFAULT ''"),
               ("manual_daily_limit", "INTEGER NOT NULL DEFAULT 0"), ("manual_until", "TEXT NOT NULL DEFAULT ''"))


CLICK_COLUMNS = (("clicked_at", "TEXT"), ("clicks", "INTEGER NOT NULL DEFAULT 0"),
                 ("sr", "TEXT NOT NULL DEFAULT ''"), ("opened_at", "TEXT"), ("opens", "INTEGER NOT NULL DEFAULT 0"),
                 ("subscribed_at", "TEXT"))


def tables_ready(con):
    try:
        for t in ("email_campaigns", "email_recipients", "email_unsubscribed"):
            con.execute(f"SELECT 1 FROM {t} LIMIT 1")
        for col, _ in NEW_COLUMNS:
            con.execute(f"SELECT {col} FROM email_campaigns LIMIT 1")
        for col, _ in CLICK_COLUMNS:
            con.execute(f"SELECT {col} FROM email_recipients LIMIT 1")
        return True
    except Exception:
        try:
            con.rollback()
        except Exception:
            pass
        return False


def ensure_tables(con):
    if tables_ready(con):  # nothing to change: no database writes on a normal page view
        return
    pk = "SERIAL PRIMARY KEY" if A.PG else "INTEGER PRIMARY KEY AUTOINCREMENT"
    for stmt in TABLES.replace("{PK}", pk).split(";"):
        if stmt.strip():
            con.execute(stmt)
    con.commit()  # keep the new tables: the column check below rolls back on Postgres
    for col, ddl in NEW_COLUMNS:  # tables made by an earlier version get the new columns
        try:
            con.execute(f"SELECT {col} FROM email_campaigns LIMIT 1")
        except Exception:
            con.rollback()
            con.execute(f"ALTER TABLE email_campaigns ADD COLUMN {col} {ddl}")
            con.commit()
    for col, ddl in CLICK_COLUMNS:
        try:
            con.execute(f"SELECT {col} FROM email_recipients LIMIT 1")
        except Exception:
            con.rollback()
            con.execute(f"ALTER TABLE email_recipients ADD COLUMN {col} {ddl}")
            con.commit()


# ------------------------------------------------------------------ settings

def cfg(con):
    c = {k: A.get_setting(con, "mail_" + k, DEFAULTS.get(k, "")) for k in FIELDS}
    c["password"] = A.get_setting(con, "mail_password")
    c["imap_host"] = c["imap_host"] or c["smtp_host"]
    if not c["from_email"] and "@" in c["username"]:
        c["from_email"] = c["username"]
    base = A.public_base(con) or A.PUBLIC_URL
    if not base and has_request_context():
        base = request.url_root.rstrip("/")
    c["base_url"] = base.rstrip("/")
    return c


def smtp_ready(c):
    return bool(c["smtp_host"] and c["username"] and c["password"] and c["from_email"])


def imap_ready(c):
    return bool(c["imap_host"] and c["username"] and c["password"])


def tls_context(c):
    ctx = ssl.create_default_context()
    if c.get("strict_tls", "1") != "1":  # many shared hosts show a certificate for the server name, not your domain
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def port_of(value, default):
    try:
        return max(1, min(65535, int(value)))
    except (TypeError, ValueError):
        return default


def blocked(con, c):
    """Everyone who must not be emailed: the typed list, people who unsubscribed and addresses that bounced."""
    out = {e.strip().lower() for e in re.split(r"[\s,;]+", c.get("blocklist", "")) if e.strip()}
    out.update(r["email"] for r in con.execute("SELECT email FROM email_unsubscribed").fetchall())
    return out


def clean_email(value):
    email = (value or "").strip().strip("<>").strip().lower()
    return email if len(email) <= 254 and EMAIL_RE.match(email) else ""


def clean_name(value):
    name = " ".join((value or "").split())
    return "" if not name or re.fullmatch(r"\[?\s*name\s+hidden\s*\]?", name, re.I) else name[:120]


# ------------------------------------------------------------------ the message: text, HTML, footer

def personalize(text, name, email, as_html=False):
    first = name.split(" ")[0] if name else ""
    values = {"name": name or "there", "first_name": first or "there", "email": email}
    if as_html:
        values = {k: html.escape(v) for k, v in values.items()}
    return re.sub(r"\{(name|first_name|email)\}", lambda m: values[m.group(1)], text)


def to_html(text):
    e = html.escape(text)
    e = re.sub(r"(https?://[^\s<]+)", r'<a href="\1">\1</a>', e)
    return ('<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:24px;color:#222222;">'
            + e.replace("\n", "<br>") + "</div>")


def text_to_html(text):
    """Plain text (blank-line or line-break separated, '•'/'-' bullets) to the editor's HTML."""
    out, items = [], []

    def flush():
        if items:
            out.append("<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>")
            del items[:]
    for line in text.replace("\r", "").split("\n"):
        m = re.match(r"^\s*[•\-*]\s+(.*)$", line)
        if m:
            items.append(html.escape(m.group(1)))
            continue
        flush()
        if line.strip():
            out.append("<p>" + html.escape(line.strip()) + "</p>")
    flush()
    return "".join(out)


def clean_html(raw):
    return richtext.sanitize(raw or "", email=True)


def html_to_text(h):
    return richtext.to_plain(h, fancy=False).strip()


DEFAULT_STYLES = {
    "p": "margin:0 0 16px 0;", "ul": "margin:0 0 16px 0;padding-left:24px;", "ol": "margin:0 0 16px 0;padding-left:24px;",
    "li": "margin:0 0 6px 0;", "h1": "margin:0 0 16px 0;font-size:28px;line-height:34px;",
    "h2": "margin:24px 0 12px 0;font-size:22px;line-height:28px;", "h3": "margin:20px 0 10px 0;font-size:18px;line-height:24px;",
    "blockquote": "margin:0 0 16px 0;padding:4px 16px;border-left:4px solid #d0d5dd;color:#555555;",
    "a": "color:#1d4ed8;text-decoration:underline;"}


def inline_defaults(h):
    """Mail programs ignore most page CSS, so every block gets its spacing as an inline style."""
    def fix(m):
        tag, attrs = m.group(1).lower(), m.group(2) or ""
        d = DEFAULT_STYLES[tag]
        attrs = attrs.replace('style="', 'style="' + d, 1) if 'style="' in attrs else attrs + f' style="{d}"'
        return f"<{tag}{attrs}>"
    return re.sub(r"<(p|ul|ol|li|h1|h2|h3|blockquote|a)(\s[^>]*)?>", fix, h)


def font_stack(name):
    return next((stack for n, stack in FONTS if n == name), FONTS[0][1])


def unsubscribe_url(c, email):
    if not c.get("base_url"):
        return ""
    from urllib.parse import quote
    return f"{c['base_url']}/email/unsubscribe?e={quote(email)}&t={mailer.unsubscribe_token(A.app.secret_key, 'mailunsub:' + email)}"


def subscribe_url(c, email):
    if not c.get("base_url"):
        return ""
    from urllib.parse import quote
    return f"{c['base_url']}/email/subscribe?e={quote(email)}&t={mailer.unsubscribe_token(A.app.secret_key, 'join:' + email)}"


def footer_parts(c, unsub, join=""):
    """(text, html) of the closing block: who sends this, where they live, and how to stop."""
    ident = c["from_name"] or c["from_email"]
    address = [ln.strip() for ln in c["postal_address"].splitlines() if ln.strip()]
    text = "\n".join([ident] + address + ([""] if (address or ident) else []) + ([c["footer"].strip()] if c["footer"].strip() else [])
                     + ([f"Unsubscribe: {unsub}"] if unsub else []))
    e = html.escape
    parts = [e(ident)] + [e(ln) for ln in address]
    h = '<div style="margin:0 0 8px 0;">' + "<br>".join(parts) + "</div>"
    if c["footer"].strip():
        h += f'<div style="margin:0 0 8px 0;">{e(c["footer"].strip())}</div>'
    if unsub:
        h += f'<div><a href="{e(unsub)}" style="color:#6b7280;text-decoration:underline;">Unsubscribe</a></div>'
    if join:
        text = f"Would you like to keep getting emails like this? Subscribe: {join}\n\n" + text
        h = (f'<div style="margin:0 0 16px 0;font-size:14px;line-height:22px;color:#222222;">Would you like to keep getting emails like this? '
             f'<a href="{e(join)}" style="color:#1d4ed8;">Yes, subscribe me</a>. If not, use the unsubscribe link below.</div>') + h
    return text, h


def render_html(c, body_html, footer_html="", preheader=""):
    """A plain, personal-looking email: no logo, no card, no background colour, like a mail typed by hand."""
    stack = font_stack(c.get("font", "Arial"))
    hidden = (f'<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{html.escape(preheader)}</div>' if preheader else "")
    foot = (f'<div style="margin-top:32px;font-family:{stack};font-size:12px;line-height:18px;color:#777777;">{footer_html}</div>'
            if footer_html else "")
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<style>img{{max-width:100%;height:auto;}}</style></head>
<body>{hidden}
<div style="font-family:{stack};font-size:15px;line-height:24px;color:#222222;">{inline_defaults(body_html)}</div>
{foot}
</body></html>"""


def build_message(c, to, subject, text, html_body="", campaign=False, reply_to=None, in_reply_to=None, references=None, preheader="", track=None, invite=False, opens=False):
    """One mail: plain text + responsive HTML. Campaign mails also get the identity footer and the unsubscribe headers."""
    from_addr = c["from_email"]
    unsub = unsubscribe_url(c, to) if campaign else ""
    foot_text = foot_html = ""
    if campaign:
        foot_text, foot_html = footer_parts(c, unsub, subscribe_url(c, to) if invite else "")
    if track:
        token = listcare.click_token(A.app.secret_key, track)
        text, html_body = listcare.tag_text(text, c["base_url"], token), listcare.tag_html(html_body, c["base_url"], token)
    plain = text.rstrip() + (("\n\n-- \n" + foot_text) if foot_text else "")
    msg = EmailMessage()
    msg["From"] = formataddr((c["from_name"], from_addr)) if c["from_name"] else from_addr
    msg["To"] = to
    msg["Subject"] = " ".join(subject.split())
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=from_addr.rsplit("@", 1)[-1])
    if reply_to or c["reply_to"]:
        msg["Reply-To"] = reply_to or c["reply_to"]
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = ((references or "") + " " + in_reply_to).strip()
    if campaign:  # mail programs show their own "unsubscribe" button; one click needs no login
        links = ([f"<{unsub}>"] if unsub else []) + [f"<mailto:{from_addr}?subject=unsubscribe>"]
        msg["List-Unsubscribe"] = ", ".join(links)
        if unsub:
            msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(plain)
    rich = render_html(c, html_body, foot_html, preheader) if html_body else to_html(plain)
    if track and opens and c["base_url"]:
        pixel = f'<img src="{c["base_url"]}/email/o/{listcare.click_token(A.app.secret_key, track)}.gif" width="1" height="1" alt="">'
        rich = rich.replace("</body>", pixel + "</body>") if "</body>" in rich else rich + pixel
    msg.add_alternative(rich, subtype="html")
    return msg


# ------------------------------------------------------------------ SMTP

def smtp_connect(c):
    host, sec = c["smtp_host"], c["smtp_security"]
    port = port_of(c["smtp_port"], 465)
    if sec == "ssl":
        s = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=tls_context(c))
    else:
        s = smtplib.SMTP(host, port, timeout=TIMEOUT)
        s.ehlo()
        if sec == "starttls":
            s.starttls(context=tls_context(c))
            s.ehlo()
    s.login(c["username"], c["password"])
    return s


def classify(e):
    """'recipient' = this address was refused (a real failure for that person);
    'throttle' = the server says slow down (try later, nothing is lost); 'connection' = could not talk to the server."""
    text = str(e)
    if isinstance(e, (smtplib.SMTPAuthenticationError, smtplib.SMTPSenderRefused, smtplib.SMTPNotSupportedError)):
        return "connection"
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        text = " ".join(str(v) for v in e.recipients.values())
        codes = [v[0] for v in e.recipients.values()]
        if THROTTLE_RE.search(text) or any(400 <= x < 500 for x in codes):
            return "throttle"
        return "recipient"
    if isinstance(e, smtplib.SMTPResponseException):
        if THROTTLE_RE.search(text) or 400 <= e.smtp_code < 500:
            return "throttle"
        return "recipient" if e.smtp_code >= 500 else "connection"
    return "connection"


def short_error(e):
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return "; ".join(f"{v[0]} {v[1].decode(errors='replace') if isinstance(v[1], bytes) else v[1]}" for v in e.recipients.values())[:300]
    if isinstance(e, smtplib.SMTPResponseException):
        msg = e.smtp_error.decode(errors="replace") if isinstance(e.smtp_error, bytes) else str(e.smtp_error)
        return f"{e.smtp_code} {msg}"[:300]
    return f"{type(e).__name__}: {e}"[:300]


def smtp_available(con):
    """True when Admin > Email has complete SMTP settings (the site-mail fallback)."""
    try:
        return smtp_ready(cfg(con))
    except Exception:
        return False


def send_site_mail(con, to, subject, text, html_body=None, reply_to=None, unsubscribe_url=None):
    """Send one site mail (subscriber/confirmation/test/comment) through the Admin > Email SMTP account."""
    c = cfg(con)
    if not smtp_ready(c):
        raise RuntimeError("SMTP is not set up in Admin > Email settings.")
    msg = EmailMessage()
    msg["From"] = formataddr((c["from_name"], c["from_email"])) if c["from_name"] else c["from_email"]
    msg["To"] = to
    msg["Subject"] = " ".join(str(subject).split())[:200]
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=c["from_email"].rsplit("@", 1)[-1])
    if reply_to or c["reply_to"]:
        msg["Reply-To"] = reply_to or c["reply_to"]
    if unsubscribe_url:
        msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(text or "")
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    s = smtp_connect(c)
    try:
        s.send_message(msg)
    finally:
        try:
            s.quit()
        except Exception:
            pass


def send_post_smtp(con, post, categories, base_url, recipients, secret, reply_to=None, done=None, style="plain"):
    """Subscriber post mail through SMTP. Same (sent, left_over, error) contract as mailer.send_post."""
    c = cfg(con)
    if not smtp_ready(c):
        return 0, len(recipients), "SMTP is not set up in Admin > Email settings."
    started, sent = time.time(), 0
    try:
        s = smtp_connect(c)
    except Exception as e:
        return 0, len(recipients), f"SMTP connect failed: {short_error(e)}"
    try:
        for to in recipients:
            if sent and time.time() - started > TIME_BUDGET:
                return sent, len(recipients) - sent, None
            subject, body, text, unsub = mailer.build(post, categories, base_url, to, secret, style)
            msg = EmailMessage()
            msg["From"] = formataddr((c["from_name"], c["from_email"])) if c["from_name"] else c["from_email"]
            msg["To"] = to
            msg["Subject"] = " ".join(subject.split())[:200]
            msg["Date"] = formatdate(localtime=False)
            msg["Message-ID"] = make_msgid(domain=c["from_email"].rsplit("@", 1)[-1])
            if reply_to or c["reply_to"]:
                msg["Reply-To"] = reply_to or c["reply_to"]
            msg["List-Unsubscribe"] = f"<{unsub}>"
            msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
            msg.set_content(text)
            if body:
                msg.add_alternative(body, subtype="html")
            try:
                s.send_message(msg)
            except Exception as e:
                if classify(e) == "recipient":
                    sent += 1  # refused address: log it as done so it is not retried forever
                    if done:
                        done([to])
                    continue
                return sent, len(recipients) - sent, f"SMTP stopped: {short_error(e)}"
            sent += 1
            if done:
                done([to])
    finally:
        try:
            s.quit()
        except Exception:
            pass
    return sent, 0, None


def send_one(c, to, subject, text, html_body="", **kw):
    """Send one mail right now. Returns the built message (so the caller can keep a copy in Sent)."""
    msg = build_message(c, to, subject, text, html_body, **kw)
    s = smtp_connect(c)
    try:
        s.send_message(msg)
    finally:
        try:
            s.quit()
        except Exception:
            pass
    return msg


# ------------------------------------------------------------------ IMAP: reading the mailbox

def imap_connect(c):
    port = port_of(c["imap_port"], 993)
    if c["imap_security"] == "ssl":
        m = imaplib.IMAP4_SSL(c["imap_host"], port, ssl_context=tls_context(c), timeout=TIMEOUT)
    else:
        m = imaplib.IMAP4(c["imap_host"], port, timeout=TIMEOUT)
        if c["imap_security"] == "starttls":
            m.starttls(ssl_context=tls_context(c))
    m.login(c["username"], c["password"])
    return m


def q(name):
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def list_folders(m):
    """[(name, is_sent)] for every folder of the mailbox, INBOX first."""
    typ, data = m.list()
    out = []
    for raw in data or []:
        line = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
        mt = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', line)
        if not mt or "\\noselect" in mt.group("flags").lower():
            continue
        name = mt.group("name").strip()
        if name.startswith('"') and name.endswith('"'):
            name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        out.append((name, "\\sent" in mt.group("flags").lower()))
    out.sort(key=lambda f: (f[0].upper() != "INBOX", f[0].lower()))
    return out


def sent_folder(folders):
    for name, flagged in folders:
        if flagged:
            return name
    for name, _ in folders:
        if re.search(r"(^|[./])sent( items| mail)?$", name, re.I):
            return name
    return ""


def header_text(msg, key):
    try:
        return str(msg[key] or "").strip()
    except Exception:  # an odd header encoding must never break the list
        return str(msg.get(key) or "")


def fetch_list(m, folder, page):
    typ, data = m.select(q(folder), readonly=True)
    if typ != "OK":
        raise imaplib.IMAP4.error("Could not open folder " + folder)
    total = int(data[0] or 0)
    if not total:
        return [], 0
    end = total - (page - 1) * PER_PAGE
    if end < 1:
        return [], total
    start = max(1, end - PER_PAGE + 1)
    typ, data = m.fetch(f"{start}:{end}", "(UID FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)])")
    rows = []
    for item in data or []:
        if not isinstance(item, tuple):
            continue
        meta = item[0].decode(errors="replace")
        uid = re.search(r"UID (\d+)", meta)
        flags = re.search(r"FLAGS \(([^)]*)\)", meta)
        head = BytesParser(policy=policy.default).parsebytes(item[1], headersonly=True)
        rows.append({"uid": uid.group(1) if uid else "", "unread": "\\Seen" not in (flags.group(1) if flags else ""),
                     "from": header_text(head, "From"), "to": header_text(head, "To"),
                     "subject": header_text(head, "Subject") or "(no subject)", "date": header_text(head, "Date")})
    rows.reverse()  # newest first
    return rows, total


def strip_html(text):
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(text)).strip()


def fetch_message(m, folder, uid):
    typ, _ = m.select(q(folder))  # not read-only, so the mail can be marked as read
    if typ != "OK":
        raise imaplib.IMAP4.error("Could not open folder " + folder)
    typ, data = m.uid("FETCH", uid, "(BODY.PEEK[])")
    raw = next((i[1] for i in data or [] if isinstance(i, tuple)), None)
    if not raw:
        return None
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    body = msg.get_body(preferencelist=("plain", "html"))
    text = ""
    if body is not None:
        try:
            text = body.get_content()
        except Exception:
            text = ""
        if body.get_content_type() == "text/html":
            text = strip_html(text)
    attachments = [p.get_filename() or "attachment" for p in msg.iter_attachments()]
    try:
        m.uid("STORE", uid, "+FLAGS", "(\\Seen)")
    except Exception:
        pass
    return {"from": header_text(msg, "From"), "to": header_text(msg, "To"), "subject": header_text(msg, "Subject") or "(no subject)",
            "date": header_text(msg, "Date"), "text": text, "attachments": attachments,
            "message_id": header_text(msg, "Message-ID"), "references": header_text(msg, "References"),
            "reply_to": header_text(msg, "Reply-To")}


def save_to_sent(c, msg):
    """Keep a copy of a mail we sent in the Sent folder (so webmail shows it too). Never raises."""
    if not imap_ready(c):
        return
    try:
        m = imap_connect(c)
        try:
            folder = sent_folder(list_folders(m)) or "Sent"
            m.append(q(folder), "\\Seen", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
        finally:
            try:
                m.logout()
            except Exception:
                pass
    except Exception:
        A.app.logger.warning("Could not save a copy in the Sent folder", exc_info=True)


# ------------------------------------------------------------------ bounces

BOUNCE_SUBJECT = re.compile(r"undeliver|delivery (status|failure)|failure notice|returned mail|mail delivery|could not be delivered|bounce", re.I)


def bounced_addresses(raw):
    """Addresses a bounce mail (DSN) says could not be delivered for good. [] for temporary problems."""
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    found = []
    for part in msg.walk():
        if part.get_content_type() == "message/delivery-status":
            for block in part.get_payload():
                action = str(block.get("Action", "")).strip().lower()
                status = str(block.get("Status", "")).strip()
                who = re.search(r"rfc822;\s*<?([^\s<>]+@[^\s<>]+)>?", str(block.get("Final-Recipient", "")), re.I)
                if who and action == "failed" and status.startswith("5"):
                    found.append(clean_email(who.group(1)))
    if found:
        return [f for f in found if f]
    subject = header_text(msg, "Subject")
    if not BOUNCE_SUBJECT.search(subject):
        return []
    body = msg.get_body(preferencelist=("plain", "html"))
    try:
        text = body.get_content() if body is not None else ""
    except Exception:
        text = ""
    if re.search(r"\b4\.\d\.\d\b|temporar|will keep trying|delayed", text, re.I) and not re.search(r"\b5\.\d\.\d\b", text):
        return []
    return [clean_email(x) for x in re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}", text)]


def check_bounces(con, c):
    """Read new bounce mails in INBOX; mark those people as bounced and never email them again. Returns how many."""
    ensure_tables(con)
    last = int(A.get_setting(con, "mail_bounce_uid", "0") or 0)
    m = imap_connect(c)
    marked = 0
    try:
        m.select("INBOX", readonly=True)
        typ, data = m.uid("SEARCH", None, "OR", "FROM", "mailer-daemon", "FROM", "postmaster")
        uids = sorted(int(x) for x in (data[0] or b"").split() if int(x) > last)[:100]
        sent = {r["email"] for r in con.execute("SELECT DISTINCT email FROM email_recipients WHERE status='sent'").fetchall()}
        now = A.now_utc().isoformat()
        for uid in uids:
            typ, data = m.uid("FETCH", str(uid), "(BODY.PEEK[])")
            raw = next((i[1] for i in data or [] if isinstance(i, tuple)), None)
            last = max(last, uid)
            if not raw:
                continue
            for addr in set(bounced_addresses(raw)):
                if addr in sent and addr != c["from_email"].lower():
                    con.execute("UPDATE email_recipients SET status='bounced', error='the address does not exist or rejected the mail', updated_at=? "
                                "WHERE email=? AND status='sent'", (now, addr))
                    con.execute("INSERT INTO email_unsubscribed(email, source, created_at) VALUES(?,?,?) ON CONFLICT DO NOTHING", (addr, "bounce", now))
                    marked += 1
    finally:
        try:
            m.logout()
        except Exception:
            pass
    A.set_setting(con, "mail_bounce_uid", str(last))
    A.set_setting(con, "mail_bounce_at", A.now_utc().isoformat())
    con.commit()
    return marked


# ------------------------------------------------------------------ spam check

EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B50\u2B06\u2764\U0001F1E6-\U0001F1FF]")
SPAM_WORDS = ("free money", "guaranteed", "act now", "click here", "100% free", "winner", "cash bonus", "earn money", "limited time",
              "urgent", "no cost", "risk free", "buy now", "congratulations", "make money", "double your", "no obligation", "order now")


def spam_check(subject, text, personalised):
    """Rules of thumb that mail filters also use. Returns {'level': good|careful|risky, 'tips': [(severity, text)]}."""
    tips, points = [], 0
    letters = [ch for ch in text if ch.isalpha()]
    caps = sum(1 for ch in letters if ch.isupper())
    shouted = re.findall(r"\b[A-Z][A-Z'’]{3,}\b", text)
    stretched = re.findall(r"\b\w*([A-Za-z])\1{2,}\w*\b", text)
    stretched_words = [m.group(0) for m in re.finditer(r"\b\w*([A-Za-z])\1{2,}\w*\b", text)]
    emojis = len(EMOJI_RE.findall(text))
    words = len(re.findall(r"\w+", text))
    links = len(re.findall(r"https?://", text))
    low = (subject + " " + text).lower()
    if letters and caps / len(letters) > 0.15 or len(shouted) >= 3:
        points += 2
        tips.append(("bad", f"{len(shouted)} words are in ALL CAPS (e.g. {', '.join(shouted[:3])}). Filters read shouting as spam: use normal capitals."))
    if len(stretched_words) >= 1:
        points += 2
        tips.append(("bad", "Stretched words like " + ", ".join(stretched_words[:3]) + " look spammy. Write them normally."))
    if emojis > 4:
        points += 2
        tips.append(("bad", f"{emojis} emojis is a lot. Keep it to 1-3."))
    elif emojis > 2:
        points += 1
        tips.append(("warn", f"{emojis} emojis. One or two is safer."))
    if text.count("!") > 3:
        points += 1
        tips.append(("warn", f"{text.count('!')} exclamation marks. Use at most two or three."))
    hits = [w for w in SPAM_WORDS if w in low]
    if hits:
        points += 2
        tips.append(("bad", "Typical spam phrases found: " + ", ".join(hits) + "."))
    if words > 350:
        points += 1
        tips.append(("warn", f"{words} words is long. About 100-200 words gets more replies and fewer spam flags."))
    elif words < 25:
        points += 1
        tips.append(("warn", "Very short messages look automated. Add a few personal sentences."))
    if links > 2:
        points += 1
        tips.append(("warn", f"{links} links. Use one or two at most."))
    if len(subject) > 60:
        points += 1
        tips.append(("warn", f"The subject has {len(subject)} characters. Under 50 is best."))
    if not subject.strip():
        points += 2
        tips.append(("bad", "The subject is empty."))
    elif subject.isupper() or subject.count("!") > 1 or len(re.findall(r"\b[A-Z]{4,}\b", subject)) > 1:
        points += 2
        tips.append(("bad", "The subject is shouting (capitals or several exclamation marks)."))
    if not personalised:
        tips.append(("warn", "Add {first_name} (for example \"Hi {first_name},\") so each mail is personal. It also helps get replies."))
    if not tips:
        tips.append(("good", "No problems found. Still send a test to yourself and check where it lands."))
    return {"level": "good" if points <= 1 else "careful" if points <= 3 else "risky", "points": points, "tips": tips}


# ------------------------------------------------------------------ campaigns: reading the uploaded list

def read_rows(filename, data):
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        try:
            import openpyxl
        except ImportError:
            raise ValueError("Excel files need the openpyxl package (pip install openpyxl). Or save the sheet as CSV and upload that.")
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            raise ValueError("That Excel file could not be opened. Is it a real .xlsx file?")
        ws = wb.active
        return [["" if v is None else str(v).strip() for v in row] for row in ws.iter_rows(values_only=True)]
    if name.endswith(".xls"):
        raise ValueError("Old .xls files are not supported. In Excel choose Save As > Excel Workbook (.xlsx) or CSV.")
    text = None
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Could not read that file. Upload a CSV or .xlsx file.")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return [[(v or "").strip() for v in row] for row in csv.reader(io.StringIO(text), dialect)]


def extract_people(rows):
    """[(email, name)] from the sheet: finds the email column (by header, or the column full of addresses) and a name column."""
    rows = [r for r in rows if any(cell for cell in r)]
    if not rows:
        raise ValueError("The file is empty.")
    width = max(len(r) for r in rows)
    header = [h.lower() for h in rows[0]] + [""] * (width - len(rows[0]))
    email_col = next((i for i, h in enumerate(header) if "mail" in h), None)
    if email_col is None:
        counts = [sum(1 for r in rows if i < len(r) and clean_email(r[i])) for i in range(width)]
        if not counts or max(counts) == 0:
            raise ValueError("No email addresses found. The file needs a column with email addresses (a header like \"Email\" helps).")
        email_col = counts.index(max(counts))
    name_col = next((i for i, h in enumerate(header) if "name" in h and i != email_col), None)
    start = 0 if clean_email(rows[0][email_col] if email_col < len(rows[0]) else "") else 1
    people = []
    for r in rows[start:]:
        email = r[email_col] if email_col < len(r) else ""
        name = r[name_col] if name_col is not None and name_col < len(r) else ""
        people.append((email, name))
    return people


def extract_serials(rows):
    """{email: serial} from a column headed Sr, S.No, Serial or #."""
    rows = [r for r in rows if any(r)]
    if not rows:
        return {}
    head = [re.sub(r"[^a-z#]", "", h.lower()) for h in rows[0]]
    col = next((i for i, h in enumerate(head) if h in ("sr", "srno", "sno", "serial", "serialno", "#")), None)
    if col is None:
        return {}
    out = {}
    for r in rows[1:]:
        for cell in r:
            email = clean_email(cell)
            if email and col < len(r):
                out.setdefault(listcare.fix_typo(email), r[col][:20])
                break
    return out


def add_recipients(con, cid, people, c):
    """Insert the people into the campaign. Returns a dict of counts."""
    now = A.now_utc().isoformat()
    stop = blocked(con, c)
    already = {r["email"] for r in con.execute(
        "SELECT DISTINCT email FROM email_recipients WHERE status IN ('sent','bounced') AND campaign_id<>?", (cid,)).fetchall()}
    seen, rows = set(), []
    counts = {"total": len(people), "ok": 0, "invalid": 0, "duplicate": 0, "skipped": 0, "bad_examples": []}
    counts["fixed"] = 0
    checked = []
    for raw_email, raw_name in people:
        email = clean_email(raw_email)
        if not email:
            counts["invalid"] += 1
            if len(counts["bad_examples"]) < 5 and raw_email:
                counts["bad_examples"].append(raw_email[:60])
            continue
        better = listcare.fix_typo(email)
        counts["fixed"] += better != email
        email = better
        raw_name = listcare.tidy_name(clean_name(raw_name))
        if email in seen:
            counts["duplicate"] += 1
            continue
        seen.add(email)
        checked.append((email, raw_name))
    dead = listcare.dead_domains({e.partition("@")[2] for e, _ in checked})
    for email, raw_name in checked:
        why = "this domain cannot receive email" if email.partition("@")[2] in dead else listcare.risk(email)
        if email in stop:
            rows.append((cid, email, clean_name(raw_name), "skipped", "on your do-not-email list (or unsubscribed or bounced)", now))
            counts["skipped"] += 1
        elif email in already:
            rows.append((cid, email, clean_name(raw_name), "skipped", "already emailed in an earlier campaign", now))
            counts["skipped"] += 1
        elif why:
            rows.append((cid, email, clean_name(raw_name), "skipped", why, now))
            counts["skipped"] += 1
        else:
            rows.append((cid, email, clean_name(raw_name), "pending", "", now))
            counts["ok"] += 1
    rows = listcare.spread(rows, lambda r: r[1])
    for i in range(0, len(rows), 100):
        part = rows[i:i + 100]
        con.execute("INSERT INTO email_recipients(campaign_id, email, name, status, error, updated_at) VALUES "
                    + ",".join(["(?,?,?,?,?,?)"] * len(part)), [v for row in part for v in row])
    con.commit()
    return counts


# ------------------------------------------------------------------ campaigns: sending hours and daily limit

def tz_of(name):
    try:
        return ZoneInfo(name or "Asia/Karachi")
    except Exception:
        return timezone.utc


def iso_to_dt(iso):
    try:
        return datetime.fromisoformat(iso) if iso else None
    except ValueError:
        return None


def iso_to_ts(iso):
    d = iso_to_dt(iso)
    return d.timestamp() if d else 0


def day_cap(camp, now):
    """How many mails may go out on the day of 'now' (None = no daily limit). Day 1 = the day the campaign started."""
    manual = autopace.val(camp, "manual_daily_limit", 0)
    if manual and autopace.val(camp, "manual_until", "") >= now.astimezone(tz_of(camp["tz"])).date().isoformat():
        return int(manual)  # owner-set pace for a fixed number of days; bounce/throttle guards still apply
    if autopace.val(camp, "auto_pace"):
        tz = tz_of(camp["tz"])
        since = datetime.fromisoformat(camp["limit_day"]).date() if camp["limit_day"] else A.now_utc().astimezone(tz).date()
        ahead = max(0, (now.astimezone(tz).date() - since).days)
        return min(autopace.CEILING, int(camp["daily_limit"] * 1.5 ** min(ahead, 20)))  # later days: the estimate if all goes well
    if not camp["warm_on"]:
        return None
    tz = tz_of(camp["tz"])
    started = (iso_to_dt(camp["started_at"]) or now).astimezone(tz).date()
    day_no = max(1, (now.astimezone(tz).date() - started).days + 1)
    return camp["warm_start"] + (day_no - 1) * camp["warm_step"]


def gate(camp, now, sent_today, jitter=True):
    """None when mails may go out right now, otherwise (when to try again as UTC datetime, note for the dashboard)."""
    tz = tz_of(camp["tz"])
    local = now.astimezone(tz)
    use_window = camp["win_on"] and camp["win_start"] < camp["win_end"]
    delay = random.randint(0, 12) if jitter else 0

    def start_of(day):
        base = datetime(day.year, day.month, day.day, camp["win_start"] if use_window else 0, tzinfo=tz)
        return (base + timedelta(minutes=delay + (0 if use_window else 5))).astimezone(timezone.utc)

    label = tz.key if hasattr(tz, "key") else "UTC"
    if use_window and local.hour < camp["win_start"]:
        return start_of(local.date()), f"Outside sending hours ({camp['win_start']}:00-{camp['win_end']}:00, {label}). Continues at {camp['win_start']}:00."
    if use_window and local.hour >= camp["win_end"]:
        return start_of(local.date() + timedelta(days=1)), f"Outside sending hours ({camp['win_start']}:00-{camp['win_end']}:00, {label}). Continues tomorrow at {camp['win_start']}:00."
    cap = day_cap(camp, now)
    if cap is not None and sent_today >= cap:
        return start_of(local.date() + timedelta(days=1)), f"Today's limit of {cap} mails is reached. Continues tomorrow."
    return None


def sent_today(con, camp, now):
    tz = tz_of(camp["tz"])
    local = now.astimezone(tz)
    midnight = datetime(local.year, local.month, local.day, tzinfo=tz).astimezone(timezone.utc).isoformat()
    return con.execute("SELECT COUNT(*) AS n FROM email_recipients WHERE campaign_id=? AND status IN ('sent','bounced') AND sent_at>=?",
                       (camp["id"], midnight)).fetchone()["n"]


def estimate_finish(con, camp, pending):
    """When the list will be finished, simulating chunks, waits, sending hours and the daily limit. A timestamp or 0."""
    if not pending:
        return 0
    now = A.now_utc()
    t = max(now, iso_to_dt(camp["next_run_at"]) or now)
    tz = tz_of(camp["tz"])
    per_day = {now.astimezone(tz).date(): sent_today(con, camp, now)}
    remaining, room = pending, max(camp["chunk_size"] - camp["chunk_sent"], 1)
    avg_wait = (camp["wait_min"] + camp["wait_max"]) / 2
    for _ in range(5000):
        day = t.astimezone(tz).date()
        done = per_day.get(day, 0)
        g = gate(camp, t, done, jitter=False)
        if g:
            t = g[0]
            continue
        cap = day_cap(camp, t)
        n = min(room, remaining, (cap - done) if cap is not None else room)
        per_day[day] = done + n
        remaining -= n
        cap_h = autopace.val(camp, "hour_cap")
        floor = n * 3600 / cap_h if cap_h else 0
        t += timedelta(seconds=n * camp["send_delay"])
        if remaining <= 0:
            return t.timestamp()
        room -= n
        if room <= 0:
            room = camp["chunk_size"]
            t += timedelta(seconds=max(avg_wait * 60, floor))
    return 0


# ------------------------------------------------------------------ campaigns: the sending engine

def counts_of(con, cid):
    n = {"pending": 0, "sent": 0, "failed": 0, "skipped": 0, "bounced": 0}
    for r in con.execute("SELECT status, COUNT(*) AS n FROM email_recipients WHERE campaign_id=? GROUP BY status", (cid,)).fetchall():
        n[r["status"]] = r["n"]
    n["total"] = sum(n.values())
    n["clicked"] = con.execute("SELECT COUNT(*) AS n FROM email_recipients WHERE campaign_id=? AND clicked_at IS NOT NULL", (cid,)).fetchone()["n"]
    for key, col in (("opened", "opened_at"), ("subscribed", "subscribed_at")):
        n[key] = con.execute(f"SELECT COUNT(*) AS n FROM email_recipients WHERE campaign_id=? AND {col} IS NOT NULL", (cid,)).fetchone()["n"]
    n["unsubscribed"] = con.execute("SELECT COUNT(*) AS n FROM email_recipients WHERE campaign_id=? AND sent_at IS NOT NULL AND email IN "
                                    "(SELECT email FROM email_unsubscribed WHERE source='unsubscribed')", (cid,)).fetchone()["n"]
    return n


def claim(con, cid):
    now = A.now_utc()
    cur = con.execute("UPDATE email_campaigns SET lock_until=? WHERE id=? AND status='running' AND (lock_until IS NULL OR lock_until<?)",
                      ((now + timedelta(seconds=LOCK_SECONDS)).isoformat(), cid, now.isoformat()))
    con.commit()
    return cur.rowcount == 1


def tick(con, cid, budget=TIME_BUDGET):
    """Send what is due for one campaign. Returns a short text about what happened. Safe to call from anywhere, any time."""
    ensure_tables(con)
    if not claim(con, cid):
        return "busy or not running"
    try:
        return _tick(con, cid, budget)
    except Exception as e:  # never leave the campaign locked or the connection in a failed state
        con.rollback()
        A.app.logger.exception("Email campaign tick failed")
        con.execute("UPDATE email_campaigns SET last_error=? WHERE id=?", (short_error(e), cid))
        con.commit()
        return "error"
    finally:
        try:
            con.rollback()
            con.execute("UPDATE email_campaigns SET lock_until=NULL WHERE id=?", (cid,))
            con.commit()
        except Exception:
            pass


def set_campaign(con, cid, **fields):
    keys = list(fields)
    con.execute("UPDATE email_campaigns SET " + ", ".join(f"{k}=?" for k in keys) + " WHERE id=?", [fields[k] for k in keys] + [cid])
    con.commit()


def pause_with(con, cid, message):
    set_campaign(con, cid, status="paused", last_error=message[:300], next_run_at=None)


def new_day(con, camp, c, now):
    """Auto pace: on the first tick of a day, set today's limit from the results of the last sending day."""
    tz = tz_of(camp["tz"])
    today = now.astimezone(tz).date()
    if camp["limit_day"] == today.isoformat():
        return
    limit, reason = autopace.START, "careful first day"
    if camp["limit_day"]:
        if imap_ready(c):
            try:
                check_bounces(con, c)
            except Exception:
                con.rollback()
                A.app.logger.warning("Bounce check failed", exc_info=True)
        last = datetime.fromisoformat(camp["limit_day"]).date()
        start = datetime(last.year, last.month, last.day, tzinfo=tz).astimezone(timezone.utc)
        end = datetime(today.year, today.month, today.day, tzinfo=tz).astimezone(timezone.utc)
        limit, reason = autopace.decide(camp["daily_limit"], *autopace.day_stats(con, camp["id"], start.isoformat(), end.isoformat()), camp["trouble"])
    set_campaign(con, camp["id"], daily_limit=limit, limit_day=today.isoformat(), trouble=0,
                 pace_log=autopace.add_log(camp, today.isoformat(), limit, reason))


def slow_down(con, camp, reason):
    limit = max(autopace.FLOOR, camp["daily_limit"] // 2)
    fields = {"daily_limit": limit, "trouble": 1,
              "pace_log": autopace.add_log(camp, A.now_utc().date().isoformat(), limit, reason)}
    manual = autopace.val(camp, "manual_daily_limit", 0)
    if manual:  # the mail server asked to slow down: a manual pace must obey too
        fields["manual_daily_limit"] = max(autopace.FLOOR, int(manual) // 2)
    set_campaign(con, camp["id"], **fields)


def send_seed(con, camp, c, smtp, now):
    """Once a day a copy goes to your own test address, so you can see where it lands."""
    today = now.astimezone(tz_of(camp["tz"])).date().isoformat()
    if not camp["seed_to"] or camp["seed_day"] == today:
        return
    to = camp["seed_to"]
    try:
        smtp.send_message(build_message(c, to, personalize(camp["subject"], "Test Reader", to), personalize(camp["body"], "Test Reader", to),
                                        personalize(camp["body_html"], "Test Reader", to, as_html=True) if camp["body_html"] else "",
                                        campaign=True, invite=camp["invite"]))
        set_campaign(con, camp["id"], seed_day=today)
    except Exception:
        A.app.logger.warning("Could not send the daily test copy", exc_info=True)


def _tick(con, cid, budget):
    camp = con.execute("SELECT * FROM email_campaigns WHERE id=?", (cid,)).fetchone()
    now = A.now_utc()
    set_campaign(con, cid, last_tick_at=now.isoformat())
    if camp["next_run_at"] and camp["next_run_at"] > now.isoformat():
        return "waiting for the next batch"
    if camp["auto_pace"]:
        new_day(con, camp, cfg(con), now)
        camp = con.execute("SELECT * FROM email_campaigns WHERE id=?", (cid,)).fetchone()
    g = gate(camp, now, sent_today(con, camp, now))
    if g:
        set_campaign(con, cid, next_run_at=g[0].isoformat(), note=g[1])
        return "outside sending hours or daily limit reached"
    n = counts_of(con, cid)
    out = n["sent"] + n["bounced"]
    # pause once, when the rate is first crossed; pressing Resume carries on
    if n["bounced"] >= 3 and n["bounced"] > out * BOUNCE_LIMIT and not camp["bounce_paused"]:
        set_campaign(con, cid, bounce_paused=1)
        pause_with(con, cid, f"{n['bounced']} of {out} mails bounced. Sending more to a bad list sends you to spam: check the list, then press Resume.")
        return "paused: too many bounces"
    # daily guard (also under a manual pace): a bad day pauses instead of burning the domain
    tz = tz_of(camp["tz"])
    local = now.astimezone(tz)
    start = datetime(local.year, local.month, local.day, tzinfo=tz).astimezone(timezone.utc)
    sent_d, bounced_d, _u = autopace.day_stats(con, cid, start.isoformat(), (start + timedelta(days=1)).isoformat())
    if bounced_d >= 5 and sent_d and bounced_d > sent_d * BOUNCE_LIMIT:
        pause_with(con, cid, f"{bounced_d} of today's {sent_d} mails bounced. Paused to protect the domain: check the list, then press Resume.")
        return "paused: too many bounces today"
    c = cfg(con)
    if not smtp_ready(c):
        set_campaign(con, cid, last_error="Email settings are not complete. Open Email > Settings.")
        return "not configured"
    started = time.time()
    streak = camp["fail_streak"]
    chunk_sent = camp["chunk_sent"]
    stop = blocked(con, c)
    try:
        smtp = smtp_connect(c)
    except Exception as e:
        streak += 1
        text = "Could not log in to the mail server: " + short_error(e)
        if streak >= BAD_STREAK or isinstance(e, smtplib.SMTPAuthenticationError) and streak >= 3:
            pause_with(con, cid, text + " The campaign was paused after repeated problems.")
        else:
            set_campaign(con, cid, fail_streak=streak, last_error=text, next_run_at=(now + timedelta(minutes=5)).isoformat())
        return "connection problem"
    sent_now = 0
    try:
        send_seed(con, camp, c, smtp, now)
        while chunk_sent < camp["chunk_size"] and time.time() - started < budget:
            if con.execute("SELECT status FROM email_campaigns WHERE id=?", (cid,)).fetchone()["status"] != "running":
                return "stopped"
            g = gate(camp, A.now_utc(), sent_today(con, camp, A.now_utc()))
            if g:  # the hours ended or today's limit was reached in the middle of a batch: carry on later
                set_campaign(con, cid, next_run_at=g[0].isoformat(), note=g[1], chunk_sent=chunk_sent)
                return f"sent {sent_now}, then paused: {g[1]}"
            rec = con.execute("SELECT * FROM email_recipients WHERE campaign_id=? AND status='pending' ORDER BY id LIMIT 1", (cid,)).fetchone()
            if not rec:
                break
            again = autopace.hour_wait(con, camp["hour_cap"], A.now_utc())
            if again:
                set_campaign(con, cid, next_run_at=again.isoformat(), note=f"Hourly limit of {camp['hour_cap']} reached.", chunk_sent=chunk_sent)
                return f"sent {sent_now}, then paused: hourly limit"
            stamp = A.now_utc().isoformat()
            if rec["email"] in stop:
                con.execute("UPDATE email_recipients SET status='skipped', error='on your do-not-email list', updated_at=? WHERE id=?", (stamp, rec["id"]))
                con.commit()
                continue
            try:
                body_html = personalize(camp["body_html"], rec["name"], rec["email"], as_html=True) if camp["body_html"] else ""
                msg = build_message(c, rec["email"], personalize(camp["subject"], rec["name"], rec["email"]),
                                    personalize(camp["body"], rec["name"], rec["email"]), body_html, campaign=True, track=rec["id"],
                                    invite=camp["invite"], opens=camp["track_opens"])
                smtp.send_message(msg)
            except Exception as e:
                kind = classify(e)
                if kind == "recipient":
                    streak += 1
                    con.execute("UPDATE email_recipients SET status='failed', error=?, attempts=attempts+1, updated_at=? WHERE id=?",
                                (short_error(e), stamp, rec["id"]))
                    con.commit()
                    set_campaign(con, cid, fail_streak=streak, last_error=f"{rec['email']}: {short_error(e)}")
                    if streak >= BAD_STREAK:
                        pause_with(con, cid, f"{streak} mails in a row were refused (last: {short_error(e)}). Paused to protect your sender reputation. "
                                             "Check the errors, then press Resume.")
                        return "paused: too many failures"
                    continue
                streak += 1  # throttled or connection lost: the person stays pending and is retried later
                wait = THROTTLE_WAIT if kind == "throttle" else 5
                text = ("The mail server asked us to slow down: " if kind == "throttle" else "Lost the connection to the mail server: ") + short_error(e)
                if kind == "throttle" and camp["auto_pace"]:
                    slow_down(con, camp, "halved: the mail server asked to slow down")
                if streak >= BAD_STREAK:
                    pause_with(con, cid, text + f" Paused after {streak} problems in a row.")
                else:
                    set_campaign(con, cid, fail_streak=streak, last_error=text, chunk_sent=chunk_sent,
                                 next_run_at=(A.now_utc() + timedelta(minutes=wait)).isoformat())
                return "problem: " + kind
            streak = 0
            chunk_sent += 1
            sent_now += 1
            con.execute("UPDATE email_recipients SET status='sent', error='', attempts=attempts+1, sent_at=?, updated_at=? WHERE id=?", (stamp, stamp, rec["id"]))
            con.execute("UPDATE email_campaigns SET chunk_sent=?, fail_streak=0, last_error='', note='' WHERE id=?", (chunk_sent, cid))
            con.commit()
            if chunk_sent < camp["chunk_size"]:
                time.sleep(random.uniform(0.6, 1.4) * camp["send_delay"])
    finally:
        try:
            smtp.quit()
        except Exception:
            pass
    pending = con.execute("SELECT COUNT(*) AS n FROM email_recipients WHERE campaign_id=? AND status='pending'", (cid,)).fetchone()["n"]
    if not pending:
        set_campaign(con, cid, status="done", finished_at=A.now_utc().isoformat(), next_run_at=None, chunk_sent=0, lock_until=None, note="")
        return f"sent {sent_now}, campaign finished"
    if chunk_sent >= camp["chunk_size"]:
        low, high = sorted((camp["wait_min"], camp["wait_max"]))
        minutes = random.uniform(low, high)
        set_campaign(con, cid, chunk_sent=0, chunks_done=camp["chunks_done"] + 1,
                     next_run_at=(A.now_utc() + timedelta(minutes=minutes)).isoformat())
        return f"sent {sent_now}, batch complete, waiting {minutes:.0f} minutes"
    return f"sent {sent_now}"


def run_all_ticks():
    """One tick for every running campaign (cron endpoint and own-server scheduler). Opens its own connection."""
    con = A.connect()
    try:
        ensure_tables(con)
        results = {}
        running = con.execute("SELECT id FROM email_campaigns WHERE status='running' ORDER BY id").fetchall()
        for r in running:
            results[r["id"]] = tick(con, r["id"])
        if running:  # new bounce mails are read now and then, so dead addresses are dropped while the campaign is still running
            try:
                c = cfg(con)
                last = iso_to_dt(A.get_setting(con, "mail_bounce_at"))
                if imap_ready(c) and (not last or A.now_utc() - last > timedelta(minutes=BOUNCE_EVERY)):
                    check_bounces(con, c)
            except Exception:
                con.rollback()
                A.app.logger.warning("Bounce check failed", exc_info=True)
        return results
    finally:
        con.close()


def status_data(con, cid):
    camp = con.execute("SELECT * FROM email_campaigns WHERE id=?", (cid,)).fetchone()
    if not camp:
        return None
    n = counts_of(con, cid)
    now = time.time()
    next_ts = iso_to_ts(camp["next_run_at"])
    eta = estimate_finish(con, camp, n["pending"]) if camp["status"] == "running" else 0
    heartbeat = iso_to_ts(camp["last_tick_at"])
    due = camp["status"] == "running" and next_ts <= now
    recent = [{"email": r["email"], "status": r["status"], "error": r["error"], "at": r["updated_at"] or ""}
              for r in con.execute("SELECT email, status, error, updated_at FROM email_recipients WHERE campaign_id=? AND status IN ('sent','failed','bounced') "
                                   "ORDER BY updated_at DESC, id DESC LIMIT 12", (cid,)).fetchall()]
    now_dt = A.now_utc()
    day_ago = (now_dt - timedelta(hours=24)).isoformat()
    return {"id": cid, "status": camp["status"], "counts": n, "chunk_size": camp["chunk_size"], "chunk_sent": camp["chunk_sent"],
            "chunks_done": camp["chunks_done"], "next_run_ts": next_ts, "now_ts": now, "waiting": camp["status"] == "running" and next_ts > now,
            "eta_ts": eta, "last_error": camp["last_error"], "note": camp["note"], "last_tick_ts": heartbeat,
            "stalled": bool(due and heartbeat and now - heartbeat > 180), "recent": recent,
            "sent_today": sent_today(con, camp, now_dt), "cap_today": day_cap(camp, now_dt),
            "sent_24h": con.execute("SELECT COUNT(*) AS n FROM email_recipients WHERE campaign_id=? AND status='sent' AND sent_at>?", (cid, day_ago)).fetchone()["n"]}


# ------------------------------------------------------------------ pages

def clamp(value, low, high, default):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def campaign_form_values(form):
    """The rhythm numbers from a form, always valid (wait_min <= wait_max, window start before end)."""
    low = clamp(form.get("wait_min"), 0, 1440, 60)
    high = clamp(form.get("wait_max"), 0, 1440, 70)
    low, high = sorted((low, high))
    start, end = clamp(form.get("win_start"), 0, 23, 10), clamp(form.get("win_end"), 1, 24, 18)
    if start >= end:
        start, end = 10, 18
    tz = form.get("tz") if form.get("tz") in {t for t, _ in TIMEZONES} else "Asia/Karachi"
    return {"chunk_size": clamp(form.get("chunk_size"), 1, 500, 40), "wait_min": low, "wait_max": high,
            "send_delay": clamp(form.get("send_delay"), 0, 120, 4), "win_on": 1 if form.get("win_on") else 0,
            "win_start": start, "win_end": end, "tz": tz, "warm_on": 1 if form.get("warm_on") else 0,
            "warm_start": clamp(form.get("warm_start"), 1, 5000, 60), "warm_step": clamp(form.get("warm_step"), 0, 5000, 40),
            "auto_pace": 1 if form.get("auto_pace") else 0, "hour_cap": clamp(form.get("hour_cap"), 0, 1000, 45),
            "track_opens": 1 if form.get("track_opens") else 0, "invite": 1 if form.get("invite") else 0,
            "seed_to": clean_email(form.get("seed_to"))}


def body_from_form(form):
    """(text, html) of the message in a form: the editor's HTML (cleaned), or plain text turned into HTML."""
    html_in = clean_html(form.get("body_html", ""))
    if not html_in.strip() and form.get("body", "").strip():
        html_in = clean_html(text_to_html(form.get("body", "")))
    return html_to_text(html_in), html_in


def init(app_module):
    global A
    A = app_module
    app = A.app
    @app.errorhandler(500)
    def email_error_page(e):
        # An admin who opens an Email page sees the real error instead of a blank "Internal Server Error".
        if request.path.startswith("/admin/email") and A.session.get("admin"):
            import traceback
            err = getattr(e, "original_exception", None) or e
            text = "".join(traceback.format_exception(type(err), err, err.__traceback__))
            app.logger.error("Email page failed: %s", text)
            return Response("<h1>Email page error</h1><p>Send this to your developer:</p><pre style='white-space:pre-wrap'>"
                            + html.escape(text) + "</pre>", status=500, mimetype="text/html")
        return e

    A.CSRF_EXEMPT.add("email_unsub")  # the unsubscribe button in a mail program posts without a login session

    # ---- public: one-click unsubscribe (the link in every campaign mail, and the mail program's own button)
    @app.route("/email/unsubscribe", methods=["GET", "POST"], endpoint="email_unsub")
    def email_unsub():
        email = clean_email(request.args.get("e"))
        if not email or not mailer.valid_token(app.secret_key, "mailunsub:" + email, request.args.get("t", "")):
            abort(400, "This unsubscribe link is not valid.")
        con = A.db()
        ensure_tables(con)
        done = request.method == "POST"
        if done:
            now = A.now_utc().isoformat()
            con.execute("INSERT INTO email_unsubscribed(email, source, created_at) VALUES(?,?,?) ON CONFLICT DO NOTHING", (email, "unsubscribed", now))
            con.execute("DELETE FROM subscribers WHERE email=?", (email,))
            con.execute("UPDATE email_recipients SET status='skipped', error='unsubscribed', updated_at=? WHERE email=? AND status='pending'", (now, email))
            con.commit()
        return render_template("email_unsubscribe.html", email=email, done=done)

    @app.post("/email/seen", endpoint="email_seen")
    def email_seen():
        """Sent by the page a reader opened from a mail (script only, so most mail scanners are not counted)."""
        rid = listcare.read_token(app.secret_key, request.form.get("em", ""))
        if rid and not analytics.skip_request(request.headers.get("User-Agent", "")):
            con = A.db()
            ensure_tables(con)
            con.execute("UPDATE email_recipients SET clicks=clicks+1, clicked_at=COALESCE(clicked_at, ?) WHERE id=?", (A.now_utc().isoformat(), rid))
            con.commit()
        return "", 204

    @app.route("/email/subscribe", methods=["GET", "POST"], endpoint="email_join")
    def email_join():
        """The "Yes, subscribe me" link. Only the button press counts, so mail scanners cannot subscribe anybody."""
        email = clean_email(request.args.get("e"))
        if not email or not mailer.valid_token(app.secret_key, "join:" + email, request.args.get("t", "")):
            abort(400, "This link is not valid.")
        done = request.method == "POST"
        if done:
            con = A.db()
            ensure_tables(con)
            now = A.now_utc().isoformat()
            con.execute("DELETE FROM email_unsubscribed WHERE email=? AND source='unsubscribed'", (email,))
            con.execute("INSERT INTO subscribers(email, created_at, confirmed_at) VALUES(?,?,?) ON CONFLICT(email) DO UPDATE SET "
                        "confirmed_at=COALESCE(subscribers.confirmed_at, excluded.confirmed_at)", (email, now, now))
            con.execute("UPDATE email_recipients SET subscribed_at=COALESCE(subscribed_at, ?) WHERE email=? AND sent_at IS NOT NULL", (now, email))
            con.commit()
        return render_template("email_join.html", email=email, done=done)

    @app.get("/email/o/<token>.gif", endpoint="email_open")
    def email_open(token):
        rid = listcare.read_token(app.secret_key, token)
        if rid:
            con = A.db()
            ensure_tables(con)
            con.execute("UPDATE email_recipients SET opens=opens+1, opened_at=COALESCE(opened_at, ?) WHERE id=?", (A.now_utc().isoformat(), rid))
            con.commit()
        gif = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
        return Response(gif, mimetype="image/gif", headers={"Cache-Control": "no-store"})

    @app.get("/admin/email", endpoint="email_home")
    @A.admin_required
    def email_home():
        con = A.db()
        ensure_tables(con)
        c = cfg(con)
        rows = []
        for camp in con.execute("SELECT * FROM email_campaigns ORDER BY id DESC LIMIT 50").fetchall():
            rows.append({"c": camp, "n": counts_of(con, camp["id"])})
        day_ago = (A.now_utc() - timedelta(hours=24)).isoformat()
        health = {"sent": con.execute("SELECT COUNT(*) AS n FROM email_recipients WHERE status='sent' AND sent_at>?", (day_ago,)).fetchone()["n"],
                  "failed": con.execute("SELECT COUNT(*) AS n FROM email_recipients WHERE status IN ('failed','bounced') AND updated_at>?", (day_ago,)).fetchone()["n"],
                  "total": con.execute("SELECT COUNT(*) AS n FROM email_recipients WHERE status='sent'").fetchone()["n"],
                  "unsub": con.execute("SELECT COUNT(*) AS n FROM email_unsubscribed").fetchone()["n"]}
        return render_template("email_home.html", tab="home", c=c, smtp_ok=smtp_ready(c), imap_ok=imap_ready(c), rows=rows, health=health)

    # ---- settings
    @app.route("/admin/email/settings", methods=["GET", "POST"], endpoint="email_settings")
    @A.admin_required
    def email_settings():
        con = A.db()
        ensure_tables(con)
        if request.method == "POST":
            f = request.form
            for key in ("smtp_host", "imap_host", "username", "from_name", "from_email", "reply_to"):
                A.set_setting(con, "mail_" + key, " ".join(f.get(key, "").split())[:200])
            for key in ("smtp_security", "imap_security"):
                A.set_setting(con, "mail_" + key, f.get(key) if f.get(key) in SECURITY else "ssl")
            A.set_setting(con, "mail_smtp_port", str(port_of(f.get("smtp_port"), 465)))
            A.set_setting(con, "mail_imap_port", str(port_of(f.get("imap_port"), 993)))
            A.set_setting(con, "mail_footer", f.get("footer", "").strip()[:500])
            A.set_setting(con, "mail_postal_address", "\n".join(ln.strip() for ln in f.get("postal_address", "").splitlines() if ln.strip())[:400])
            A.set_setting(con, "mail_blocklist", f.get("blocklist", "").strip()[:20000])
            A.set_setting(con, "mail_strict_tls", "1" if f.get("strict_tls") else "0")
            A.set_setting(con, "mail_font", f.get("font") if f.get("font") in {n for n, _ in FONTS} else "Arial")
            if f.get("password"):
                A.set_setting(con, "mail_password", f.get("password"))
            con.commit()
            what = f.get("what", "save")
            c = cfg(con)
            if what == "save":
                flash("Email settings saved.")
            elif what == "test":
                for label, ready, fn in (("Sending (SMTP)", smtp_ready(c), smtp_connect), ("Receiving (IMAP)", imap_ready(c), imap_connect)):
                    if not ready:
                        flash(f"{label}: fill in the server, email address and password first.")
                        continue
                    try:
                        conn = fn(c)
                        try:
                            conn.quit() if hasattr(conn, "quit") else conn.logout()
                        except Exception:
                            pass
                        flash(f"{label}: connected and logged in. It works.")
                    except Exception as e:
                        flash(f"{label}: failed. {short_error(e)}")
            elif what == "dns":
                domain = (c["from_email"].rpartition("@")[2] or "").lower()
                if not domain:
                    flash("Fill in your email address first.")
                else:
                    for _, line in listcare.domain_report(domain):
                        flash(line)
            elif what == "test_send":
                to = clean_email(f.get("to"))
                if not to:
                    flash("Type a valid address to send the test mail to.")
                elif not smtp_ready(c):
                    flash("Fill in the sending settings first.")
                else:
                    try:
                        text = "This is a test mail sent from Admin > Email.\n\nIf you can read this, sending works."
                        msg = send_one(c, to, "Test mail from ScholarHunt", text, clean_html(text_to_html(text)))
                        save_to_sent(c, msg)
                        flash(f"Test mail sent to {to}. Check that inbox (and the spam folder).")
                    except Exception as e:
                        flash("Could not send: " + short_error(e))
            return redirect(url_for("email_settings"))
        c = cfg(con)
        return render_template("email_settings.html", tab="settings", c=c, has_password=bool(c["password"]), fonts=FONTS)

    # ---- inbox
    @app.get("/admin/email/inbox", endpoint="email_inbox")
    @A.admin_required
    def email_inbox():
        con = A.db()
        c = cfg(con)
        if not imap_ready(c):
            flash("Fill in the receiving settings first.")
            return redirect(url_for("email_settings"))
        folder = request.args.get("folder", "INBOX")
        page = clamp(request.args.get("page"), 1, 100000, 1)
        error, rows, total, folders = "", [], 0, []
        try:
            m = imap_connect(c)
            try:
                folders = [f[0] for f in list_folders(m)]
                if folder not in folders and folder != "INBOX":
                    folder = "INBOX"
                rows, total = fetch_list(m, folder, page)
            finally:
                try:
                    m.logout()
                except Exception:
                    pass
        except Exception as e:
            error = short_error(e)
        return render_template("email_inbox.html", tab="inbox", rows=rows, total=total, folder=folder, folders=folders or ["INBOX"],
                               page=page, pages=max(1, math.ceil(total / PER_PAGE)), error=error,
                               is_sent=bool(re.search(r"sent", folder, re.I)))

    @app.get("/admin/email/message", endpoint="email_message")
    @A.admin_required
    def email_message():
        con = A.db()
        c = cfg(con)
        folder, uid = request.args.get("folder", "INBOX"), request.args.get("uid", "")
        if not imap_ready(c) or not uid.isdigit():
            abort(404)
        try:
            m = imap_connect(c)
            try:
                msg = fetch_message(m, folder, uid)
            finally:
                try:
                    m.logout()
                except Exception:
                    pass
        except Exception as e:
            flash("Could not open the mail: " + short_error(e))
            return redirect(url_for("email_inbox", folder=folder))
        if not msg:
            abort(404)
        subject = msg["subject"]
        return render_template("email_message.html", tab="inbox", msg=msg, folder=folder, uid=uid,
                               reply_subject=subject if re.match(r"re:", subject, re.I) else "Re: " + subject)

    # ---- compose
    @app.route("/admin/email/compose", methods=["GET", "POST"], endpoint="email_compose")
    @A.admin_required
    def email_compose():
        con = A.db()
        c = cfg(con)
        if request.method == "POST":
            f = request.form
            to = [clean_email(x) for x in re.split(r"[\s,;]+", f.get("to", "")) if x.strip()]
            subject = f.get("subject", "").strip()
            text, body_html = body_from_form(f)
            v = {"to": f.get("to", ""), "subject": subject, "body_html": body_html, "in_reply_to": f.get("in_reply_to", ""),
                 "references": f.get("references", "")}
            if not to or not all(to) or len(to) > 10:
                flash("Enter 1 to 10 valid addresses in To. (For a big list use a campaign.)")
            elif not subject or not text:
                flash("Write a subject and a message.")
            elif not smtp_ready(c):
                flash("Fill in the sending settings first.")
                return redirect(url_for("email_settings"))
            else:
                try:
                    msg = send_one(c, ", ".join(to), subject, text, body_html, in_reply_to=f.get("in_reply_to") or None,
                                   references=f.get("references") or None)
                    save_to_sent(c, msg)
                    flash("Sent to " + ", ".join(to) + ".")
                    return redirect(url_for("email_compose"))
                except Exception as e:
                    flash("Could not send: " + short_error(e))
            return render_template("email_compose.html", tab="compose", v=v, smtp_ok=smtp_ready(c), fonts=FONTS)
        quoted = request.args.get("body", "")
        v = {"to": request.args.get("to", ""), "subject": request.args.get("subject", ""),
             "body_html": clean_html(text_to_html(quoted)) if quoted else "",
             "in_reply_to": request.args.get("in_reply_to", ""), "references": request.args.get("references", "")}
        return render_template("email_compose.html", tab="compose", v=v, smtp_ok=smtp_ready(c), fonts=FONTS)

    # ---- editor helpers: live preview and message check
    @app.post("/admin/email/preview", endpoint="email_preview")
    @A.admin_required
    def email_preview():
        c = cfg(A.db())
        _, body_html = body_from_form(request.form)
        to = c["from_email"] or "you@example.com"
        if request.form.get("campaign") == "1":
            _, foot = footer_parts(c, unsubscribe_url(c, to))
        else:
            foot = ""
        page = render_html(c, personalize(body_html, "Sample Name", to, as_html=True), foot)
        return Response(page, mimetype="text/html")

    @app.post("/admin/email/spamcheck", endpoint="email_spamcheck")
    @A.admin_required
    def email_spamcheck():
        text, body_html = body_from_form(request.form)
        subject = request.form.get("subject", "")
        result = spam_check(subject, text, "{first_name}" in subject + text or "{name}" in subject + text)
        return jsonify(result)

    # ---- campaigns
    @app.route("/admin/email/campaign/new", methods=["GET", "POST"], endpoint="email_campaign_new")
    @A.admin_required
    def email_campaign_new():
        con = A.db()
        ensure_tables(con)
        c = cfg(con)
        v = {"name": "", "subject": "", "body_html": clean_html(text_to_html(SAMPLE_BODY)), "chunk_size": 10, "wait_min": 12, "wait_max": 16,
             "send_delay": 4, "win_on": 1, "win_start": 10, "win_end": 18, "tz": "Asia/Karachi", "warm_on": 1, "warm_start": 20, "warm_step": 10, "auto_pace": 1, "hour_cap": 45, "track_opens": 0,
             "invite": 1, "seed_to": ""}
        if request.method == "POST":
            f = request.form
            text, body_html = body_from_form(f)
            v.update(name=f.get("name", "").strip(), subject=f.get("subject", "").strip(), body_html=body_html)
            v.update(campaign_form_values(f))
            upload = request.files.get("list")
            try:
                if not v["subject"] or not text:
                    raise ValueError("Write a subject and a message.")
                if not upload or not upload.filename:
                    raise ValueError("Choose your Excel or CSV file with the email addresses.")
                sheet = read_rows(upload.filename, upload.read())
                people = extract_people(sheet)
                now = A.now_utc().isoformat()
                name = v["name"] or upload.filename.rsplit(".", 1)[0][:80]
                cols = "name, subject, body, body_html, status, chunk_size, wait_min, wait_max, send_delay, win_on, win_start, win_end, tz, warm_on, warm_start, warm_step, created_at"
                vals = (name, v["subject"], text, body_html, "draft", v["chunk_size"], v["wait_min"], v["wait_max"], v["send_delay"], v["win_on"],
                        v["win_start"], v["win_end"], v["tz"], v["warm_on"], v["warm_start"], v["warm_step"], now)
                extra = ("auto_pace", "hour_cap", "track_opens", "invite", "seed_to")
                cols += ", " + ", ".join(extra)
                vals += tuple(v[k] for k in extra)
                sql = f"INSERT INTO email_campaigns({cols}) VALUES({','.join('?' * len(vals))})"
                cur = con.execute(sql + (" RETURNING id" if A.PG else ""), vals)
                cid = cur.fetchone()["id"] if A.PG else cur.lastrowid
                con.commit()
                n = add_recipients(con, cid, people, c)
                for email, sr in extract_serials(sheet).items():
                    con.execute("UPDATE email_recipients SET sr=? WHERE campaign_id=? AND email=?", (sr, cid, email))
                con.commit()
                msg = f"List loaded: {n['ok']} people ready"
                for key, label in (("duplicate", "duplicates removed"), ("invalid", "invalid addresses ignored"),
                                   ("skipped", "skipped (the reason is shown next to each)"), ("fixed", "typos corrected")):
                    if n[key]:
                        msg += f", {n[key]} {label}"
                if n["bad_examples"]:
                    msg += " (e.g. " + ", ".join(n["bad_examples"]) + ")"
                flash(msg + ". Check everything below, send yourself a test, then press Run automation.")
                return redirect(url_for("email_campaign", cid=cid))
            except ValueError as e:
                flash(str(e))
        return render_template("email_campaign_new.html", tab="new", v=v, fonts=FONTS, timezones=TIMEZONES)

    @app.get("/admin/email/campaign/<int:cid>", endpoint="email_campaign")
    @A.admin_required
    def email_campaign(cid):
        con = A.db()
        ensure_tables(con)
        camp = con.execute("SELECT * FROM email_campaigns WHERE id=?", (cid,)).fetchone() or abort(404)
        flt = request.args.get("status", "")
        if flt not in ("pending", "sent", "failed", "skipped", "bounced", "opened", "clicked", "subscribed", "unsubscribed"):
            flt = ""
        q = request.args.get("q", "").strip().lower()[:100]
        page = clamp(request.args.get("page"), 1, 100000, 1)
        n = counts_of(con, cid)
        unsub = "(SELECT email FROM email_unsubscribed WHERE source='unsubscribed')"
        where, args = "campaign_id=?", [cid]
        if flt in ("opened", "clicked", "subscribed"):
            where += f" AND {flt}_at IS NOT NULL"
        elif flt == "unsubscribed":
            where += f" AND sent_at IS NOT NULL AND email IN {unsub}"
        elif flt:
            where += " AND status=?"
            args.append(flt)
        if q:
            where += " AND (sr=? OR LOWER(email) LIKE ? OR LOWER(name) LIKE ?)"
            args += [q, f"%{q}%", f"%{q}%"]
        total = con.execute(f"SELECT COUNT(*) AS n FROM email_recipients WHERE {where}", args).fetchone()["n"]
        rows = con.execute(f"SELECT *, CASE WHEN email IN {unsub} THEN 1 ELSE 0 END AS gone FROM email_recipients WHERE {where} "
                           f"ORDER BY id LIMIT {RECIPIENT_PAGE} OFFSET {(page - 1) * RECIPIENT_PAGE}", args).fetchall()
        days = autopace.report(con, cid, tz_of(camp["tz"]))
        c = cfg(con)
        return render_template("email_campaign.html", days=days, q=q, tab="home", camp=camp, n=n, rows=rows, flt=flt, page=page,
                               pages=max(1, math.ceil(total / RECIPIENT_PAGE)), smtp_ok=smtp_ready(c), st=status_data(con, cid),
                               default_to=c["from_email"], fonts=FONTS, timezones=TIMEZONES, has_address=bool(c["postal_address"].strip()),
                               imap_ok=imap_ready(c))

    @app.post("/admin/email/campaign/<int:cid>/action", endpoint="email_campaign_action")
    @A.admin_required
    def email_campaign_action(cid):
        con = A.db()
        ensure_tables(con)
        camp = con.execute("SELECT * FROM email_campaigns WHERE id=?", (cid,)).fetchone() or abort(404)
        f = request.form
        what = f.get("what")
        c = cfg(con)
        if what == "save":
            if camp["status"] == "done":
                flash("This campaign is finished.")
            else:
                vals = campaign_form_values(f)
                subject = f.get("subject", "").strip()
                text, body_html = body_from_form(f)
                if subject and text:
                    vals.update(subject=subject, body=text, body_html=body_html)
                set_campaign(con, cid, **vals)
                flash("Saved. Changes apply from the next mail on.")
        elif what in ("start", "resume"):
            if not smtp_ready(c):
                flash("Fill in the sending settings first (Email > Settings).")
                return redirect(url_for("email_settings"))
            if not c["postal_address"].strip():
                flash("Add your name and postal address in Email > Settings first. It is shown at the bottom of every campaign mail, "
                      "and commercial mail to many people should always identify the sender.")
                return redirect(url_for("email_settings"))
            if counts_of(con, cid)["pending"] == 0:
                flash("Nobody is waiting to be emailed in this campaign.")
            else:
                set_campaign(con, cid, status="running", next_run_at=A.now_utc().isoformat(), fail_streak=0, last_error="", note="",
                             started_at=camp["started_at"] or A.now_utc().isoformat(), finished_at=None)
                flash("Automation is running. Keep this page open, or set up the cron job (see the box below), so batches are sent on time.")
        elif what == "pause":
            set_campaign(con, cid, status="paused", next_run_at=None)
            flash("Paused. Nothing more is sent until you press Resume.")
        elif what == "cancel":
            set_campaign(con, cid, status="cancelled", next_run_at=None, finished_at=A.now_utc().isoformat())
            flash("Campaign stopped.")
        elif what == "retry":
            cur = con.execute("UPDATE email_recipients SET status='pending', error='' WHERE campaign_id=? AND status='failed'", (cid,))
            con.commit()
            if camp["status"] in ("done", "cancelled"):
                set_campaign(con, cid, status="paused", finished_at=None)
            flash(f"{cur.rowcount} failed address(es) will be tried again when you run the automation.")
        elif what == "bounces":
            if not imap_ready(c):
                flash("Fill in the receiving settings first.")
            else:
                try:
                    flash(f"Bounce check finished: {check_bounces(con, c)} dead address(es) found and removed from future mailings.")
                except Exception as e:
                    flash("Could not read the mailbox: " + short_error(e))
        elif what == "delete":
            if camp["status"] == "running":
                flash("Pause the campaign first.")
            else:
                con.execute("DELETE FROM email_recipients WHERE campaign_id=?", (cid,))
                con.execute("DELETE FROM email_campaigns WHERE id=?", (cid,))
                con.commit()
                flash("Campaign deleted.")
                return redirect(url_for("email_home"))
        elif what == "seed_inbox":
            set_campaign(con, cid, pace_log=autopace.add_log(camp, A.now_utc().date().isoformat(), camp["daily_limit"], "you confirmed: landed in the inbox"))
            flash("Noted: the test landed in the inbox.")
        elif what == "seed_spam":
            slow_down(con, camp, "halved: the test landed in spam")
            set_campaign(con, cid, status="paused", next_run_at=None, last_error="The test mail landed in spam. Check the spam records and the wording, then press Resume.")
            flash("Campaign paused and the daily limit halved.")
        elif what == "test":
            to = clean_email(f.get("to"))
            if not to:
                flash("Type a valid address for the test mail.")
            elif not smtp_ready(c):
                flash("Fill in the sending settings first.")
            else:
                try:
                    send_one(c, to, "[TEST] " + personalize(camp["subject"], "Sample Name", to), personalize(camp["body"], "Sample Name", to),
                             personalize(camp["body_html"], "Sample Name", to, as_html=True) if camp["body_html"] else "", campaign=True, invite=camp["invite"])
                    flash(f"Test mail sent to {to}. This is exactly what your list will receive.")
                except Exception as e:
                    flash("Could not send the test: " + short_error(e))
        return redirect(url_for("email_campaign", cid=cid))

    @app.post("/admin/email/campaign/<int:cid>/tick", endpoint="email_campaign_tick")
    @A.admin_required
    def email_campaign_tick(cid):
        """The open campaign page calls this every few seconds: it sends what is due, then returns the live numbers."""
        con = A.db()
        result = tick(con, cid)
        data = status_data(con, cid) or abort(404)
        data["result"] = result
        return jsonify(data)

    @app.get("/admin/email/campaign/<int:cid>/status", endpoint="email_campaign_status")
    @A.admin_required
    def email_campaign_status(cid):
        data = status_data(A.db(), cid)
        return jsonify(data) if data else abort(404)

    @app.get("/admin/email/campaign/<int:cid>/export", endpoint="email_campaign_export")
    @A.admin_required
    def email_campaign_export(cid):
        con = A.db()
        flt = request.args.get("status", "failed")
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["Sr", "Email", "Name", "Status", "Error", "Sent at", "Opened at", "Clicked at", "Subscribed at"])
        where, args = ("", (cid,)) if flt == "all" else (" AND status=?", (cid, flt))
        for r in con.execute(f"SELECT * FROM email_recipients WHERE campaign_id=?{where} ORDER BY id", args).fetchall():
            name = r["name"] if r["name"][:1] not in ("=", "+", "-", "@") else "'" + r["name"]  # no spreadsheet formulas
            w.writerow([r["sr"], r["email"], name, r["status"], r["error"], r["sent_at"] or "", r["opened_at"] or "",
                        r["clicked_at"] or "", r["subscribed_at"] or ""])
        return Response(out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=campaign-{cid}-{flt}.csv"})

    @app.get("/api/cron/email", endpoint="email_cron")
    def email_cron():
        secret = os.environ.get("CRON_SECRET", "")
        if not secret or not secrets.compare_digest(request.headers.get("Authorization", ""), f"Bearer {secret}"):
            abort(401)
        return jsonify(run_all_ticks())
