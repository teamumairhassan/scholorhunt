"""Admin > Email: your own mailbox inside the admin area.

* Settings   the mail server details of an email address you own (cPanel "Set Up Mail Client" values: SMTP to send,
             IMAP to receive), with a connection test.
* Inbox      read the mailbox (INBOX, Sent, ...) and reply.
* Compose    send a single mail; a copy is saved in the Sent folder.
* Campaigns  upload an Excel/CSV list, write one mail ("{name}" is replaced per person) and send it in chunks:
             "chunk size" mails, then wait a random time between "wait from" and "wait to" minutes, and repeat.
             The campaign page is a live dashboard (sent / waiting / failed, next batch, errors).

How a campaign keeps running: a hosting request (Vercel) cannot sleep for an hour, so the sending is driven by
"ticks". A tick sends what is due (for at most TIME_BUDGET seconds) and returns. Ticks come from (1) the campaign
page itself while it is open, (2) /api/cron/email, called every minute by a cron job, and (3) the built-in scheduler on
an own server (RUN_SCHEDULER=1). Progress lives in the database, so nothing is lost between ticks.
"""
import csv
import html
import imaplib
import io
import math
import random
import os
import re
import secrets
import smtplib
import ssl
import time
from datetime import timedelta
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formataddr, formatdate, make_msgid, parseaddr

from flask import Response, abort, flash, jsonify, redirect, render_template, request, url_for

A = None  # the app module, set by init()

TIMEOUT = 20            # seconds for every network call to the mail server
TIME_BUDGET = 40        # seconds one tick may work (Vercel stops a request at 60)
LOCK_SECONDS = 90       # a crashed tick blocks the campaign for at most this long
PER_PAGE = 25           # inbox rows per page
RECIPIENT_PAGE = 100    # recipient rows per page on the campaign page
BAD_STREAK = 6          # this many problems in a row pause the campaign (protects the sender reputation)
THROTTLE_WAIT = 15      # minutes to wait when the server says "too many mails"
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")
THROTTLE_RE = re.compile(r"exceed|max(imum)? (emails|defers)|quota|rate.?limit|too many|try again later|temporar|throttl|"
                         r"deferred|limit reached", re.I)

FIELDS = ("smtp_host", "smtp_port", "smtp_security", "imap_host", "imap_port", "imap_security", "username",
          "from_name", "from_email", "reply_to", "footer", "blocklist", "strict_tls")
DEFAULTS = {"smtp_port": "465", "smtp_security": "ssl", "imap_port": "993", "imap_security": "ssl", "strict_tls": "1",
            "footer": 'If you would rather not get emails like this, just reply "unsubscribe" and I will not email you again.'}
SECURITY = ("ssl", "starttls", "none")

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
  id {PK}, name TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft',
  chunk_size INTEGER NOT NULL DEFAULT 40, wait_min INTEGER NOT NULL DEFAULT 60, wait_max INTEGER NOT NULL DEFAULT 70,
  send_delay INTEGER NOT NULL DEFAULT 4, chunk_sent INTEGER NOT NULL DEFAULT 0, chunks_done INTEGER NOT NULL DEFAULT 0,
  fail_streak INTEGER NOT NULL DEFAULT 0, next_run_at TEXT, lock_until TEXT, last_tick_at TEXT, last_error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT);
CREATE TABLE IF NOT EXISTS email_recipients(
  id {PK}, campaign_id INTEGER NOT NULL, email TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
  error TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, sent_at TEXT, updated_at TEXT, UNIQUE(campaign_id, email));
