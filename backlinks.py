"""Admin > Backlink emails: outreach to scholarship sites and community blogs asking for a backlink.

Gemini (through the connector) finds new sites and writes a short friendly mail for each; this site checks that
nobody was contacted twice, sends the mails with Resend and keeps every address and the exact mail that was sent,
so the admin page can show them. Tools added to the connector: list_backlink_emails, send_backlink_emails.
"""
import html
import re
import time

from flask import flash, redirect, render_template, request, url_for

import connector
import mailer

A = None  # the app module, set by init()
MAX_PER_CALL = 30          # Resend allows 2 calls a second; 30 mails fit in Vercel's 60 s limit
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")
FREE_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "outlook.com", "hotmail.com", "live.com", "icloud.com",
             "proton.me", "protonmail.com", "aol.com", "gmx.com", "mail.com", "yandex.com"}

TABLE = """CREATE TABLE IF NOT EXISTS backlink_emails(
  id {PK}, email TEXT NOT NULL UNIQUE, domain TEXT NOT NULL DEFAULT '', site_name TEXT NOT NULL DEFAULT '',
  subject TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
  error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, sent_at TEXT)"""


def ensure_table(con):
    con.execute(TABLE.replace("{PK}", "SERIAL PRIMARY KEY" if A.PG else "INTEGER PRIMARY KEY AUTOINCREMENT"))
    con.commit()


def clean_email(value):
    email = (value or "").strip().strip("<>").lower()
    return email if len(email) <= 254 and EMAIL_RE.match(email) else ""


def domain_of(email):
    return email.rsplit("@", 1)[-1]


def signature(base, latest):
    text = ("\n\nThank you for your time!\n\nEngr. Umair Hassan\nFounder, ScholarHunt\n" + base + "\n")
    if latest:
        text += f"\nOur latest post, if you want a look: {latest['title']}\n{base}/post/{latest['slug']}\n"
    text += "\nIf you would rather not hear from us, just reply \"no thanks\" and I will not email you again."
    return text


def to_html(text):
    e = html.escape(text)
    e = re.sub(r"(https?://[^\s<]+)", r'<a href="\1">\1</a>', e)
    return ('<div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:24px;color:#222222;">'
            + e.replace("\n", "<br>") + "</div>")


def latest_post(con):
    return con.execute("SELECT title, slug FROM posts WHERE status='published' AND slug NOT LIKE 'sample-%' "
                       "ORDER BY id DESC LIMIT 1").fetchone()


# ------------------------------------------------------------------ connector tools

def t_list(a):
    con = A.db()
    ensure_table(con)
    rows = con.execute("SELECT email, domain, site_name, status, created_at FROM backlink_emails ORDER BY id DESC").fetchall()
    base, post = connector.base_url(), latest_post(con)
    return {
        "already_contacted_count": len(rows),
        "already_contacted": [{"email": r["email"], "site": r["site_name"], "status": r["status"]} for r in rows],
        "latest_post": {"title": post["title"], "url": f"{base}/post/{post['slug']}"} if post else None,
        "about_us": "ScholarHunt (" + base + ") is a new free website by Engr. Umair Hassan that shares scholarships, fellowships, "
                    "internships and jobs from around the world to help students study and grow internationally.",
        "how_to_work": [
            "1. Find NEW sites that are not in already_contacted: scholarship platforms, education and student blogs, "
            "community and NGO sites that help students. Use a real contact address you saw on the site's contact/about page "
            "(never guess or invent an address).",
            "2. For each site write a short, polite, friendly plain-text mail (about 90-140 words): say who Umair is, what ScholarHunt "
            "does for the community, praise something specific on THEIR site, and ask if they would consider a backlink post or mention "
            "(a guest post, a resource-page link or a feature). Make every mail different. No promises, no pressure, no pretending to be "
            "someone else. Do NOT add a signature: the site adds name, website, latest post link and an opt-out line.",
            "3. Call send_backlink_emails with the list (default 20). The site skips repeats, sends with Resend and saves everything in "
            "Admin > Backlink emails.",
        ],
    }