CREATE INDEX IF NOT EXISTS email_recipients_idx ON email_recipients(campaign_id, status, id)"""


def ensure_tables(con):
    pk = "SERIAL PRIMARY KEY" if A.PG else "INTEGER PRIMARY KEY AUTOINCREMENT"
    for stmt in TABLES.replace("{PK}", pk).split(";"):
        con.execute(stmt)
    con.commit()


# ------------------------------------------------------------------ settings

def cfg(con):
    c = {k: A.get_setting(con, "mail_" + k, DEFAULTS.get(k, "")) for k in FIELDS}
    c["password"] = A.get_setting(con, "mail_password")
    c["imap_host"] = c["imap_host"] or c["smtp_host"]
    if not c["from_email"] and "@" in c["username"]:
        c["from_email"] = c["username"]
    return c


def smtp_ready(c):
    return bool(c["smtp_host"] and c["username"] and c["password"] and c["from_email"])


def imap_ready(c):
    return bool(c["imap_host"] and c["username"] and c["password"])


def tls_context(c):
    if c.get("strict_tls", "1") == "1":
        return ssl.create_default_context()
    ctx = ssl.create_default_context()  # many shared hosts show a certificate for the server name, not your domain
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def port_of(value, default):
    try:
        return max(1, min(65535, int(value)))
    except (TypeError, ValueError):
        return default


def blocked(c):
    return {e.strip().lower() for e in re.split(r"[\s,;]+", c.get("blocklist", "")) if e.strip()}


def clean_email(value):
    email = (value or "").strip().strip("<>").strip().lower()
    return email if len(email) <= 254 and EMAIL_RE.match(email) else ""


def clean_name(value):
    name = " ".join((value or "").split())
    return "" if not name or re.fullmatch(r"\[?\s*name\s+hidden\s*\]?", name, re.I) else name[:120]


# ------------------------------------------------------------------ SMTP: building and sending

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


def personalize(text, name, email):
    first = name.split(" ")[0] if name else ""
    values = {"name": name or "there", "first_name": first or "there", "email": email}
    return re.sub(r"\{(name|first_name|email)\}", lambda m: values[m.group(1)], text)


def to_html(text):
    e = html.escape(text)
    e = re.sub(r"(https?://[^\s<]+)", r'<a href="\1">\1</a>', e)
    return ('<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:24px;color:#222222;">'
            + e.replace("\n", "<br>") + "</div>")


def build_message(c, to, subject, body, footer=False, reply_to=None, in_reply_to=None, references=None):
    from_addr = c["from_email"]
    text = body.rstrip() + (("\n\n" + c["footer"].strip()) if footer and c["footer"].strip() else "")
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
    if footer:  # lets mail programs show their own "unsubscribe" button
        msg["List-Unsubscribe"] = f"<mailto:{from_addr}?subject=unsubscribe>"
    msg.set_content(text)
    msg.add_alternative(to_html(text), subtype="html")
    return msg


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


def send_one(c, to, subject, body, **kw):
    """Send one mail right now. Returns the built message (so the caller can keep a copy in Sent)."""
    msg = build_message(c, to, subject, body, **kw)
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


def add_recipients(con, cid, people, c):
    """Insert the people into the campaign. Returns a dict of counts."""
    now = A.now_utc().isoformat()
    stop = blocked(c)
    already = {r["email"] for r in con.execute(
        "SELECT DISTINCT email FROM email_recipients WHERE status='sent' AND campaign_id<>?", (cid,)).fetchall()}
    seen, rows = set(), []
    counts = {"total": len(people), "ok": 0, "invalid": 0, "duplicate": 0, "skipped": 0, "bad_examples": []}
    for raw_email, raw_name in people:
        email = clean_email(raw_email)
        if not email:
            counts["invalid"] += 1
            if len(counts["bad_examples"]) < 5 and raw_email:
                counts["bad_examples"].append(raw_email[:60])
            continue
        if email in seen:
            counts["duplicate"] += 1
            continue
        seen.add(email)
        if email in stop:
            rows.append((cid, email, clean_name(raw_name), "skipped", "on your do-not-email list", now))
            counts["skipped"] += 1
        elif email in already:
            rows.append((cid, email, clean_name(raw_name), "skipped", "already emailed in an earlier campaign", now))
            counts["skipped"] += 1
        else:
            rows.append((cid, email, clean_name(raw_name), "pending", "", now))
            counts["ok"] += 1
    for i in range(0, len(rows), 100):
        part = rows[i:i + 100]
        con.execute("INSERT INTO email_recipients(campaign_id, email, name, status, error, updated_at) VALUES "
                    + ",".join(["(?,?,?,?,?,?)"] * len(part)), [v for row in part for v in row])
    con.commit()
    return counts


# ------------------------------------------------------------------ campaigns: the sending engine

def iso_to_ts(iso):
    from datetime import datetime
    try:
        return datetime.fromisoformat(iso).timestamp() if iso else 0
    except ValueError:
        return 0


def counts_of(con, cid):
    n = {"pending": 0, "sent": 0, "failed": 0, "skipped": 0}
    for r in con.execute("SELECT status, COUNT(*) AS n FROM email_recipients WHERE campaign_id=? GROUP BY status", (cid,)).fetchall():
        n[r["status"]] = r["n"]
    n["total"] = sum(n.values())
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


def _tick(con, cid, budget):
    camp = con.execute("SELECT * FROM email_campaigns WHERE id=?", (cid,)).fetchone()
    now = A.now_utc()
    set_campaign(con, cid, last_tick_at=now.isoformat())
    if camp["next_run_at"] and camp["next_run_at"] > now.isoformat():
        return "waiting for the next batch"
    c = cfg(con)
    if not smtp_ready(c):
        set_campaign(con, cid, last_error="Email settings are not complete. Open Email > Settings.")
        return "not configured"
    started = time.time()
    streak = camp["fail_streak"]
    chunk_sent = camp["chunk_sent"]
    stop = blocked(c)
    try:
        smtp = smtp_connect(c)
    except Exception as e:
        streak += 1
        text = "Could not log in to the mail server: " + short_error(e)
        if streak >= BAD_STREAK or isinstance(e, smtplib.SMTPAuthenticationError) and streak >= 3:
            pause_with(con, cid, text + " The campaign was paused after repeated problems.")
        else:
            set_campaign(con, cid, fail_streak=streak, last_error=text,
                         next_run_at=(now + timedelta(minutes=5)).isoformat())
        return "connection problem"
    sent_now = 0
    try:
        while chunk_sent < camp["chunk_size"] and time.time() - started < budget:
            if con.execute("SELECT status FROM email_campaigns WHERE id=?", (cid,)).fetchone()["status"] != "running":
                return "stopped"
            rec = con.execute("SELECT * FROM email_recipients WHERE campaign_id=? AND status='pending' ORDER BY id LIMIT 1", (cid,)).fetchone()
            if not rec:
                break
            stamp = A.now_utc().isoformat()
            if rec["email"] in stop:
                con.execute("UPDATE email_recipients SET status='skipped', error='on your do-not-email list', updated_at=? WHERE id=?", (stamp, rec["id"]))
                con.commit()
                continue
            try:
                msg = build_message(c, rec["email"], personalize(camp["subject"], rec["name"], rec["email"]),
                                    personalize(camp["body"], rec["name"], rec["email"]), footer=True)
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
            con.execute("UPDATE email_campaigns SET chunk_sent=?, fail_streak=0, last_error='' WHERE id=?", (chunk_sent, cid))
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
        set_campaign(con, cid, status="done", finished_at=A.now_utc().isoformat(), next_run_at=None, chunk_sent=0, lock_until=None)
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
        for r in con.execute("SELECT id FROM email_campaigns WHERE status='running' ORDER BY id").fetchall():
            results[r["id"]] = tick(con, r["id"])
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
    low, high = sorted((camp["wait_min"], camp["wait_max"]))
    eta = 0
    if camp["status"] == "running" and n["pending"]:
        chunks_left = math.ceil((n["pending"] + camp["chunk_sent"]) / camp["chunk_size"])
        eta = now + max(next_ts - now, 0) + max(chunks_left - 1, 0) * (low + high) / 2 * 60 + n["pending"] * camp["send_delay"]
    heartbeat = iso_to_ts(camp["last_tick_at"])
    due = camp["status"] == "running" and next_ts <= now
    recent = [{"email": r["email"], "status": r["status"], "error": r["error"], "at": r["updated_at"] or ""}
              for r in con.execute("SELECT email, status, error, updated_at FROM email_recipients WHERE campaign_id=? AND status IN ('sent','failed') "
                                   "ORDER BY updated_at DESC, id DESC LIMIT 12", (cid,)).fetchall()]
    day_ago = (A.now_utc() - timedelta(hours=24)).isoformat()
    return {"id": cid, "status": camp["status"], "counts": n, "chunk_size": camp["chunk_size"], "chunk_sent": camp["chunk_sent"],
            "chunks_done": camp["chunks_done"], "next_run_ts": next_ts, "now_ts": now, "waiting": camp["status"] == "running" and next_ts > now,
            "eta_ts": eta, "last_error": camp["last_error"], "last_tick_ts": heartbeat,
            "stalled": bool(due and heartbeat and now - heartbeat > 180), "recent": recent,
            "sent_24h": con.execute("SELECT COUNT(*) AS n FROM email_recipients WHERE campaign_id=? AND status='sent' AND sent_at>?", (cid, day_ago)).fetchone()["n"]}


# ------------------------------------------------------------------ pages

def clamp(value, low, high, default):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def campaign_form_values(form):
    """The chunk / wait numbers from a form, always valid (wait_min <= wait_max)."""
    low = clamp(form.get("wait_min"), 0, 1440, 60)
    high = clamp(form.get("wait_max"), 0, 1440, 70)
    low, high = sorted((low, high))
    return {"chunk_size": clamp(form.get("chunk_size"), 1, 500, 40), "wait_min": low, "wait_max": high,
            "send_delay": clamp(form.get("send_delay"), 0, 120, 4)}


def init(app_module):
    global A
    A = app_module
    app = A.app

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
                  "failed": con.execute("SELECT COUNT(*) AS n FROM email_recipients WHERE status='failed' AND updated_at>?", (day_ago,)).fetchone()["n"],
                  "total": con.execute("SELECT COUNT(*) AS n FROM email_recipients WHERE status='sent'").fetchone()["n"]}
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
            A.set_setting(con, "mail_blocklist", f.get("blocklist", "").strip()[:20000])
            A.set_setting(con, "mail_strict_tls", "1" if f.get("strict_tls") else "0")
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
            elif what == "test_send":
                to = clean_email(f.get("to"))
                if not to:
                    flash("Type a valid address to send the test mail to.")
                elif not smtp_ready(c):
                    flash("Fill in the sending settings first.")
                else:
                    try:
                        msg = send_one(c, to, "Test mail from ScholarHunt",
                                       "This is a test mail sent from Admin > Email.\n\nIf you can read this, sending works.")
                        save_to_sent(c, msg)
                        flash(f"Test mail sent to {to}. Check that inbox (and the spam folder).")
                    except Exception as e:
                        flash("Could not send: " + short_error(e))
            return redirect(url_for("email_settings"))
        c = cfg(con)
        return render_template("email_settings.html", tab="settings", c=c, has_password=bool(c["password"]))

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
            subject, body = f.get("subject", "").strip(), f.get("body", "").strip()
            if not to or not all(to) or len(to) > 10:
                flash("Enter 1 to 10 valid addresses in To. (For a big list use a campaign.)")
            elif not subject or not body:
                flash("Write a subject and a message.")
            elif not smtp_ready(c):
                flash("Fill in the sending settings first.")
                return redirect(url_for("email_settings"))
            else:
                try:
                    msg = send_one(c, ", ".join(to), subject, body, in_reply_to=f.get("in_reply_to") or None,
                                   references=f.get("references") or None)
                    save_to_sent(c, msg)
                    flash("Sent to " + ", ".join(to) + ".")
                    return redirect(url_for("email_compose"))
                except Exception as e:
                    flash("Could not send: " + short_error(e))
            return render_template("email_compose.html", tab="compose", v=f, smtp_ok=smtp_ready(c))
        v = {"to": request.args.get("to", ""), "subject": request.args.get("subject", ""), "body": request.args.get("body", ""),
             "in_reply_to": request.args.get("in_reply_to", ""), "references": request.args.get("references", "")}
        return render_template("email_compose.html", tab="compose", v=v, smtp_ok=smtp_ready(c))

    # ---- campaigns
    @app.route("/admin/email/campaign/new", methods=["GET", "POST"], endpoint="email_campaign_new")
    @A.admin_required
    def email_campaign_new():
        con = A.db()
        ensure_tables(con)
        c = cfg(con)
        v = {"name": "", "subject": "", "body": SAMPLE_BODY, "chunk_size": 40, "wait_min": 60, "wait_max": 70, "send_delay": 4}
        if request.method == "POST":
            f = request.form
            v.update(name=f.get("name", "").strip(), subject=f.get("subject", "").strip(), body=f.get("body", "").strip())
            v.update(campaign_form_values(f))
            upload = request.files.get("list")
            try:
                if not v["subject"] or not v["body"]:
                    raise ValueError("Write a subject and a message.")
                if not upload or not upload.filename:
                    raise ValueError("Choose your Excel or CSV file with the email addresses.")
                people = extract_people(read_rows(upload.filename, upload.read()))
                now = A.now_utc().isoformat()
                name = v["name"] or upload.filename.rsplit(".", 1)[0][:80]
                cur = con.execute("INSERT INTO email_campaigns(name, subject, body, status, chunk_size, wait_min, wait_max, send_delay, created_at) "
                                  "VALUES(?,?,?,?,?,?,?,?,?) RETURNING id" if A.PG else
                                  "INSERT INTO email_campaigns(name, subject, body, status, chunk_size, wait_min, wait_max, send_delay, created_at) "
                                  "VALUES(?,?,?,?,?,?,?,?,?)",
                                  (name, v["subject"], v["body"], "draft", v["chunk_size"], v["wait_min"], v["wait_max"], v["send_delay"], now))
                cid = cur.fetchone()["id"] if A.PG else cur.lastrowid
                con.commit()
                n = add_recipients(con, cid, people, c)
                msg = f"List loaded: {n['ok']} people ready"
                for key, label in (("duplicate", "duplicates removed"), ("invalid", "invalid addresses ignored"),
                                   ("skipped", "skipped (do-not-email list or emailed before)")):
                    if n[key]:
                        msg += f", {n[key]} {label}"
                if n["bad_examples"]:
                    msg += " (e.g. " + ", ".join(n["bad_examples"]) + ")"
                flash(msg + ". Check everything below, send yourself a test, then press Run automation.")
                return redirect(url_for("email_campaign", cid=cid))
            except ValueError as e:
                flash(str(e))
        return render_template("email_campaign_new.html", tab="new", v=v)

    @app.get("/admin/email/campaign/<int:cid>", endpoint="email_campaign")
    @A.admin_required
    def email_campaign(cid):
        con = A.db()
        ensure_tables(con)
        camp = con.execute("SELECT * FROM email_campaigns WHERE id=?", (cid,)).fetchone() or abort(404)
        flt = request.args.get("status", "")
        if flt not in ("pending", "sent", "failed", "skipped"):
            flt = ""
        page = clamp(request.args.get("page"), 1, 100000, 1)
        n = counts_of(con, cid)
        total = n[flt] if flt else n["total"]
        where, args = ("AND status=?", (cid, flt)) if flt else ("", (cid,))
        rows = con.execute(f"SELECT * FROM email_recipients WHERE campaign_id=? {where} ORDER BY id LIMIT {RECIPIENT_PAGE} OFFSET {(page - 1) * RECIPIENT_PAGE}", args).fetchall()
        c = cfg(con)
        return render_template("email_campaign.html", tab="home", camp=camp, n=n, rows=rows, flt=flt, page=page,
                               pages=max(1, math.ceil(total / RECIPIENT_PAGE)), smtp_ok=smtp_ready(c), st=status_data(con, cid),
                               default_to=c["from_email"])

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
                subject, body = f.get("subject", "").strip(), f.get("body", "").strip()
                if f.get("subject") is not None and subject and body:
                    vals.update(subject=subject, body=body)
                set_campaign(con, cid, **vals)
                flash("Saved. New numbers apply from the next mail on.")
        elif what in ("start", "resume"):
            if not smtp_ready(c):
                flash("Fill in the sending settings first (Email > Settings).")
                return redirect(url_for("email_settings"))
            if counts_of(con, cid)["pending"] == 0:
                flash("Nobody is waiting to be emailed in this campaign.")
            else:
                set_campaign(con, cid, status="running", next_run_at=A.now_utc().isoformat(), fail_streak=0, last_error="",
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
        elif what == "delete":
            if camp["status"] == "running":
                flash("Pause the campaign first.")
            else:
                con.execute("DELETE FROM email_recipients WHERE campaign_id=?", (cid,))
                con.execute("DELETE FROM email_campaigns WHERE id=?", (cid,))
                con.commit()
                flash("Campaign deleted.")
                return redirect(url_for("email_home"))
        elif what == "test":
            to = clean_email(f.get("to"))
            if not to:
                flash("Type a valid address for the test mail.")
            elif not smtp_ready(c):
                flash("Fill in the sending settings first.")
            else:
                try:
                    send_one(c, to, "[TEST] " + personalize(camp["subject"], "Sample Name", to),
                             personalize(camp["body"], "Sample Name", to), footer=True)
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
        w.writerow(["Email", "Name", "Status", "Error", "Sent at"])
        for r in con.execute("SELECT * FROM email_recipients WHERE campaign_id=? AND status=? ORDER BY id", (cid, flt)).fetchall():
            w.writerow([r["email"], r["name"], r["status"], r["error"], r["sent_at"] or ""])
        return Response(out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=campaign-{cid}-{flt}.csv"})

    @app.get("/api/cron/email", endpoint="email_cron")
    def email_cron():
        secret = os.environ.get("CRON_SECRET", "")
        if not secret or not secrets.compare_digest(request.headers.get("Authorization", ""), f"Bearer {secret}"):
            abort(401)
        return jsonify(run_all_ticks())