def t_send(a):
    items = a.get("emails")
    if not isinstance(items, list) or not items:
        raise connector.ToolError("Send 'emails': a list of {email, site_name, subject, message}.")
    if not mailer.api_key():
        raise connector.ToolError("RESEND_API_KEY is not set in the server environment, so nothing can be sent.")
    con = A.db()
    ensure_table(con)
    base, post = connector.base_url(), latest_post(con)
    own = (A.public_base(con) or base).split("//")[-1].split("/")[0].lower()
    reply_to = A.get_setting(con, "contact_email") or None
    known = {r["domain"] for r in con.execute("SELECT domain FROM backlink_emails")}
    sent, skipped, failed, started = [], [], [], time.time()
    for item in items[:MAX_PER_CALL]:
        item = item if isinstance(item, dict) else {}
        email = clean_email(item.get("email"))
        subject = " ".join(str(item.get("subject") or "").split())[:150]
        message = str(item.get("message") or "").strip()[:4000]
        site = " ".join(str(item.get("site_name") or "").split())[:120]
        shown = email or str(item.get("email"))[:80]
        if not email or not subject or len(message) < 40:
            skipped.append({"email": shown, "why": "needs a valid email, a subject and a message of at least 40 characters"})
            continue
        domain = domain_of(email)
        if domain == own or domain.endswith("." + own):
            skipped.append({"email": email, "why": "that is our own website"})
            continue
        if domain not in FREE_MAIL and domain in known:
            skipped.append({"email": email, "why": "someone at this website was already contacted"})
            continue
        if time.time() - started > 45:
            skipped.append({"email": email, "why": "ran out of time, send it again in the next call"})
            continue
        body = message + signature(base, post)
        row = con.execute("SELECT status FROM backlink_emails WHERE email=?", (email,)).fetchone()
        if row and row["status"] != "failed":
            skipped.append({"email": email, "why": "already contacted"})
            continue
        now = A.now_utc().isoformat()
        if row:
            con.execute("UPDATE backlink_emails SET site_name=?, subject=?, body=?, status='sending', error='' WHERE email=?",
                        (site, subject, body, email))
        else:
            con.execute("INSERT INTO backlink_emails(email, domain, site_name, subject, body, status, created_at) "
                        "VALUES(?,?,?,?,?,'sending',?)", (email, domain, site, subject, body, now))
        con.commit()  # claimed before sending, so a parallel call can never mail the same person twice
        payload = {"from": mailer.sender(), "to": [email], "subject": subject, "text": body, "html": to_html(body)}
        if reply_to:
            payload["reply_to"] = reply_to
        try:
            mailer._post("/emails", payload)
            con.execute("UPDATE backlink_emails SET status='sent', sent_at=? WHERE email=?", (A.now_utc().isoformat(), email))
            known.add(domain)
            sent.append({"email": email, "site": site})
        except (mailer.MailError, OSError) as e:
            con.execute("UPDATE backlink_emails SET status='failed', error=? WHERE email=?", (str(e)[:300], email))
            failed.append({"email": email, "error": str(e)[:200]})
        con.commit()
        time.sleep(0.55)  # Resend allows 2 requests a second
    if len(items) > MAX_PER_CALL:
        skipped.append({"email": "(rest of the list)", "why": f"at most {MAX_PER_CALL} mails per call: send the remaining ones in a new call"})
    return {"sent_count": len(sent), "sent": sent, "skipped": skipped, "failed": failed,
            "note": "Every sent mail is saved in Admin > Backlink emails."}


NEW_TOOLS = [
    ("list_backlink_emails",
     "START of backlink outreach: lists every address already contacted (so you only pick NEW sites), our latest post and a short "
     "description of ScholarHunt, and explains how to write the mails.", connector.obj({}), t_list),
    ("send_backlink_emails",
     "Send backlink-request mails (default 20, max 30 per call). Each item: email (real address from the site's contact page), "
     "site_name, subject, message (plain text, friendly and polite; no signature). The site skips repeats, sends through Resend, adds the "
     "signature and our latest post link, and saves each mail in Admin > Backlink emails.",
     connector.obj({"emails": {"type": "array", "items": connector.obj({
         "email": {"type": "string"}, "site_name": {"type": "string"},
         "subject": {"type": "string"}, "message": {"type": "string"}}, ["email", "subject", "message"])}}, ["emails"]), t_send),
]


# ------------------------------------------------------------------ admin page

def init(app_module):
    global A
    A = app_module
    app = A.app
    for name, desc, schema, fn in NEW_TOOLS:
        connector.TOOL_MAP[name] = (desc, schema, fn)

    @app.get("/admin/backlinks", endpoint="backlinks_page")
    @A.admin_required
    def backlinks_page():
        con = A.db()
        ensure_table(con)
        rows = con.execute("SELECT * FROM backlink_emails ORDER BY id DESC LIMIT 1000").fetchall()
        counts = {s: sum(1 for r in rows if r["status"] == s) for s in ("sent", "failed", "sending", "manual")}
        return render_template("backlinks.html", rows=rows, counts=counts)

    @app.post("/admin/backlinks/mark", endpoint="backlinks_mark")
    @A.admin_required
    def backlinks_mark():
        """Addresses contacted outside this site: saved so Gemini never writes to them again."""
        con = A.db()
        ensure_table(con)
        added = 0
        for raw in re.split(r"[\s,;]+", request.form.get("emails", "")):
            email = clean_email(raw)
            if email and not con.execute("SELECT 1 FROM backlink_emails WHERE email=?", (email,)).fetchone():
                con.execute("INSERT INTO backlink_emails(email, domain, status, created_at, sent_at) VALUES(?,?,'manual',?,?)",
                            (email, domain_of(email), A.now_utc().isoformat(), A.now_utc().isoformat()))
                added += 1
        con.commit()
        flash(f"Saved {added} address(es) as already contacted.")
        return redirect(url_for("backlinks_page"))
