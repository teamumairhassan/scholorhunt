"""ScholarHunt: scholarship website with admin panel, daily queue and Zernio posting.

Runs on Vercel (serverless) with a Postgres database (set DATABASE_URL), and locally with SQLite.
"""
import base64
import html as html_lib
import io
import json
import os
import sys
import re
import random
import secrets
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime, time as dtime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo

from markupsafe import Markup, escape
from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template, request,
                   session, url_for)
from PIL import Image, ImageFilter, ImageOps
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from icons import ICONS
from pages import PAGES
from guides import GUIDES
from guide_pdfs import PDFS as GUIDE_PDFS
import mailer
import richtext
import samples
import zernio

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("SCHOLARHUNT_DATA", os.path.join(ROOT, "data"))  # local SQLite file only
DB = os.path.join(DATA, "scholarhunt.db")
DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or ""
PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))
ON_VERCEL = bool(os.environ.get("VERCEL"))
# Behind a reverse proxy (nginx, Caddy, Cloudflare...) that terminates https: trust its X-Forwarded-* headers.
# Set BEHIND_PROXY=1 on your own server. (Vercel is always treated as a proxy.)
BEHIND_PROXY = ON_VERCEL or os.environ.get("BEHIND_PROXY", "").strip().lower() in ("1", "true", "yes", "on")
# Optional fixed public address of the site, e.g. https://example.com . Used for connector/OAuth links when set.
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
if PG:
    import psycopg
    from psycopg.rows import dict_row
elif ON_VERCEL:
    raise RuntimeError("DATABASE_URL is not set. In Vercel open Storage, add a Neon Postgres database to "
                       "this project, then redeploy.")
BERLIN = ZoneInfo("Europe/Berlin")
DEFAULT_PER_DAY = 8   # queued posts published per German day; changeable in Admin
MAX_PER_DAY = 48
PER_PAGE = 12      # Latest Articles: 3 rows of 4
PER_SECTION = 8    # each category block on the home page: 2 rows of 4
TIKTOK_LEVELS = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")
# TikTok recovery (2027-01-01): it was getting every main post twice (photo + static
# video, ~16/day) and zero For You distribution. Pause a few days to let spam signals
# decay, then at most 2 video copies a day, only for near-deadline posts. Never a
# photo copy as well: one post, at most one TikTok copy.
TIKTOK_PAUSE_UNTIL = "2027-01-04"  # Berlin date; no TikTok sends before this day
TIKTOK_MAX_PER_DAY = 2
TIKTOK_DEADLINE_WINDOW_DAYS = 30

CATEGORIES = {
    "bs-ms-scholarships": "BS MS Scholarships",
    "phd-scholarships": "PhD Scholarships",
    "postdoc-fellowships": "PostDoc Fellowships",
    "summer-schools": "Summer Schools",
    "conferences": "Conferences",
    "internships": "Internships",
    "jobs": "Jobs",
}


# Country pages (/scholarships/<slug>): slug -> (display name, aliases found in titles/designs)
COUNTRIES = {
    "china": ("China", ("china", "chinese")),
    "malaysia": ("Malaysia", ("malaysia", "malaysian")),
    "germany": ("Germany", ("germany", "german")),
    "turkey": ("Turkey", ("turkey", "türkiye", "turkiye", "turkish")),
    "canada": ("Canada", ("canada", "canadian")),
    "netherlands": ("Netherlands", ("netherlands", "dutch", "holland")),
    "australia": ("Australia", ("australia", "australian")),
    "usa": ("USA", ("usa", "united states", "america", "american")),
    "sweden": ("Sweden", ("sweden", "swedish")),
    "south-korea": ("South Korea", ("south korea", "korea", "korean")),
    "uk": ("United Kingdom", ("united kingdom", "uk", "britain", "british", "england", "scotland", "wales")),
    "italy": ("Italy", ("italy", "italian")),
    "japan": ("Japan", ("japan", "japanese")),
    "france": ("France", ("france", "french")),
    "spain": ("Spain", ("spain", "spanish")),
    "ireland": ("Ireland", ("ireland", "irish")),
    "romania": ("Romania", ("romania", "romanian")),
    "brunei": ("Brunei", ("brunei",)),
    "hungary": ("Hungary", ("hungary", "hungarian")),
    "indonesia": ("Indonesia", ("indonesia", "indonesian")),
    "india": ("India", ("india", "indian")),
    "pakistan": ("Pakistan", ("pakistan", "pakistani")),
    "saudi-arabia": ("Saudi Arabia", ("saudi arabia", "saudi")),
    "qatar": ("Qatar", ("qatar",)),
    "uae": ("UAE", ("uae", "united arab emirates", "emirates")),
    "singapore": ("Singapore", ("singapore",)),
    "new-zealand": ("New Zealand", ("new zealand",)),
    "norway": ("Norway", ("norway", "norwegian")),
    "finland": ("Finland", ("finland", "finnish")),
    "denmark": ("Denmark", ("denmark", "danish")),
    "belgium": ("Belgium", ("belgium", "belgian")),
    "austria": ("Austria", ("austria", "austrian")),
    "switzerland": ("Switzerland", ("switzerland", "swiss")),
    "poland": ("Poland", ("poland", "polish")),
    "portugal": ("Portugal", ("portugal", "portuguese")),
    "greece": ("Greece", ("greece", "greek")),
    "brazil": ("Brazil", ("brazil", "brazilian")),
    "mexico": ("Mexico", ("mexico", "mexican")),
    "south-africa": ("South Africa", ("south africa",)),
    "egypt": ("Egypt", ("egypt", "egyptian")),
    "thailand": ("Thailand", ("thailand", "thai")),
    "vietnam": ("Vietnam", ("vietnam", "vietnamese")),
    "taiwan": ("Taiwan", ("taiwan",)),
    "hong-kong": ("Hong Kong", ("hong kong",)),
    "russia": ("Russia", ("russia", "russian")),
    "europe": ("Europe", ("europe", "european")),
}
COUNTRY_CODES = {"cn": "china", "my": "malaysia", "de": "germany", "tr": "turkey", "ca": "canada",
                 "nl": "netherlands", "au": "australia", "us": "usa", "se": "sweden", "kr": "south-korea",
                 "gb": "uk", "it": "italy", "jp": "japan", "fr": "france", "es": "spain", "ie": "ireland",
                 "ro": "romania", "bn": "brunei", "hu": "hungary", "id": "indonesia", "in": "india",
                 "pk": "pakistan", "sa": "saudi-arabia", "qa": "qatar", "ae": "uae", "sg": "singapore",
                 "nz": "new-zealand", "no": "norway", "fi": "finland", "dk": "denmark", "be": "belgium",
                 "at": "austria", "ch": "switzerland", "pl": "poland", "pt": "portugal", "gr": "greece",
                 "br": "brazil", "mx": "mexico", "za": "south-africa", "eg": "egypt", "th": "thailand",
                 "vn": "vietnam", "tw": "taiwan", "hk": "hong-kong", "ru": "russia"}
DEGREE_BY_CATEGORY = {"bs-ms-scholarships": "Bachelor's / Master's", "phd-scholarships": "PhD",
                      "postdoc-fellowships": "PostDoc", "summer-schools": "Summer School",
                      "conferences": "Conference", "internships": "Internship", "jobs": "Job"}


def country_slug(value):
    """'Germany' / 'de' / 'United Kingdom' -> the /scholarships/<slug> slug, or ''."""
    v = re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    if v in COUNTRIES:
        return v
    if v in COUNTRY_CODES:
        return COUNTRY_CODES[v]
    for slug, (name, aliases) in COUNTRIES.items():
        if v == re.sub(r"[^a-z0-9]+", "-", name.lower()) or v.replace("-", " ") in aliases:
            return slug
    return ""


def _design_dict(design):
    try:
        d = json.loads(design or "{}")
        return d if isinstance(d, dict) else {}
    except (ValueError, TypeError):
        return {}


def derive_country(title="", design=""):
    """Host country slug from the design card (country / Host Country fact), else from the title."""
    spec = _design_dict(design)
    for value in (spec.get("country"), spec.get("location")):
        if slug := country_slug(value):
            return slug
    for rows in (spec.get("facts"), spec.get("key_details")):
        for row in rows or []:
            if isinstance(row, dict) and re.search(r"country|location", str(row.get("label", "")), re.I):
                if slug := country_slug(row.get("value")):
                    return slug
    text = " " + re.sub(r"[^a-z0-9]+", " ", (title or "").lower()) + " "
    best = ""
    for slug, (_name, aliases) in COUNTRIES.items():
        for alias in aliases:
            if f" {alias} " in text and len(alias) > len(best):
                best, found = alias, slug
    return found if best else ""


_MONTHS = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"), 1)}


def parse_deadline(text):
    """'15 February 2027' / 'February 15, 2027' / '2027-02-15' -> '2027-02-15', else ''."""
    t = str(text or "")
    m = re.search(r"\b(20\d\d)-(\d{1,2})-(\d{1,2})\b", t)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\s+(20\d\d)\b", t)
        if m and m.group(2).lower() in _MONTHS:
            d, mo, y = int(m.group(1)), _MONTHS[m.group(2).lower()], int(m.group(3))
        else:
            m = re.search(r"\b([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)\b", t)
            if not (m and m.group(1).lower() in _MONTHS):
                return ""
            mo, d, y = _MONTHS[m.group(1).lower()], int(m.group(2)), int(m.group(3))
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return ""


def derive_deadline(design="", social_html=""):
    spec = _design_dict(design)
    if (d := parse_deadline(spec.get("deadline"))):
        return d
    plain = re.sub(r"<[^>]+>", " ", social_html or "")
    m = re.search(r"[Dd]eadline[:\s]*([^\n<]{0,60})", plain)
    return parse_deadline(m.group(1)) if m else ""


def post_country(post):
    try:
        stored = post["country"]
    except Exception:
        stored = ""
    return country_slug(stored) or derive_country(post["title"], post["design"] if "design" in post.keys() else "")


def post_deadline(post):
    try:
        stored = post["deadline_date"]
    except Exception:
        stored = ""
    return parse_deadline(stored) or derive_deadline(
        post["design"] if "design" in post.keys() else "", post["social_html"] if "social_html" in post.keys() else "")


def deadline_info(post):
    """{'date', 'label', 'days', 'passed'} for cards/article, or None when no deadline is known."""
    iso = post_deadline(post)
    if not iso:
        return None
    d = date.fromisoformat(iso)
    days = (d - datetime.now(BERLIN).date()).days
    label = f"{d:%B} {d.day}, {d.year}"
    if days < 0:
        text, short = "Deadline Passed", "Passed"
    elif days == 0:
        text, short = "Deadline: Today", "Today"
    elif days == 1:
        text, short = "Deadline: Tomorrow", "in 1 day"
    else:
        text, short = f"Deadline in {days} days", f"in {days} days"
    return {"date": iso, "label": label, "days": days, "passed": days < 0, "text": text, "short": short}


SOCIALS = [  # (setting key, label, Font Awesome brand icon file, colour) - order of the Join Us icons
    ("facebook", "Facebook", "facebook", "#1877f2"),
    ("youtube", "YouTube", "youtube", "#ff0000"),
    ("whatsapp_channel", "WhatsApp Channel", "whatsapp", "#25d366"),
    ("instagram", "Instagram", "instagram", "#e1306c"),
    ("tiktok", "TikTok", "tiktok", "#010101"),
    ("linkedin", "LinkedIn", "linkedin-in", "#0a66c2"),
    ("telegram", "Telegram", "telegram", "#229ed9"),
    ("threads", "Threads", "threads", "#000000"),
    ("pinterest", "Pinterest", "pinterest", "#e60023"),
    ("x", "X", "x-twitter", "#000000"),
]


SCHEMA = """
CREATE TABLE IF NOT EXISTS posts(
  id {PK}, slug TEXT UNIQUE, title TEXT NOT NULL, category TEXT NOT NULL,
  content_html TEXT NOT NULL, social_html TEXT NOT NULL, thumb TEXT NOT NULL, social_image TEXT NOT NULL,
  fancy INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL, created_at TEXT NOT NULL,
  published_at TEXT, share_count INTEGER NOT NULL DEFAULT 0, position INTEGER,
  official_url TEXT NOT NULL DEFAULT '', apply_url TEXT NOT NULL DEFAULT '', emailed_at TEXT, design TEXT NOT NULL DEFAULT '',
  deadline_date TEXT NOT NULL DEFAULT '', country TEXT NOT NULL DEFAULT '',
  degree_level TEXT NOT NULL DEFAULT '', funding_type TEXT NOT NULL DEFAULT '', audience TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS api_keys(
  id {PK}, label TEXT NOT NULL, api_key TEXT NOT NULL UNIQUE,
  accounts TEXT NOT NULL DEFAULT '[]', disabled TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS deliveries(
  post_id INTEGER NOT NULL, key_id INTEGER NOT NULL, status TEXT NOT NULL, detail TEXT,
  zernio_post_id TEXT, idem TEXT NOT NULL, payload TEXT, updated_at TEXT,
  PRIMARY KEY(post_id, key_id));
CREATE TABLE IF NOT EXISTS subscribers(email TEXT PRIMARY KEY, created_at TEXT, confirmed_at TEXT, confirm_sent_at TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS media(name TEXT PRIMARY KEY, data {BLOB} NOT NULL);
CREATE TABLE IF NOT EXISTS login_attempts(ip TEXT NOT NULL, ts BIGINT NOT NULL);
CREATE TABLE IF NOT EXISTS comments(
  id {PK}, post_id INTEGER NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL, website TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL, created_at TEXT NOT NULL, reply TEXT NOT NULL DEFAULT '', replied_at TEXT);
CREATE TABLE IF NOT EXISTS email_log(post_id INTEGER NOT NULL, email TEXT NOT NULL, sent_at TEXT NOT NULL, PRIMARY KEY(post_id, email));
CREATE TABLE IF NOT EXISTS library(
  id {PK}, filename TEXT NOT NULL, label TEXT NOT NULL, label_key TEXT NOT NULL, kind TEXT NOT NULL,
  media TEXT NOT NULL, preview TEXT NOT NULL, width INTEGER NOT NULL DEFAULT 0, height INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, used_at TEXT, used_post_id INTEGER);
CREATE TABLE IF NOT EXISTS design_templates(
  id {PK}, name TEXT NOT NULL, layout TEXT NOT NULL, theme TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS visits(
  id {PK}, ts TEXT NOT NULL, day TEXT NOT NULL, vid TEXT NOT NULL, kind TEXT NOT NULL, path TEXT NOT NULL,
  country TEXT NOT NULL DEFAULT '', city TEXT NOT NULL DEFAULT '', device TEXT NOT NULL DEFAULT '',
  os TEXT NOT NULL DEFAULT '', browser TEXT NOT NULL DEFAULT '', lang TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS visits_day_idx ON visits(day, kind);
CREATE TABLE IF NOT EXISTS sounds(
  id {PK}, name TEXT NOT NULL, data {BLOB} NOT NULL, seconds REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS social_comments(
  id {PK}, key_id INTEGER NOT NULL, account_id TEXT NOT NULL, platform TEXT NOT NULL, zpost_id TEXT NOT NULL,
  comment_id TEXT NOT NULL, author TEXT NOT NULL DEFAULT '', handle TEXT NOT NULL DEFAULT '', message TEXT NOT NULL, created TEXT NOT NULL DEFAULT '',
  post_title TEXT NOT NULL DEFAULT '', post_id INTEGER NOT NULL DEFAULT 0, caption TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL, category TEXT NOT NULL DEFAULT '', reply TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL DEFAULT '', UNIQUE(account_id, comment_id));
CREATE TABLE IF NOT EXISTS video_deliveries(
  post_id INTEGER NOT NULL, key_id INTEGER NOT NULL, status TEXT NOT NULL, detail TEXT,
  zernio_post_id TEXT, idem TEXT NOT NULL, payload TEXT, updated_at TEXT,
  PRIMARY KEY(post_id, key_id));
CREATE TABLE IF NOT EXISTS story_deliveries(
  post_id INTEGER NOT NULL, key_id INTEGER NOT NULL, status TEXT NOT NULL, detail TEXT,
  zernio_post_id TEXT, idem TEXT NOT NULL, payload TEXT, updated_at TEXT,
  PRIMARY KEY(post_id, key_id));
CREATE TABLE IF NOT EXISTS telegram_deliveries(
  post_id INTEGER NOT NULL, account_id TEXT NOT NULL, key_id INTEGER NOT NULL, status TEXT NOT NULL, detail TEXT,
  zernio_post_id TEXT, idem TEXT NOT NULL, payload TEXT, updated_at TEXT,
  PRIMARY KEY(post_id, account_id));
CREATE TABLE IF NOT EXISTS extra_reel_deliveries(
  post_id INTEGER NOT NULL, account_id TEXT NOT NULL, key_id INTEGER NOT NULL, status TEXT NOT NULL, detail TEXT,
  zernio_post_id TEXT, idem TEXT NOT NULL, payload TEXT, updated_at TEXT,
  PRIMARY KEY(post_id, account_id));
CREATE TABLE IF NOT EXISTS users(
  id {PK}, name TEXT NOT NULL DEFAULT '', email TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS saved_posts(
  user_id INTEGER NOT NULL, post_id INTEGER NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY(user_id, post_id));
CREATE TABLE IF NOT EXISTS inbox_events(
  event_id TEXT PRIMARY KEY,
  payload_sha256 TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  official_url TEXT NOT NULL DEFAULT '',
  apply_url TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL,
  post_id INTEGER,
  attempts INTEGER NOT NULL DEFAULT 0,
  result_json TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL);
"""


def schema_statements():
    sql = SCHEMA.replace("{PK}", "SERIAL PRIMARY KEY" if PG else "INTEGER PRIMARY KEY AUTOINCREMENT") \
        .replace("{BLOB}", "BYTEA" if PG else "BLOB")
    return [stmt for stmt in sql.split(";") if stmt.strip()]
SAMPLE_SLUGS = tuple(f"sample-{i}" for i in range(len(samples.SAMPLES)))
SAMPLE_SQL = "slug IN (" + ",".join("?" * len(SAMPLE_SLUGS)) + ")"


class Conn:
    """One database connection. Postgres on Vercel, SQLite for local use; same SQL for both (? marks)."""

    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, args=()):
        if PG:
            return self.raw.execute(sql.replace("%", "%%").replace("?", "%s"), tuple(args))
        return self.raw.execute(sql, args)

    def lock(self):
        """Start a transaction that only one process at a time can hold."""
        if PG:
            self.raw.execute("SELECT pg_advisory_xact_lock(727001)")
        else:
            self.raw.execute("BEGIN IMMEDIATE")

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()


def connect():
    if PG:
        # prepare_threshold=None keeps it safe behind Neon's connection pooler
        return Conn(psycopg.connect(DATABASE_URL, row_factory=dict_row, prepare_threshold=None, connect_timeout=15))
    os.makedirs(DATA, exist_ok=True)
    raw = sqlite3.connect(DB, timeout=30)
    raw.row_factory = sqlite3.Row
    return Conn(raw)


def now_utc():
    return datetime.now(timezone.utc)


def get_setting(con, key, default=""):
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(con, key, value):
    con.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def migrate(con):
    """Older databases: add the two button-link columns to posts and the image library table."""
    for table in ("library", "comments", "email_log", "design_templates", "visits", "sounds", "video_deliveries", "story_deliveries", "telegram_deliveries", "extra_reel_deliveries", "social_comments", "users", "saved_posts", "inbox_events"):
        con.execute(next(st for st in schema_statements() if f"TABLE IF NOT EXISTS {table}(" in st))
    con.execute(next(st for st in schema_statements() if "INDEX IF NOT EXISTS visits_day_idx" in st))
    con.commit()
    # Share counts are real only: no seeding. Counts are not shown publicly.
    try:  # social_comments got a column for the @username
        con.execute("SELECT handle FROM social_comments LIMIT 1")
    except Exception:
        con.rollback()
        con.execute("ALTER TABLE social_comments ADD COLUMN handle TEXT NOT NULL DEFAULT ''")
        con.commit()
    for col in ("official_url", "apply_url"):
        try:
            con.execute(f"SELECT {col} FROM posts LIMIT 1")
        except Exception:
            con.rollback()
            con.execute(f"ALTER TABLE posts ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            con.commit()
    try:
        con.execute("SELECT confirmed_at FROM subscribers LIMIT 1")
    except Exception:  # subscribers from before confirmation existed stay on the list
        con.rollback()
        con.execute("ALTER TABLE subscribers ADD COLUMN confirmed_at TEXT")
        con.execute("ALTER TABLE subscribers ADD COLUMN confirm_sent_at TEXT")
        con.execute("UPDATE subscribers SET confirmed_at=created_at WHERE confirmed_at IS NULL")
        con.commit()
    try:
        con.execute("SELECT emailed_at FROM posts LIMIT 1")
    except Exception:
        con.rollback()
        con.execute("ALTER TABLE posts ADD COLUMN emailed_at TEXT")
        con.commit()
    try:  # posts made with the designer keep their design so the website can draw the thumbnail as sharp SVG
        con.execute("SELECT design FROM posts LIMIT 1")
    except Exception:
        con.rollback()
        con.execute("ALTER TABLE posts ADD COLUMN design TEXT NOT NULL DEFAULT ''")
        con.commit()
    for col in ("deadline_date", "country", "degree_level", "funding_type", "audience", "updated_at"):  # structured fields / social audience
        try:
            con.execute(f"SELECT {col} FROM posts LIMIT 1")
        except Exception:
            con.rollback()
            con.execute(f"ALTER TABLE posts ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            con.commit()
    con.execute("UPDATE posts SET updated_at=COALESCE(NULLIF(published_at,''), created_at) WHERE updated_at=''")
    con.commit()
    # backfill structured fields from the design card / title where they are still empty
    for r in con.execute("SELECT id, title, category, design, social_html, deadline_date, country, degree_level, funding_type "
                         "FROM posts WHERE deadline_date='' OR country='' OR degree_level='' OR funding_type=''").fetchall():
        vals = {"deadline_date": r["deadline_date"] or derive_deadline(r["design"], r["social_html"]),
                "country": r["country"] or derive_country(r["title"], r["design"]),
                "degree_level": r["degree_level"] or DEGREE_BY_CATEGORY.get(r["category"], ""),
                "funding_type": r["funding_type"] or ("Fully Funded" if "fully funded" in (r["title"] + r["social_html"]).lower() else "")}
        if any(vals[k] != r[k] for k in vals):
            con.execute("UPDATE posts SET deadline_date=?, country=?, degree_level=?, funding_type=? WHERE id=?",
                        (vals["deadline_date"], vals["country"], vals["degree_level"], vals["funding_type"], r["id"]))
    con.commit()


def init_db():
    """Create tables and first-run content if needed; returns the session secret."""
    con = connect()
    try:
        try:  # fast path on a warm database: one query
            if get_setting(con, "seeded") and get_setting(con, "password") and get_setting(con, "secret"):
                migrate(con)
                return get_setting(con, "secret")
        except Exception:  # tables do not exist yet
            con.rollback()
        if PG:
            con.execute("SELECT pg_advisory_xact_lock(727002)")  # several cold starts at once: take turns
        for stmt in schema_statements():
            con.execute(stmt)
        first_password = os.environ.get("ADMIN_PASSWORD") or "admin999"
        for key, value in (("secret", secrets.token_hex(32)), ("password", generate_password_hash(first_password))):
            con.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT DO NOTHING", (key, value))
        if not get_setting(con, "seeded"):
            samples.seed(con, ROOT)
            set_setting(con, "seeded", "1")
        con.commit()
        return get_setting(con, "secret")
    finally:
        con.close()


app = Flask(__name__, static_folder=os.path.join(ROOT, "public", "static"))
if BEHIND_PROXY:  # trust the proxy for the real client address, https and host name
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.secret_key = init_db()
app.config.update(MAX_CONTENT_LENGTH=4 * 1024 * 1024,  # Vercel rejects request bodies over 4.5 MB anyway
                  MAX_FORM_MEMORY_SIZE=4 * 1024 * 1024, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=BEHIND_PROXY or PUBLIC_URL.startswith("https://"), PERMANENT_SESSION_LIFETIME=timedelta(hours=12))


def db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(_):
    con = g.pop("db", None)
    if con:
        con.close()


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


CSRF_EXEMPT = {"zernio_webhook", "zernio_process", "zernio_deliver", "unsubscribe", "confirm", "count_share", "track_click", "mcp", "api_tool", "oauth_token", "oauth_register", "oauth_revoke", "email_seen", "email_join"}  # no cookies: they use tokens


@app.before_request
def check_csrf():
    if request.method == "POST" and request.endpoint not in CSRF_EXEMPT:
        sent = request.form.get("csrf") or request.headers.get("X-CSRF")
        if not sent or not secrets.compare_digest(sent, session.get("csrf") or ""):
            abort(400, "Your session expired. Go back, reload the page and try again.")


def admin_required(f):
    @wraps(f)
    def inner(*a, **kw):
        if not session.get("admin"):
            return redirect(url_for("login"))
        return f(*a, **kw)
    return inner


def short_count(n):
    """1234 -> '1.2k' (rounded down, so the number never looks bigger than it is)."""
    n = int(n or 0)
    if n < 1000:
        return str(n)
    t = n // 100 / 10
    return (f"{t:.1f}".removesuffix(".0")) + "k"


app.add_template_filter(short_count, "kcount")


@app.template_filter("nicedate")
def nicedate(iso):
    if not iso:
        return ""
    d = datetime.fromisoformat(iso).astimezone(BERLIN)
    return f"{d:%B} {d.day}, {d.year}"


DEFAULT_DESC = ("Fully funded scholarships 2027 for international students, checked against official sources - "
                "who can apply, what is covered, deadlines and how to apply, in plain words.")


def site_url():
    """The address of the website: the one saved in Admin > Settings, otherwise the one being visited."""
    try:
        saved = get_setting(db(), "public_url").rstrip("/")
    except Exception:
        saved = ""
    return saved or PUBLIC_URL or request.url_root.rstrip("/")


def jsonld(data):
    """JSON for a <script type=application/ld+json> tag (safe to print as it is)."""
    return Markup(json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))


def faq_schema(content_html):
    """FAQPage structured data from a post's own visible FAQ section, or None.

    Only real on-page Q&A is used: a heading mentioning FAQ, followed by
    <strong>Question?</strong> Answer pairs. Nothing is invented; posts
    without at least two such pairs get no FAQ schema.
    """
    section = re.search(r"<h[23][^>]*>[^<]*\bFAQs?\b[^<]*</h[23]>(.*?)(?:<h2\b|\Z)",
                        content_html or "", re.I | re.S)
    if not section:
        return None
    pairs = re.findall(r"<strong>(.*?\?)\s*</strong>(.*?)(?=<strong>.*?\?\s*</strong>|\Z)",
                       section.group(1), re.S)
    entities = []
    for question, answer in pairs:
        q = re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", question))).strip()
        a = re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", answer))).strip()
        if 10 <= len(q) <= 300 and 20 <= len(a) <= 1000:
            entities.append({"@type": "Question", "name": q,
                             "acceptedAnswer": {"@type": "Answer", "text": a}})
    if len(entities) < 2:
        return None
    return {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": entities[:10]}


@app.before_request
def trailing_slash_redirect():
    """One canonical URL per page: /scholarships/ -> /scholarships (except the home page)."""
    if request.method in ("GET", "HEAD") and len(request.path) > 1 and request.path.endswith("/"):
        target = request.path.rstrip("/") or "/"
        if request.query_string:
            target += "?" + request.query_string.decode()
        return redirect(target, code=301)


@app.before_request
def www_redirect():
    """Old www.scholarhunt.site links (still in Google) go to the canonical non-www address."""
    host = request.host.split(":")[0].lower()
    if host.startswith("www."):
        target = f"{request.scheme}://{host[4:]}{request.path}"
        if request.query_string:
            target += "?" + request.query_string.decode()
        return redirect(target, code=301)


@app.after_request
def robots_header(resp):
    """Keep admin, forms and search results out of Google (no visible change for visitors)."""
    path = request.path
    if path.startswith(("/admin", "/unsubscribe", "/confirm", "/subscribe", "/api/", "/mcp", "/oauth", "/share", "/t/", "/account")) \
            or request.args.get("q") or request.args.get("partial") or path.startswith("/post/sample-"):
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    elif any(request.args.get(k) for k in ("country", "degree", "funding", "deadline", "category", "offset", "sec")):
        resp.headers["X-Robots-Tag"] = "noindex, follow"  # filter duplicates of the listing pages
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if path.startswith("/static/") and request.args.get("v"):
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp


@app.get("/ads.txt")
def ads_txt():
    return Response("google.com, pub-5374189109113161, DIRECT, f08c47fec0942fa0\n", mimetype="text/plain")


@app.get("/robots.txt")
def robots_txt():
    body = f"User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /api/\nDisallow: /account\n\nSitemap: {site_url()}/sitemap.xml\n"
    return Response(body, mimetype="text/plain")


@app.get("/sitemap.xml")
def sitemap_xml():
    base = site_url()
    newest = {r["category"]: (r["d"] or "")[:10] for r in db().execute(
        "SELECT category, MAX(COALESCE(NULLIF(updated_at,''), published_at)) AS d FROM posts WHERE status='published' AND slug NOT LIKE 'sample-%' "
        "GROUP BY category").fetchall()}
    # Honest per-page lastmod: a country page only claims freshness when a
    # post for that country actually changed, and scholarship index pages
    # ignore job posts (they never appear there). Uniform "today" lastmod
    # on every country page teaches Google to ignore the signal entirely.
    country_newest = {}
    for r in db().execute(
            "SELECT title, design, country, COALESCE(NULLIF(updated_at,''), published_at) AS d"
            " FROM posts WHERE status='published' AND category<>'jobs'"
            " AND slug NOT LIKE 'sample-%'").fetchall():
        slug = post_country(r)
        if slug and (r["d"] or "")[:10] > country_newest.get(slug, ""):
            country_newest[slug] = (r["d"] or "")[:10]
    scholarship_newest = max((d for cat, d in newest.items() if cat != "jobs"), default="") or None
    urls = [(base + "/", scholarship_newest),
            (base + "/scholarships", scholarship_newest),
            (base + "/deadline-soon", scholarship_newest)] \
        + [(f"{base}/scholarships/{slug}", country_newest.get(slug) or None)
           for slug in COUNTRIES if slug in country_newest] \
        + [(f"{base}/category/{slug}", newest.get(slug) or None) for slug in CATEGORIES] \
        + [(base + "/guides", "2026-12-26")] + [(f"{base}/guides/{slug}", "2026-12-26") for slug in GUIDES] \
        + [(f"{base}/page/{slug}", "2026-12-24") for slug in PAGES]
    for r in db().execute("SELECT slug, COALESCE(NULLIF(updated_at,''), published_at) AS modified_at FROM posts WHERE status='published' AND slug NOT LIKE 'sample-%' "
                          "ORDER BY published_at DESC LIMIT 5000").fetchall():
        urls.append((f"{base}/post/{r['slug']}", (r["modified_at"] or "")[:10] or None))
    rows = "".join(f"<url><loc>{escape(u)}</loc>" + (f"<lastmod>{d}</lastmod>" if d else "") + "</url>" for u, d in urls)
    xml = f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</urlset>'
    return Response(xml, mimetype="application/xml")


def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    try:
        return db().execute("SELECT id, name, email FROM users WHERE id=?", (uid,)).fetchone()
    except Exception:
        return None


def saved_ids():
    uid = session.get("user_id")
    if not uid:
        return set()
    try:
        return {r["post_id"] for r in db().execute("SELECT post_id FROM saved_posts WHERE user_id=?", (uid,)).fetchall()}
    except Exception:
        return set()


try:
    STATIC_V = str(int(os.path.getmtime(os.path.join(ROOT, "public", "static", "style.css"))))
except OSError:
    STATIC_V = "1"


@app.context_processor
def inject():
    return {"CATEGORIES": CATEGORIES, "COUNTRIES": COUNTRIES, "GUIDES": GUIDES, "deadline_info": deadline_info,
            "current_user": current_user(), "saved_ids": saved_ids(),
            "ICONS": ICONS, "csrf_token": csrf_token, "year": datetime.now(BERLIN).year,
            "media_srcset": media_srcset, "STATIC_V": STATIC_V, "SITE": site_url(), "CANONICAL": site_url() + request.path, "DEFAULT_DESC": DEFAULT_DESC}


# ---------------------------------------------------------------- public site

def samples_hidden(con=None):
    return get_setting(con or db(), "hide_samples", "0") == "1"


def hide_sql():
    """SQL fragment that keeps sample posts off the public site while the admin has them hidden."""
    return " AND slug NOT LIKE 'sample-%'" if samples_hidden() else ""


def published(category=None, query=None, offset=0, limit=PER_PAGE):
    sql, args = "SELECT * FROM posts WHERE status='published'" + hide_sql(), []
    if category:
        sql += " AND category=?"
        args.append(category)
    elif not query:  # the Latest list mixes everything except jobs: vacancies only live in the Jobs section
        sql += " AND category<>'jobs'"
    if query:
        sql += " AND LOWER(title) LIKE ?"
        args.append(f"%{query.lower()}%")
    sql += " ORDER BY published_at DESC, id DESC LIMIT ? OFFSET ?"
    rows = db().execute(sql, args + [limit + 1, offset]).fetchall()
    return rows[:limit], len(rows) > limit


def listing(heading, category=None):
    query = request.args.get("q", "").strip()
    offset = max(0, request.args.get("offset", 0, type=int))
    limit = PER_SECTION if request.args.get("sec") else PER_PAGE
    rows, more = published(category, query, offset, limit)
    if request.args.get("partial"):
        return jsonify(html=render_template("_cards.html", posts=rows), more=more)
    sections = []
    deadline_posts = deadline_soon_posts(8) if not category and not query else []
    if not category and not query:  # home page: a 2-row block for every category that has posts
        for slug, name in CATEGORIES.items():
            posts, more_posts = published(slug, None, 0, PER_SECTION)
            if posts:
                sections.append({"slug": slug, "name": name, "posts": posts, "more": more_posts})
    data = None
    if category and not query:
        data = jsonld(breadcrumbs((heading, f"/category/{category}")))
    if not category and not query:  # home page: tell Google who the site is
        base, con = site_url(), db()
        same = [u for k, _, _, _ in SOCIALS if (u := get_setting(con, "social_" + k) or (SOCIAL_DEFAULTS[k] if k == "telegram" else ""))]
        data = jsonld([
            {"@context": "https://schema.org", "@type": "WebSite", "name": "ScholarHunt", "alternateName": "Scholar Hunt",
             "url": base + "/", "potentialAction": {"@type": "SearchAction", "target": base + "/?q={search_term_string}",
                                                     "query-input": "required name=search_term_string"}},
            {"@context": "https://schema.org", "@type": "Organization", "name": "ScholarHunt", "url": base + "/",
             "logo": base + url_for("static", filename="logo-full.png"), "sameAs": same,
             "founder": {"@type": "Person", "name": "Engr. Umair Hassan"}}])
    return render_template("list.html", posts=rows, more=more, heading=heading, active=category or "latest", q=query,
                           socials=social_links(), sections=sections, jsonld=data, deadline_posts=deadline_posts,
                           og_title=heading if category else "Fully Funded Scholarships 2027 for International Students - ScholarHunt",
                           meta_description=CATEGORY_DESC.get(category))


CATEGORY_DESC = {  # search result text for each section
    "bs-ms-scholarships": "Bachelor's and Master's scholarships for 2027, many fully funded. Check who can apply, what each one covers and when it closes.",
    "phd-scholarships": "Funded PhD places and doctoral scholarships for 2027, from salaried positions to full stipends. Deadlines and eligibility in plain words.",
    "postdoc-fellowships": "Postdoc fellowships for 2027 for researchers ready to build their own line of work. Funding, host rules and closing dates.",
    "summer-schools": "A few weeks in a real lab or classroom abroad. Summer schools with their costs, funding and application deadlines.",
    "conferences": "Conferences worth travelling for, including funded places for young researchers. Dates, support and how to apply.",
    "internships": "Paid and funded internships for 2027 for students and recent graduates. What they pay, who qualifies and when to apply.",
    "jobs": "Open roles, including some with visa or relocation support. Employer, location and how to apply, without the fluff.",
}


def breadcrumbs(*trail):
    """BreadcrumbList data: Home, then each (name, path)."""
    base = site_url()
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i, "name": name, "item": base + path}
        for i, (name, path) in enumerate((("Home", "/"), *trail), 1)]}


SOCIAL_DEFAULTS = {  # placeholder links, used until you save real ones in Admin > Settings
    "facebook": "https://www.facebook.com/scholarhunt",
    "youtube": "https://www.youtube.com/@scholarhunt",
    "whatsapp_channel": "https://whatsapp.com/channel/0029Vb9U84RJpe8lVC1ZAG01",
    "instagram": "https://www.instagram.com/scholarhunt",
    "tiktok": "https://www.tiktok.com/@scholarhunt",
    "linkedin": "https://www.linkedin.com/company/scholarhunt",
    "telegram": "https://t.me/scholarhunt",
    "threads": "https://www.threads.net/@scholarhunt",
    "pinterest": "https://www.pinterest.com/scholarhunt",
    "x": "https://x.com/scholarhunt",
}


def social_links():
    """Join Us icons: only the accounts that have a link saved in Admin > Settings."""
    con = db()
    out = []
    for key, label, icon, colour in SOCIALS:
        url = get_setting(con, "social_" + key) or SOCIAL_DEFAULTS[key]
        if url:
            out.append({"url": url, "label": label, "colour": colour, "viewbox": ICONS[icon][0], "path": ICONS[icon][1]})
    return out



def _all_published():
    return db().execute("SELECT * FROM posts WHERE status='published' AND category<>'jobs'" + hide_sql() +
                        " ORDER BY published_at DESC, id DESC LIMIT 1000").fetchall()


def deadline_soon_posts(limit=50):
    """Published posts whose deadline falls in the next 30 days, soonest first."""
    today = datetime.now(BERLIN).date()
    out = []
    for r in _all_published():
        info = deadline_info(r)
        if info and 0 <= info["days"] <= 30:
            out.append(r)
    out.sort(key=lambda r: deadline_info(r)["date"])
    return out[:limit]


def scholarship_listing(heading, country=None, deadline_soon=False, meta_description=None, active="scholarships", show_intro=True):
    """All scholarships (no jobs) with country / degree / funding / deadline filters."""
    query = request.args.get("q", "").strip()
    offset = max(0, request.args.get("offset", 0, type=int))
    f_country = country or country_slug(request.args.get("country", ""))
    f_degree = request.args.get("degree", "").strip()
    f_funding = request.args.get("funding", "").strip()
    f_deadline = request.args.get("deadline", "").strip()
    f_category = request.args.get("category", "").strip()
    rows = deadline_soon_posts(1000) if deadline_soon else _all_published()
    def keep(r):
        if query and query.lower() not in r["title"].lower():
            return False
        if f_country and post_country(r) != f_country:
            return False
        if f_category in CATEGORIES and r["category"] != f_category:
            return False
        if f_degree and f_degree.lower() not in ((r["degree_level"] or DEGREE_BY_CATEGORY.get(r["category"], "")).lower()):
            return False
        if f_funding and f_funding.lower() not in (r["funding_type"] or "").lower():
            return False
        if f_deadline in ("30", "90"):
            info = deadline_info(r)
            if not info or not 0 <= info["days"] <= int(f_deadline):
                return False
        return True
    rows = [r for r in rows if keep(r)]
    page_rows, more = rows[offset:offset + PER_PAGE], len(rows) > offset + PER_PAGE
    if request.args.get("partial"):
        return jsonify(html=render_template("_cards.html", posts=page_rows), more=more)
    trail = [("Scholarships", "/scholarships")]
    if country:
        trail.append((heading, f"/scholarships/{country}"))
    elif deadline_soon:
        trail = [("Deadline Soon", "/deadline-soon")]
    filters = {"country": f_country, "degree": f_degree, "funding": f_funding,
               "deadline": f_deadline, "category": f_category}
    base = site_url()
    items = {"@context": "https://schema.org", "@type": "ItemList", "name": heading,
             "itemListElement": [{"@type": "ListItem", "position": i, "url": f"{base}/post/{r['slug']}",
                                  "name": r["title"]} for i, r in enumerate(page_rows, 1)]}
    resp = app.make_response(render_template("list.html", posts=page_rows, more=more, heading=heading, active=active, q=query,
                           socials=social_links(), sections=[], deadline_posts=[], filters=filters,
                           country_locked=bool(country), show_intro=show_intro, jsonld=jsonld([breadcrumbs(*trail), items]),
                           og_title=heading, meta_description=meta_description,
                           empty_country=bool(country) and not rows))
    if country and not rows:
        resp.headers["X-Robots-Tag"] = "noindex, follow"  # empty country page: keep out of Google until it has posts
    return resp


@app.get("/scholarships")
def scholarships():
    return scholarship_listing("Scholarships", show_intro=False, meta_description="Fully funded scholarships 2027 for international students by country and degree level: eligibility, funding, deadlines and how to apply.")


@app.get("/scholarships/<slug>")
def country_page(slug):
    slug = country_slug(slug)
    if not slug:
        abort(404)
    name = COUNTRIES[slug][0]
    return scholarship_listing(
        f"Scholarships in {name}", country=slug,
        meta_description=f"Fully funded scholarships in {name} for international students: eligibility, funding, "
                         f"deadlines and how to apply.")


@app.get("/deadline-soon")
def deadline_soon():
    return scholarship_listing(
        "Deadline Soon", deadline_soon=True, active="deadline-soon",
        meta_description="Scholarships closing in the next 30 days, sorted by deadline. Apply before it is too late.")


@app.get("/")
def home():
    return listing("Latest Articles")


@app.get("/category/<slug>")
def category(slug):
    if slug not in CATEGORIES:
        # old country category URLs Google still sends people to, e.g. /category/china-scholarships
        m = re.fullmatch(r"(.+)-scholarships", slug)
        if m and (c := country_slug(m.group(1))):
            return redirect(url_for("country_page", slug=c), code=301)
        if slug in ("scholarships", "fully-funded-scholarships"):
            return redirect(url_for("scholarships"), code=301)
        abort(404)
    return listing(CATEGORIES[slug], slug)


@app.get("/post/<slug>")
def article(slug):
    post = db().execute("SELECT * FROM posts WHERE slug=?", (slug,)).fetchone()
    if not post and len(slug) >= 20:
        # Old shared/Google URLs sometimes carry a truncated slug. Redirect only
        # when the prefix identifies exactly one live post; never guess.
        matches = db().execute(
            "SELECT slug FROM posts WHERE status='published' AND slug LIKE ? ESCAPE '\\' LIMIT 2",
            (slug.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%",)).fetchall()
        if len(matches) == 1:
            return redirect(url_for("article", slug=matches[0]["slug"]), code=301)
    if not post or (post["status"] != "published" and not session.get("admin")):
        abort(404)
    if not session.get("admin") and re.match(r"sample-\d$", post["slug"]) and samples_hidden():
        abort(404)
    recent, _ = published(limit=8)
    # Distribute internal links beyond only the newest posts: same country/category first,
    # open deadlines before passed ones, then a deterministic rotation by post id so older
    # priority pages also receive links from across the site.
    candidates = db().execute(
        "SELECT * FROM posts WHERE status='published' AND id<>?" + hide_sql() +
        (" AND category='jobs'" if post["category"] == "jobs" else " AND category<>'jobs'"),
        (post["id"],)).fetchall()
    today = datetime.now(BERLIN).date().isoformat()
    def related_key(r):
        deadline = r["deadline_date"] or ""
        return (
            0 if post["country"] and r["country"] == post["country"] else 1,
            0 if r["category"] == post["category"] else 1,
            0 if deadline >= today else (1 if not deadline else 2),
            deadline if deadline >= today else "9999-12-31",
            (r["id"] * 37 + post["id"] * 17) % 101,
            -(r["id"]),
        )
    related = sorted(candidates, key=related_key)[:3]
    comments = db().execute("SELECT * FROM comments WHERE post_id=? ORDER BY id", (post["id"],)).fetchall()
    base = site_url()
    image = f"{base}/media/{post['thumb']}"
    og_image = f"{base}/og/{post['thumb']}"  # 1200x630 JPEG under WhatsApp's preview size limit
    desc = mailer.excerpt(post["content_html"], 155).replace(" […]", "…")
    desc = re.sub(r"^(Overview|Introduction|About the [^:]{0,40})[:\s]+", "", desc)
    desc = re.sub(r"\s+([,.;:!?])", r"\1", desc)  # no stray space before punctuation in snippets
    if len(desc) < 60:  # weak excerpt: describe the opportunity from its structured fields instead
        bits = [post["title"] + "."]
        if post["country"] in COUNTRIES:
            bits.append(f"Host country: {COUNTRIES[post['country']][0]}.")
        if post["degree_level"]:
            bits.append(f"Degree level: {post['degree_level']}.")
        if post["funding_type"]:
            bits.append(f"Funding: {post['funding_type']}.")
        info = deadline_info(post)
        if info:
            bits.append(f"Deadline: {info['label']}.")
        bits.append("Eligibility, benefits and how to apply.")
        desc = " ".join(bits)[:300]
    crumbs = [(CATEGORIES[post["category"]], f"/category/{post['category']}")] if post["category"] in CATEGORIES else []
    faq = faq_schema(post["content_html"])
    data = jsonld([{"@context": "https://schema.org", "@type": "Article", "headline": post["title"][:110],
                   "description": desc, "image": [image], "mainEntityOfPage": f"{base}/post/{post['slug']}",
                   "datePublished": post["published_at"] or post["created_at"],
                   "dateModified": (post["updated_at"] if "updated_at" in post.keys() and post["updated_at"] else post["published_at"] or post["created_at"]),
                   "author": {"@type": "Person", "name": "Engr. Umair Hassan", "url": base + "/page/about-us"},
                   "publisher": {"@type": "Organization", "name": "ScholarHunt",
                                 "logo": {"@type": "ImageObject", "url": base + url_for("static", filename="logo-full.png")}}},
                   breadcrumbs(*crumbs, (post["title"], f"/post/{post['slug']}"))]
                  + ([faq] if faq else []))
    return render_template("article.html", post=post, recent=recent, related=related, active=post["category"],
                           socials=social_links()[:7], comments=comments, meta_description=desc, og_type="article",
                           og_title=post["title"], og_image=og_image, og_image_width=1200, og_image_height=630, jsonld=data,
                           published_time=post["published_at"])


@app.post("/post/<slug>/comment")
def post_comment(slug):
    con = db()
    post = con.execute("SELECT id, status FROM posts WHERE slug=?", (slug,)).fetchone()
    if not post or (post["status"] != "published" and not session.get("admin")):
        abort(404)
    back = url_for("article", slug=slug) + "#comments"
    f = request.form
    if f.get("hp"):  # hidden field only bots fill in
        return redirect(back)
    body, name = f.get("comment", "").strip(), f.get("name", "").strip()
    email, site = f.get("email", "").strip().lower(), f.get("website", "").strip()
    if site and not re.match(r"^https?://", site, re.I):
        site = "https://" + site
    if not (body and name and re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email)):
        flash("Please write a comment and fill in your name and a valid email address.")
        return redirect(back)
    if len(body) > 3000 or len(name) > 100 or len(email) > 200 or len(site) > 200:
        flash("Your comment is too long.")
        return redirect(back)
    new_id = con.execute("INSERT INTO comments(post_id, name, email, website, body, created_at) VALUES(?,?,?,?,?,?) RETURNING id",
                         (post["id"], name, email, site, body, now_utc().isoformat())).fetchone()["id"]
    con.commit()
    if f.get("notify"):
        add_subscriber(con, email)
    if post["status"] == "published":  # Gemini answers by email to the address the visitor gave (when replies are on)
        socialcomments.reply_to_website_comment(con, new_id)
    flash("Thank you, your comment is posted.")
    return redirect(back)


@app.get("/share/<int:post_id>")
def share_redirect(post_id):
    """Utility share-count endpoint: crawlers following an old GET go to the post."""
    post = db().execute("SELECT slug FROM posts WHERE id=? AND status='published'", (post_id,)).fetchone()
    if not post:
        abort(404)
    return redirect(url_for("article", slug=post["slug"]), code=301)


@app.post("/share/<int:post_id>")
def count_share(post_id):
    db().execute("UPDATE posts SET share_count=share_count+1 WHERE id=? AND status='published'", (post_id,))
    db().commit()
    return "", 204


@app.get("/page/<slug>")
def page(slug):
    if slug not in PAGES:
        abort(404)
    title, html = PAGES[slug]
    email = escape(get_setting(db(), "contact_email"))
    if email:
        block = f'<p>Email us at <a href="mailto:{email}">{email}</a>. We will reply as soon as we can.</p>'
        inline = f' at <a href="mailto:{email}">{email}</a>'
    else:
        block = "<p>Please use the contact details given on this website.</p>"
        inline = ""
    html = html.replace("{email_block}", block).replace("{email_inline}", inline)
    return render_template("page.html", title=title, html=Markup(html), og_title=title, meta_description=mailer.excerpt(html, 155))


@app.get("/guides")
def guides():
    return render_template("guides.html", active="guides",
                           meta_description="Practical guides with complete example PDFs: motivation letter, Erasmus Mundus, "
                                            "documents checklist, scholarship CV and how to email a professor.",
                           jsonld=jsonld(breadcrumbs(("Guides", "/guides"))))


@app.get("/guides/<slug>")
def guide(slug):
    if slug not in GUIDES:
        abort(404)
    title, desc, html = GUIDES[slug]
    base = site_url()
    data = jsonld([{"@context": "https://schema.org", "@type": "Article", "headline": title,
                    "description": desc, "mainEntityOfPage": f"{base}/guides/{slug}",
                    "author": {"@type": "Organization", "name": "ScholarHunt"},
                    "publisher": {"@type": "Organization", "name": "ScholarHunt",
                                  "logo": {"@type": "ImageObject",
                                           "url": base + url_for("static", filename="logo-full.png")}}},
                   breadcrumbs(("Guides", "/guides"), (title, f"/guides/{slug}"))])
    return render_template("guide.html", slug=slug, title=title, html=Markup(html), active="guides",
                           meta_description=desc, og_title=title, og_type="article", jsonld=data)


@app.get("/guides/pdf/<filename>")
def guide_pdf(filename):
    """Complete example PDFs linked from the guides (fictional applicant, dummy data)."""
    data = GUIDE_PDFS.get(filename)
    if not data:
        abort(404)
    return Response(base64.b64decode(data), mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "Cache-Control": "public, max-age=86400"})


# ---------------------------------------------------------------- user accounts + saved scholarships
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _safe_next(value):
    """Only allow returning to a page on this site after sign-in."""
    if value and value.startswith("/") and not value.startswith("//") and not value.startswith("/admin"):
        return value
    return url_for("account")


def _login_user(user_id):
    csrf = session.get("csrf")
    session.clear()  # new session id after sign-in (fixation protection), keep CSRF token for forms
    if csrf:
        session["csrf"] = csrf
    session["user_id"] = user_id
    session.permanent = True


@app.route("/account/register", methods=["GET", "POST"])
def account_register():
    if current_user():
        return redirect(url_for("account"))
    name = email = ""
    if request.method == "POST":
        con = db()
        name = request.form.get("name", "").strip()[:100]
        email = request.form.get("email", "").strip().lower()[:200]
        password = request.form.get("password", "")
        if not name or not EMAIL_RE.match(email):
            flash("Please write your name and a valid email address.")
        elif len(password) < 8:
            flash("Your password must be at least 8 characters long.")
        elif con.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone():
            flash("An account with this email already exists. Please sign in instead.")
        else:
            uid = con.execute("INSERT INTO users(name, email, password_hash, created_at) VALUES(?,?,?,?) RETURNING id",
                              (name, email, generate_password_hash(password), now_utc().isoformat())).fetchone()["id"]
            con.commit()
            _login_user(uid)
            flash("Welcome to ScholarHunt! Your free account is ready. Tap Save on any scholarship to keep it here.")
            return redirect(_safe_next(request.args.get("next")))
    return render_template("account.html", mode="register", title="Create your free account",
                           form_name=name, form_email=email)


@app.route("/account/login", methods=["GET", "POST"])
def account_login():
    if current_user():
        return redirect(url_for("account"))
    email = ""
    if request.method == "POST":
        con = db()
        email = request.form.get("email", "").strip().lower()[:200]
        ip = "user:" + (request.remote_addr or "?")
        con.execute("DELETE FROM login_attempts WHERE ts < ?", (int(time.time()) - 600,))
        recent = con.execute("SELECT COUNT(*) AS n FROM login_attempts WHERE ip=?", (ip,)).fetchone()["n"]
        user = con.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone() if EMAIL_RE.match(email) else None
        if email == "admin" and recent < 8 and check_password_hash(
                get_setting(con, "password"), request.form.get("password", "")):
            con.execute("DELETE FROM login_attempts WHERE ip=?", (ip,))
            con.commit()
            session.clear()
            session["admin"] = True
            session.permanent = True
            return redirect(url_for("dashboard"))
        if recent >= 10:
            flash("Too many wrong attempts. Please wait 10 minutes and try again.")
        elif user and check_password_hash(user["password_hash"], request.form.get("password", "")):
            con.execute("DELETE FROM login_attempts WHERE ip=?", (ip,))
            con.commit()
            _login_user(user["id"])
            flash(f"Welcome back, {user['name']}!")
            return redirect(_safe_next(request.args.get("next")))
        else:
            con.execute("INSERT INTO login_attempts VALUES(?,?)", (ip, int(time.time())))
            flash("Wrong email or password. Please check and try again.")
        con.commit()
    return render_template("account.html", mode="login", title="Sign in", form_email=email)


@app.post("/account/logout")
def account_logout():
    session.pop("user_id", None)
    flash("You are signed out. See you soon!")
    return redirect(url_for("home"))


@app.get("/account")
def account():
    user = current_user()
    if not user:
        return redirect(url_for("account_login", next="/account"))
    posts = db().execute(
        "SELECT p.* FROM saved_posts s JOIN posts p ON p.id=s.post_id "
        "WHERE s.user_id=? AND p.status='published' ORDER BY s.created_at DESC", (user["id"],)).fetchall()
    return render_template("account.html", mode="saved", title="My Saved Scholarships", posts=posts)


@app.post("/account/delete")
def account_delete():
    user = current_user()
    if not user:
        return redirect(url_for("account_login"))
    con = db()
    row = con.execute("SELECT password_hash FROM users WHERE id=?", (user["id"],)).fetchone()
    if not row or not check_password_hash(row["password_hash"], request.form.get("password", "")):
        flash("Wrong password, so your account was not deleted.")
        return redirect(url_for("account"))
    con.execute("DELETE FROM saved_posts WHERE user_id=?", (user["id"],))
    con.execute("DELETE FROM users WHERE id=?", (user["id"],))
    con.commit()
    session.pop("user_id", None)
    flash("Your account and saved scholarships have been deleted.")
    return redirect(url_for("home"))


@app.post("/save/<int:post_id>")
def toggle_save(post_id):
    user = current_user()
    post = db().execute("SELECT slug, status FROM posts WHERE id=?", (post_id,)).fetchone()
    if not post or post["status"] != "published":
        abort(404)
    back = _safe_next(request.form.get("next")) if request.form.get("next") else url_for("article", slug=post["slug"])
    if not user:
        flash("Create a free account (it takes 20 seconds) to save scholarships.")
        return redirect(url_for("account_register", next=back))
    con = db()
    if con.execute("SELECT 1 AS x FROM saved_posts WHERE user_id=? AND post_id=?", (user["id"], post_id)).fetchone():
        con.execute("DELETE FROM saved_posts WHERE user_id=? AND post_id=?", (user["id"], post_id))
        flash("Removed from your saved scholarships.")
    else:
        con.execute("INSERT INTO saved_posts(user_id, post_id, created_at) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                    (user["id"], post_id, now_utc().isoformat()))
        flash("Saved! Find it any time under My Saved.")
    con.commit()
    return redirect(back)


def _back_to_page():
    """Send the visitor back to the page they subscribed from (same site only)."""
    from urllib.parse import urlparse
    ref = urlparse(request.referrer or "")
    if ref.netloc == request.host and ref.path.startswith("/") and not ref.path.startswith("//") \
            and not ref.path.startswith("/admin"):
        return ref.path + (f"?{ref.query}" if ref.query and "partial" not in ref.query else "")
    return url_for("subscribe")


def add_subscriber(con, email):
    """Put an address on the list. Returns 'confirmed', 'pending' (confirmation mail sent) or 'error'.

    With Resend set up, a new address only joins after clicking the link in a confirmation mail
    (double opt-in). Without it, addresses join straight away, as before."""
    row = con.execute("SELECT confirmed_at, confirm_sent_at FROM subscribers WHERE email=?", (email,)).fetchone()
    if row and row["confirmed_at"]:
        return "confirmed"
    now = now_utc()
    base = public_base(con) or PUBLIC_URL or request.url_root.rstrip("/")
    if not mail_ready(con):
        con.execute("INSERT INTO subscribers(email, created_at, confirmed_at) VALUES(?,?,?) "
                    "ON CONFLICT(email) DO UPDATE SET confirmed_at=excluded.confirmed_at",
                    (email, now.isoformat(), now.isoformat()))
        con.commit()
        return "confirmed"
    if not row:
        con.execute("INSERT INTO subscribers(email, created_at) VALUES(?,?) ON CONFLICT DO NOTHING", (email, now.isoformat()))
        con.commit()
    recent = row and row["confirm_sent_at"] and now - datetime.fromisoformat(row["confirm_sent_at"]) < timedelta(minutes=5)
    if not recent:  # at most one confirmation mail per address every 5 minutes
        try:
            if mailer.api_key():
                mailer.send_confirmation(base, email, app.secret_key, get_setting(con, "contact_email") or None,
                                         get_setting(con, "email_style", "plain"))
            else:
                subject, body, text = mailer.build_confirm(base, email, app.secret_key,
                                                           get_setting(con, "email_style", "plain"))
                emailcenter.send_site_mail(con, email, subject, text, body,
                                           get_setting(con, "contact_email") or None)
        except Exception:
            app.logger.exception("Confirmation email failed")
            return "error"
        con.execute("UPDATE subscribers SET confirm_sent_at=? WHERE email=?", (now.isoformat(), email))
        con.commit()
    return "pending"


@app.get("/confirm")
def confirm():
    """Link inside the confirmation mail."""
    email = request.args.get("e", "").strip().lower()
    if not email or not mailer.valid_token(app.secret_key, "confirm:" + email, request.args.get("t", "")):
        abort(404)
    now = now_utc().isoformat()
    db().execute("INSERT INTO subscribers(email, created_at, confirmed_at) VALUES(?,?,?) "
                 "ON CONFLICT(email) DO UPDATE SET confirmed_at=COALESCE(subscribers.confirmed_at, excluded.confirmed_at)",
                 (email, now, now))
    db().commit()
    return render_template("page.html", title="You are subscribed",
                           text=f"Thank you! {email} is confirmed. We will email you new scholarships, internships and opportunities as we post them.")


@app.route("/subscribe", methods=["GET", "POST"])
def subscribe():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        if re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email) and len(email) <= 200:
            state = add_subscriber(db(), email)
            if state == "error":
                flash("We could not send the confirmation email right now. Please try again in a few minutes.")
            else:
                flash(email, "subscribed" if state == "confirmed" else "confirm")
        else:
            flash("Please enter a valid email address.")
        return redirect(_back_to_page())
    return render_template("page.html", title="Subscribe", text="", subscribe_form=True)


@app.route("/unsubscribe", methods=["GET", "POST"])
def unsubscribe():
    """Personal link from every email. POST with no form also serves the mail apps' one-click button."""
    email = request.values.get("e", "").strip().lower()
    if not email or not mailer.valid_token(app.secret_key, email, request.values.get("t", "")):
        abort(404)
    done = request.method == "POST"
    if done:
        db().execute("DELETE FROM subscribers WHERE email=?", (email,))
        db().commit()
    return render_template("unsubscribe.html", email=email, done=done, token=request.values.get("t", ""))


MEDIA_WIDTHS = (480, 960, 1600)  # smaller copies for phones: /media/<name>?w=480


def media_srcset(name):
    return ", ".join(f"{url_for('media', name=name, w=w)} {w}w" for w in MEDIA_WIDTHS)


@app.get("/media/<name>")
def media(name):
    row = db().execute("SELECT data FROM media WHERE name=?", (name,)).fetchone() or abort(404)
    data = bytes(row["data"])
    width = request.args.get("w", type=int)
    if width in MEDIA_WIDTHS:  # smaller copy; the original is used if it is already that small
        try:
            img = Image.open(io.BytesIO(data))
            if img.width > width:
                img = img.convert("RGB")
                img.thumbnail((width, 10 * width), Image.LANCZOS)
                out = io.BytesIO()
                img.save(out, "JPEG", quality=80, optimize=True, progressive=True)
                data = out.getvalue()
        except Exception:
            app.logger.exception("Could not resize image %s", name)
    resp = Response(data, mimetype="image/jpeg")
    # file names are random and never reused, so browsers and the Vercel CDN can keep them for good
    resp.headers["Cache-Control"] = "public, max-age=31536000, s-maxage=31536000, immutable"
    return resp


@app.get("/og/<name>")
def og_image(name):
    """Link-preview copy of a thumbnail: exactly 1200x630, compressed JPEG.

    WhatsApp (and other preview crawlers) silently drop the thumbnail when
    the og:image is too large or has no declared size, so previews point
    here instead of at the full-size original. Centre-cropped to 1200x630,
    quality 78 keeps it well under WhatsApp's ~300 KB preview limit.
    """
    row = db().execute("SELECT data FROM media WHERE name=?", (name,)).fetchone() or abort(404)
    try:
        img = Image.open(io.BytesIO(bytes(row["data"]))).convert("RGB")
        img = ImageOps.fit(img, (1200, 630), Image.LANCZOS)
        out = io.BytesIO()
        img.save(out, "JPEG", quality=78, optimize=True, progressive=True)
        data = out.getvalue()
    except Exception:
        app.logger.exception("Could not make OG image %s", name)
        data = bytes(row["data"])
    resp = Response(data, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "public, max-age=31536000, s-maxage=31536000, immutable"
    return resp


def drop_media(con, names, keep=()):
    for name in set(names) - set(keep):
        con.execute("DELETE FROM media WHERE name=?", (name,))


# ---------------------------------------------------------------- publishing

def jobs_accounts(con):
    """Ids of the accounts marked 'jobs only' in Admin > Settings."""
    try:
        return set(json.loads(get_setting(con, "jobs_accounts") or "[]"))
    except ValueError:
        return set()


JOB_CTA = 'Interested? Comment "Interested" below and we will reply with the application link.'


def job_caption(text):
    """A job goes out without any link: people comment 'Interested' and get the link in a reply."""
    lines = [ln for ln in text.split("\n") if not re.search(r"\{link\}|https?://|www\.|more details", ln, re.I)]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if re.search(r"comment\W+interested", text, re.I):
        return text
    tags = re.search(r"(\n[ \t]*#\w+[^\n]*)+$", text)  # the hashtag lines stay at the end
    body, tail = (text[:tags.start()].rstrip(), text[tags.start():].strip()) if tags else (text, "")
    return "\n\n".join(x for x in (body, JOB_CTA, tail) if x)


def first_comment_message(link):
    """The first comment under every social post: the link back to the article on the website."""
    return f"🔗 Full details & how to apply: {link}"


def post_first_comments(post_id, link, sent):
    """Comment the article link as the first comment on each copy that just went out.

    sent = [(api_key, zernio_post_id, accounts, detail)] for image and video deliveries.
    Never raises: a failed comment must not break publishing. Returns (done, failed) as
    lists of "platform/account" labels (failed entries carry the error).
    """
    done, failed = [], []

    def one(api_key, zid, account):
        label = f"{account['platform']}/{account.get('name') or account['id']}"
        try:
            zernio.post_comment(api_key, zid, account["id"], first_comment_message(link),
                                f"sh-first-{post_id}-{account['id']}-{zid}")
            done.append(label)
        except Exception as e:  # Zernio/network problems must never stop the website post
            failed.append(f"{label}: {str(e)[:200]}")

    threads = []
    for api_key, zid, accounts, detail in sent:
        if not zid:
            continue
        # detail lines look like "facebook: published; instagram: failed (error)": skip failed platforms
        bad = {ln.split(":")[0].strip() for ln in (detail or "").split(";")
               if ": failed" in ln or ": error" in ln}
        for account in accounts:
            if account["platform"] in zernio.COMMENT_PLATFORMS and account["platform"] not in bad:
                threads.append(threading.Thread(target=one, args=(api_key, zid, account)))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return sorted(done), sorted(failed)


def story_image(data):
    """JPEG bytes of the social picture fitted whole onto a 1080x1920 (9:16) Story canvas.

    The social picture is portrait 4:5 (1080x1350). Sent as-is, Instagram/Facebook may
    crop-to-fill the 9:16 Story frame and cut off the left and right edges of the card
    (title, Key Details labels, QR code). Padding it onto a true 9:16 canvas first —
    full card centred over a blurred, lightened copy of itself — leaves nothing to crop,
    whatever the source picture's aspect ratio."""
    with Image.open(io.BytesIO(data)) as opened:
        img = ImageOps.exif_transpose(opened).convert("RGB")
    if img.size == (1080, 1920):
        return data
    background = ImageOps.fit(img, (1080, 1920), Image.LANCZOS).filter(ImageFilter.GaussianBlur(60))
    background = Image.blend(background, Image.new("RGB", (1080, 1920), "white"), 0.35)
    card = ImageOps.contain(img, (1000, 1760), Image.LANCZOS)  # safe margins: nothing near the edges
    background.paste(card, ((1080 - card.width) // 2, (1920 - card.height) // 2))
    out = io.BytesIO()
    background.save(out, "JPEG", quality=90, optimize=True)
    return out.getvalue()


# Extra Facebook/Instagram pairs are deliberately separate from the main accounts.
# A post opts in with posts.audience; every other post keeps the main audience and
# is never sent to these accounts merely because their Zernio keys are enabled.
EXTRA_AUDIENCES = {
    "extra_image": (("api6", "facebook", "FullyFundedScholarshipsDaily"),
                    ("api7", "instagram", "fullyfundedscholarshipsdaily")),
    "extra_reel": (("api6", "facebook", "StudyAbroadScholarshipsDaily"),
                   ("api7", "instagram", "studyabroadscholarshipsdaily")),
}


def _account_key(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _extra_account_match(key, account, audience=None):
    label = _account_key(key["label"] if not isinstance(key, dict) else key.get("label"))
    name = _account_key(account.get("name") or account.get("username") or account.get("handle"))
    if audience in EXTRA_AUDIENCES:
        return any(label == _account_key(k) and account.get("platform") == platform and name == _account_key(acct)
                   for k, platform, acct in EXTRA_AUDIENCES[audience])
    # For main posts, reserve the extra account identities under every key: the
    # same Page connected again under a main key must not receive main posts.
    return any(account.get("platform") == platform and name == _account_key(acct)
               for targets in EXTRA_AUDIENCES.values() for _k, platform, acct in targets)


def extra_target_accounts(keys, audience):
    """({key_id: [accounts]}, [missing target labels]) for one extra audience.

    Matching is exact after removing punctuation/case: key label, platform and
    account name/handle must all match, so a similarly named main account or an
    account under the wrong Zernio key can never be selected.
    """
    found, missing = {}, []
    for key_label, platform, account_name in EXTRA_AUDIENCES.get(audience, ()):
        hit = None
        for k in keys:
            disabled = set(json.loads(k["disabled"] or "[]"))
            for account in json.loads(k["accounts"] or "[]"):
                if account["id"] not in disabled and _extra_account_match(
                        k, account, audience) and _account_key(k["label"]) == _account_key(key_label) \
                        and account.get("platform") == platform \
                        and _account_key(account.get("name") or account.get("username") or account.get("handle")) == _account_key(account_name):
                    hit = (k["id"], account)
                    break
            if hit:
                break
        if hit:
            found.setdefault(hit[0], []).append(hit[1])
        else:
            missing.append(f"{platform} @{account_name} ({key_label})")
    return found, missing


def extra_flyer_image(con, post, public_url):
    """JPEG bytes of the approved v10 flyer for an extra-audience post."""
    import extra_flyer
    got = designer.unpack(post["design"])
    if not got:
        raise ValueError("the post has no complete design card for the extra-accounts flyer")
    spec = dict(got[0])
    if public_url:
        spec["qr_url"] = f"{public_url}/post/{post['slug']}"
    if not spec.get("country"):
        spec["country"] = post["country"]
    load = designer.media_loader(con)
    flag_image = load(spec["image"]) if str(spec.get("image") or "").startswith("flag-") else None
    if not flag_image:
        code = designer.flag_code(spec.get("country"))
        flag_image = load(f"flag-{code}.jpg") if code else None
    return extra_flyer.extra_accounts_flyer_jpeg(spec, flag_image=flag_image)


def extra_reel_frame(flyer_jpeg):
    """Whole v10 flyer between balanced navy bands on a 1080x1920 Reel canvas."""
    import extra_flyer
    with Image.open(io.BytesIO(flyer_jpeg)) as opened:
        flyer = ImageOps.exif_transpose(opened).convert("RGB")
    return extra_flyer.extra_reel_frame_jpeg(flyer)


def telegram_sent_accounts(con, post_id):
    try:
        return {r["account_id"] for r in con.execute(
            "SELECT account_id FROM telegram_deliveries WHERE post_id=? AND status IN ('sent','partial')",
            (post_id,)).fetchall()}
    except Exception:
        con.rollback()
        return set()


def post_to_telegram(con, post_id, force=False):
    """Send one main scholarship post to Telegram only: wide thumbnail + long caption.

    Tracked in telegram_deliveries per account, separate from the per-key
    deliveries table, so backfilling old posts never re-sends Facebook/
    Instagram/etc. and an old 'removed'/'sent' row for a shared key (api5
    also holds the jobs LinkedIn) cannot block Telegram. Jobs and
    extra-audience posts never go to Telegram."""
    post = con.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    if not post:
        return "Post not found; nothing sent to Telegram."
    if post["category"] == "jobs":
        return "Jobs do not go to Telegram; nothing sent."
    audience = post["audience"] if "audience" in post.keys() else ""
    if audience in EXTRA_AUDIENCES:
        return "Extra-account posts do not go to Telegram; nothing sent."
    keys = con.execute("SELECT * FROM api_keys ORDER BY id").fetchall()
    for_jobs = jobs_accounts(con)
    targets = []
    for k in keys:
        disabled = set(json.loads(k["disabled"] or "[]"))
        for a in json.loads(k["accounts"] or "[]"):
            if (a["platform"] == "telegram" and a["id"] not in disabled
                    and a["id"] not in for_jobs and not _extra_account_match(k, a)):
                targets.append((k, a))
    if not targets:
        return "No enabled Telegram account; nothing sent to Telegram."
    # already on Telegram via the old per-key route?
    legacy = set()
    for d in con.execute("SELECT * FROM deliveries WHERE post_id=? AND status IN ('sent','partial')",
                         (post_id,)).fetchall():
        if d["payload"] and f"removed:" not in (d["detail"] or ""):
            legacy.update(p["accountId"] for p in json.loads(d["payload"])["platforms"]
                          if p["platform"] == "telegram")
    public_url = get_setting(con, "public_url").rstrip("/")
    link = f"{public_url}/post/{post['slug']}?utm_source=telegram&utm_medium=post" if public_url else ""
    text = richtext.to_plain(post["social_html"], bool(post["fancy"]))
    thumb = con.execute("SELECT data FROM media WHERE name=?", (post["thumb"],)).fetchone()
    if not thumb:
        return "The thumbnail image is missing; nothing sent to Telegram."
    results = []
    for k, account in targets:
        old = con.execute("SELECT * FROM telegram_deliveries WHERE post_id=? AND account_id=?",
                          (post_id, account["id"])).fetchone()
        if not force and ((old and old["status"] in ("sent", "partial")) or account["id"] in legacy):
            results.append(f"telegram {account.get('name','')}: already sent, skipped")
            continue
        idem, payload, zid = str(uuid.uuid4()), None, ""
        try:
            media_url = zernio.upload_media(k["api_key"], post["thumb"], bytes(thumb["data"]))
            payload = json.dumps(zernio.build_payload([account], text, link, post["title"], media_url, ""))
            status, detail, zid = zernio.create_post(k["api_key"], json.loads(payload), idem)
        except Exception as e:
            status, detail = "failed", str(e)[:400]
        con.execute("INSERT INTO telegram_deliveries(post_id,account_id,key_id,status,detail,zernio_post_id,idem,payload,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(post_id,account_id) DO UPDATE SET key_id=excluded.key_id, "
                    "status=excluded.status, detail=excluded.detail, zernio_post_id=excluded.zernio_post_id, "
                    "idem=excluded.idem, payload=excluded.payload, updated_at=excluded.updated_at",
                    (post_id, account["id"], k["id"], status, detail, zid, idem, payload, now_utc().isoformat()))
        con.commit()
        results.append(f"telegram {account.get('name','')}: {status}" + (f" ({detail})" if status != "sent" else ""))
    return "; ".join(results)


def post_extra_reel(con, post_id, force=False):
    """Send ONE published extra_image post as a Reel to the extra reel pair only.

    The same extra post goes static to the image pair at creation and as a Reel
    to the reel pair later, without a second website post. Tracked per account
    in extra_reel_deliveries, separate from the per-key deliveries table: api6
    and api7 each hold BOTH extra pairs, so a per-key row cannot tell the image
    copy from the reel copy and a plain retry would re-send the static copy.
    If either reel account is not connected/enabled, nothing is sent anywhere.
    Main, extra_reel and job posts are refused."""
    post = con.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    if not post:
        return "Post not found; nothing sent to the extra reel accounts."
    if post["category"] == "jobs":
        return "Jobs do not go to the extra reel accounts; nothing sent."
    audience = post["audience"] if "audience" in post.keys() else ""
    if audience != "extra_image":
        return ("Only an extra_image post can be sent on to the extra reel accounts; "
                "nothing sent.")
    keys = con.execute("SELECT * FROM api_keys ORDER BY id").fetchall()
    targets_by_key, missing = extra_target_accounts(keys, "extra_reel")
    if missing:
        return ("The extra reel was not sent because these target account(s) are not "
                "connected/enabled: " + ", ".join(missing) +
                ". Nothing was sent to another account.")
    keys_by_id = {k["id"]: k for k in keys}
    targets = [(keys_by_id[key_id], account)
               for key_id, accounts in targets_by_key.items() for account in accounts]
    # already on a reel account via the old per-key video route?
    legacy = set()
    for d in con.execute("SELECT * FROM video_deliveries WHERE post_id=? AND status IN ('sent','partial')",
                         (post_id,)).fetchall():
        if d["payload"] and "removed:" not in (d["detail"] or ""):
            legacy.update(p["accountId"] for p in json.loads(d["payload"])["platforms"])
    todo, results = [], []
    for k, account in targets:
        old = con.execute("SELECT * FROM extra_reel_deliveries WHERE post_id=? AND account_id=?",
                          (post_id, account["id"])).fetchone()
        label = f"{account['platform']} @{account.get('name') or account.get('username') or account['id']}"
        if not force and ((old and old["status"] in ("sent", "partial", "removed"))
                          or account["id"] in legacy):
            results.append(f"{label}: already sent, skipped")
        else:
            todo.append((k, account, old, label))
    if not todo:
        return "; ".join(results)
    sound = video.active_sound(con)
    if not sound:
        return ("The extra reel was not sent because no sound has been uploaded "
                "(Admin > Reels video). Nothing was sent to another account.")
    public_url = get_setting(con, "public_url").rstrip("/")
    if not public_url and os.environ.get("VERCEL_PROJECT_PRODUCTION_URL"):
        public_url = "https://" + os.environ["VERCEL_PROJECT_PRODUCTION_URL"]
    link = f"{public_url}/post/{post['slug']}?utm_source=social&utm_medium=post" if public_url else ""
    comment_link = (f"{public_url}/post/{post['slug']}?utm_source=social&utm_medium=first_comment"
                    if public_url else "")
    text = richtext.to_plain(post["social_html"], bool(post["fancy"]))
    try:
        clip = video.make_video(extra_reel_frame(extra_flyer_image(con, post, public_url)),
                                bytes(sound["data"]),
                                os.path.splitext(sound["name"])[1].lower() or ".mp3")
    except Exception as e:
        app.logger.exception("Could not make the extra reel video")
        return f"The extra reel video could not be made, so nothing was sent: {str(e)[:300]}"
    sent = []
    for k, account, old, label in todo:
        idem = old["idem"] if old else str(uuid.uuid4())
        payload = old["payload"] if old else None
        zid = (old or {}).get("zernio_post_id") or ""
        try:
            if zid:  # already created at Zernio: retry only what failed
                status, detail, new_id = zernio.retry_post(k["api_key"], zid)
            else:
                if old and old["status"] == "failed" and (old["detail"] or "")[:1] == "4":
                    idem, payload = str(uuid.uuid4()), None  # rejected request: build a fresh one
                if not payload:
                    media_url = zernio.upload_media(k["api_key"], f"{post['slug']}-extra-reel.mp4", clip)
                    payload = json.dumps(zernio.build_payload([account], text, link, post["title"],
                                                              media_url, "", video=True))
                status, detail, new_id = zernio.create_post(k["api_key"], json.loads(payload), idem)
            zid = new_id or zid
        except Exception as e:  # network problems must never stop the website post
            status, detail = "failed", str(e)[:400]
        con.execute("INSERT INTO extra_reel_deliveries(post_id,account_id,key_id,status,detail,zernio_post_id,idem,payload,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(post_id,account_id) DO UPDATE SET key_id=excluded.key_id, "
                    "status=excluded.status, detail=excluded.detail, zernio_post_id=excluded.zernio_post_id, "
                    "idem=excluded.idem, payload=excluded.payload, updated_at=excluded.updated_at",
                    (post_id, account["id"], k["id"], status, detail, zid, idem, payload,
                     now_utc().isoformat()))
        con.commit()
        if status in ("sent", "partial") and zid:
            sent.append((k["api_key"], zid, [account], detail))
        results.append(f"{label}: {status}" + (f" ({detail})" if detail else ""))
    msg = "; ".join(results)
    if comment_link and sent:
        done, failed = post_first_comments(post_id, comment_link, sent)
        if done:
            msg += f" First comment with the link posted on: {', '.join(done)}."
        if failed:
            msg += " First comment failed on: " + " | ".join(failed) + "."
    return msg


def _sample_guide_image(title):
    """Branded square card for a sample-library social post (server-rendered, no AI)."""
    import io as _io
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", (1080, 1080), "#0b2457")
    d = ImageDraw.Draw(im)
    d.rectangle([0, 880, 1080, 1080], fill="#fca50a")
    d.ellipse([760, -220, 1220, 240], fill="#123a7a")
    def font(size, bold=True):
        for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
                     else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                pass
        return ImageFont.load_default(size)
    d.text((70, 90), "SCHOLARHUNT GUIDES", font=font(38), fill="#fca50a")
    words, lines, line = title.split(), [], ""
    for w in words:
        if d.textlength(f"{line} {w}", font=font(72)) > 920 and line:
            lines.append(line); line = w
        else:
            line = f"{line} {w}".strip()
    lines.append(line)
    y = 230
    for ln in lines[:6]:
        d.text((70, y), ln, font=font(72), fill="white"); y += 92
    d.text((70, y + 30), "Complete letter — read in full", font=font(44, False), fill="#dbe7ff")
    d.text((70, y + 95), "Complete document, written in full", font=font(44, False), fill="#dbe7ff")
    d.text((70, 950), "Full letter: scholarhunt.site/guides", font=font(40), fill="#0b2457")
    out = _io.BytesIO(); im.save(out, "JPEG", quality=88)
    return out.getvalue()


def _guide_document_images(slug):
    """Render the guide's blockquote document as clean letter-page images (Scholar Fahad style:
    the full finished document itself, no branded sample card). Returns [jpeg, ...] pages."""
    import io as _io, re as _re, textwrap as _tw
    from PIL import Image, ImageDraw, ImageFont
    html = GUIDES[slug][2]
    m = _re.search(r"<blockquote>(.*?)</blockquote>", html, _re.S)
    body = m.group(1) if m else html
    paras = []
    for p in _re.findall(r"<p>(.*?)</p>", body, _re.S):
        t = _re.sub(r"<br\s*/?>", "\n", p)
        t = _re.sub(r"<[^>]+>", "", t).strip()
        if t:
            paras.append(t)
    def font(size, bold=False, italic=False):
        names = ["/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf" if bold else
                 "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf" if italic else
                 "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
        for path in names:
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                pass
        return ImageFont.load_default(size)
    W, H, M = 1080, 1350, 85
    pages, im, d, y = [], None, None, 0
    def new_page():
        nonlocal im, d, y
        im = Image.new("RGB", (W, H), "white"); d = ImageDraw.Draw(im); y = 80
        d.rectangle([0, 0, W, 14], fill="#0b2457")
    def finish():
        d.text((M, H - 62), "ScholarHunt  ·  scholarhunt.site/guides", font=font(24), fill="#8a94a6")
        out = _io.BytesIO(); im.save(out, "JPEG", quality=90); pages.append(out.getvalue())
    new_page()
    for i, p in enumerate(paras):
        bold = i == 0 or p.startswith("Subject:")
        size = 38 if i == 0 else 27
        f = font(size, bold=bold)
        lines = []
        for chunk in p.split("\n"):
            lines += _tw.wrap(chunk, width=62 if size == 27 else 42) or [""]
        for ln in lines:
            if y > H - 150:
                finish(); new_page()
            d.text((M, y), ln, font=f, fill="#14213d"); y += int(size * 1.45)
        y += 26
    finish()
    return pages


def remove_sample_guide_social(con, slug):
    """Remove the sample-guide social copies from every account they were sent to.
    Instagram/TikTok cannot be removed through Zernio; those are reported exactly."""
    con.execute("CREATE TABLE IF NOT EXISTS sample_guide_deliveries("
                "slug TEXT NOT NULL, account_id TEXT NOT NULL, key_id INTEGER, status TEXT NOT NULL,"
                "detail TEXT NOT NULL DEFAULT '', zernio_post_id TEXT NOT NULL DEFAULT '',"
                "idem TEXT NOT NULL DEFAULT '', payload TEXT, updated_at TEXT NOT NULL,"
                "PRIMARY KEY(slug, account_id))")
    rows = con.execute("SELECT * FROM sample_guide_deliveries WHERE slug=?", (slug,)).fetchall()
    if not rows:
        return f"No social deliveries recorded for {slug}; nothing to remove."
    keys = {k["id"]: k for k in con.execute("SELECT * FROM api_keys").fetchall()}
    accounts = {}
    for k in keys.values():
        for a in json.loads(k["accounts"]):
            accounts[a["id"]] = (k, a)
    results = []
    for row in rows:
        k, account = accounts.get(row["account_id"], (keys.get(row["key_id"]), {"platform": "?", "name": row["account_id"]}))
        label = f"{account.get('platform','?')} {account.get('name','')}".strip()
        if row["status"] == "removed":
            results.append(f"{label}: already removed"); continue
        if row["status"] not in ("sent", "partial") or not row["zernio_post_id"]:
            results.append(f"{label}: not sent ({row['status']}), nothing to remove"); continue
        if account.get("platform") not in zernio.REMOVABLE:
            results.append(f"{label}: CANNOT remove via Zernio ({account.get('platform')} not removable) - delete manually in the app")
            continue
        try:
            zernio.unpublish_post(k["api_key"], row["zernio_post_id"], account["platform"], row["account_id"])
            con.execute("UPDATE sample_guide_deliveries SET status='removed', updated_at=? WHERE slug=? AND account_id=?",
                        (now_utc().isoformat(), slug, row["account_id"])); con.commit()
            results.append(f"{label}: REMOVED")
        except Exception as e:
            results.append(f"{label}: removal FAILED ({str(e)[:200]})")
    return f"Removal for {slug}: " + "; ".join(results)


def send_sample_guide_social(con, slug, caption, force=False):
    """Send ONE sample-library guide to the MAIN social accounts only (image + hook caption
    linking to the guide page). Never jobs/extra/Telegram/TikTok/WhatsApp/X routes;
    per-account dedupe in sample_guide_deliveries so a repeat call sends nothing twice."""
    if slug not in GUIDES or not slug.startswith("sample-"):
        return f"Refused: {slug!r} is not a sample-library guide. Nothing was sent."
    title = GUIDES[slug][0]
    con.execute("CREATE TABLE IF NOT EXISTS sample_guide_deliveries("
                "slug TEXT NOT NULL, account_id TEXT NOT NULL, key_id INTEGER, status TEXT NOT NULL,"
                "detail TEXT NOT NULL DEFAULT '', zernio_post_id TEXT NOT NULL DEFAULT '',"
                "idem TEXT NOT NULL DEFAULT '', payload TEXT, updated_at TEXT NOT NULL,"
                "PRIMARY KEY(slug, account_id))")
    con.commit()
    keys = con.execute("SELECT * FROM api_keys ORDER BY id").fetchall()
    public_url = (get_setting(con, "public_url") or "https://scholarhunt.site").rstrip("/")
    link = f"{public_url}/guides/{slug}?utm_source=social&utm_medium=sample_post"
    text = (caption or "").strip()
    if "{link}" not in text:
        text = text.rstrip() + "\n\n{link}"
    for_jobs = jobs_accounts(con)
    images = _guide_document_images(slug)
    results, seen = [], set()
    for k in keys:
        disabled = set(json.loads(k["disabled"]))
        accounts = [a for a in json.loads(k["accounts"])
                    if a["id"] not in disabled and a["id"] not in seen
                    and a["id"] not in for_jobs and not _extra_account_match(k, a)
                    and a["platform"] not in zernio.UNSUPPORTED
                    and a["platform"] not in ("telegram", "tiktok")]
        seen.update(a["id"] for a in accounts)
        for account in accounts:
            label = f"{account['platform']} {account.get('name','')}".strip()
            old = con.execute("SELECT * FROM sample_guide_deliveries WHERE slug=? AND account_id=?",
                              (slug, account["id"])).fetchone()
            if old and old["status"] in ("sent", "partial", "removed") and not force:
                results.append(f"{label}: already sent, skipped")
                continue
            idem = old["idem"] if old and old["idem"] and not force else str(uuid.uuid4())
            payload = old["payload"] if old and not force else None
            zid = ((old or {}).get("zernio_post_id") or "") if not force else ""
            try:
                if zid:
                    status, detail, new_id = zernio.retry_post(k["api_key"], zid)
                else:
                    if old and old["status"] == "failed" and (old["detail"] or "")[:1] == "4":
                        idem, payload = str(uuid.uuid4()), None
                    if not payload:
                        media_urls = [zernio.upload_media(k["api_key"], f"{slug}-page{i+1}.jpg", img)
                                      for i, img in enumerate(images)]
                        payload = json.dumps(zernio.build_payload([account], text, link, title, media_urls[0], "",
                                                                  media_urls=media_urls))
                    status, detail, new_id = zernio.create_post(k["api_key"], json.loads(payload), idem)
                zid = new_id or zid
            except Exception as e:
                status, detail = "failed", str(e)[:400]
            con.execute("INSERT INTO sample_guide_deliveries(slug,account_id,key_id,status,detail,zernio_post_id,idem,payload,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(slug,account_id) DO UPDATE SET key_id=excluded.key_id, "
                        "status=excluded.status, detail=excluded.detail, zernio_post_id=excluded.zernio_post_id, "
                        "idem=excluded.idem, payload=excluded.payload, updated_at=excluded.updated_at",
                        (slug, account["id"], k["id"], status, detail, zid, idem, payload, now_utc().isoformat()))
            con.commit()
            results.append(f"{label}: {status}" + (f" ({detail})" if detail else ""))
    if not results:
        return "Sample guide is live on the website, but no main social account is enabled, so nothing was sent."
    return f"Sample guide {link} social: " + "; ".join(results)


def tiktok_gate(con, post, keys):
    """(allowed, reason): may this post go to TikTok (video copy only) right now?"""
    today = now_utc().astimezone(BERLIN).date()
    if today.isoformat() < TIKTOK_PAUSE_UNTIL:
        return False, f"TikTok paused until {TIKTOK_PAUSE_UNTIL} (duplicate/spam recovery)"
    deadline = (post["deadline_date"] or "")[:10]
    try:
        days = (date.fromisoformat(deadline) - today).days
    except ValueError:
        return False, "TikTok skipped: no fixed deadline (only near-deadline posts, max 2/day)"
    if not 0 <= days <= TIKTOK_DEADLINE_WINDOW_DAYS:
        return False, f"TikTok skipped: deadline in {days} days (only within {TIKTOK_DEADLINE_WINDOW_DAYS} days, max 2/day)"
    tiktok_ids = {a["id"] for k in keys for a in json.loads(k["accounts"]) if a["platform"] == "tiktok"}
    sent_today = 0
    for row in con.execute("SELECT payload, updated_at FROM video_deliveries "
                           "WHERE status IN ('sent','partial') AND payload IS NOT NULL").fetchall():
        try:
            when = datetime.fromisoformat(row["updated_at"]).astimezone(BERLIN).date()
            platforms = json.loads(row["payload"]).get("platforms", [])
        except (ValueError, TypeError):
            continue
        if when == today and any(p.get("accountId") in tiktok_ids for p in platforms):
            sent_today += 1
    if sent_today >= TIKTOK_MAX_PER_DAY:
        return False, f"TikTok skipped: daily limit of {TIKTOK_MAX_PER_DAY} already reached"
    return True, ""


def post_to_social(con, post_id):
    """Send one post to every enabled account of every Zernio key, all at the same time.

    Jobs go only to the accounts marked 'jobs only', and those accounts get nothing but jobs.

    The picture goes to all accounts. Platforms ticked on the Reels video page also get a video (the same
    picture with the active sound behind it), sent as a second post. A failed video never stops the picture.
    Non-job posts also go to Instagram and Facebook Stories (image only: the API shows no caption or
    link sticker on a Story), with the picture first padded to a 9:16 canvas by story_image() so the
    whole card fits uncropped. A failed story never stops the picture either."""
    post = con.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    keys = con.execute("SELECT * FROM api_keys ORDER BY id").fetchall()
    public_url = get_setting(con, "public_url").rstrip("/")
    if not public_url and os.environ.get("VERCEL_PROJECT_PRODUCTION_URL"):
        public_url = "https://" + os.environ["VERCEL_PROJECT_PRODUCTION_URL"]
    # UTM tags so Analytics can tell social traffic apart from Direct
    link = f"{public_url}/post/{post['slug']}?utm_source=social&utm_medium=post" if public_url else ""
    comment_link = f"{public_url}/post/{post['slug']}?utm_source=social&utm_medium=first_comment" if public_url else ""
    text = richtext.to_plain(post["social_html"], bool(post["fancy"]))
    if post["category"] == "jobs":
        text, link = job_caption(text), ""
    tiktok = get_setting(con, "tiktok_privacy")
    pinterest_board = get_setting(con, "pinterest_board_id")

    is_job = post["category"] == "jobs"
    audience = post["audience"] if "audience" in post.keys() else ""
    extra = audience in EXTRA_AUDIENCES
    extra_targets, extra_missing = extra_target_accounts(keys, audience) if extra else ({}, [])
    if extra and is_job:
        return "Published on the website. Extra-account audiences are for scholarships, not jobs, so nothing went to social media."
    if extra and extra_missing:
        return ("Published on the website. The extra-account post was not sent because these target account(s) "
                "are not connected/enabled: " + ", ".join(extra_missing) + ". Nothing was sent to another account.")
    for_jobs = jobs_accounts(con)
    if is_job:
        # Blue company @mentions on the America Jobs LinkedIn post (30+ companies).
        try:
            cache = json.loads(get_setting(con, "linkedin_job_mentions") or "{}")
        except ValueError:
            cache = {}
        for k in keys:
            disabled = set(json.loads(k["disabled"]))
            acct = next((a for a in json.loads(k["accounts"])
                         if a["id"] in for_jobs and a["id"] not in disabled and a["platform"] == "linkedin"), None)
            if acct:
                line, cache = zernio.job_mentions(k["api_key"], acct["id"], cache)
                set_setting(con, "linkedin_job_mentions", json.dumps(cache))
                con.commit()
                if line:
                    text = text.rstrip() + "\n\nRelevant experience may come from companies such as:\n" + line
                break

    def plan(table, allowed, allow_tiktok=False):
        """[(key, accounts, old delivery row)] still to send, and every account id that was eligible."""
        seen, jobs = set(), []
        for k in keys:
            disabled = set(json.loads(k["disabled"]))
            target_ids = {a["id"] for a in extra_targets.get(k["id"], [])}
            accounts = [a for a in json.loads(k["accounts"])
                        if a["id"] not in disabled and a["id"] not in seen
                        and not (a["platform"] == "telegram" and a["id"] in telegram_sent_accounts(con, post_id))
                        and (a["id"] in target_ids if extra else
                             not _extra_account_match(k, a) and (a["id"] in for_jobs) == is_job)
                        and (a["platform"] in allowed if allowed is not None else a["platform"] not in zernio.UNSUPPORTED)
                        and (a["platform"] != "tiktok" or (tiktok and allow_tiktok))]
            seen.update(a["id"] for a in accounts)
            old = con.execute(f"SELECT * FROM {table} WHERE post_id=? AND key_id=?", (post_id, k["id"])).fetchone()
            if old and old["payload"]:  # an earlier attempt must not reach an account that is no longer allowed
                before = {p["accountId"] for p in json.loads(old["payload"])["platforms"]}
                if not before <= {a["id"] for a in accounts}:
                    if old["status"] != "failed":
                        continue
                    old = None
            if accounts and old and old["status"] == "removed":
                continue  # taken down on purpose: never send it again
            if accounts and not (old and old["status"] == "sent"):
                jobs.append((dict(k), accounts, dict(old) if old else None))
        return seen, jobs

    if audience == "extra_reel":
        seen, jobs = set(), []
    else:
        seen, jobs = plan("deliveries", {"facebook", "instagram"} if extra else None)
    if extra:
        try:
            image = extra_flyer_image(con, post, public_url)
        except Exception as e:
            app.logger.exception("Could not make the extra-accounts flyer")
            return f"Published on the website. The extra-account flyer could not be made, so nothing went to social media: {str(e)[:200]}"
    else:
        image = con.execute("SELECT data FROM media WHERE name=?", (post["social_image"],)).fetchone()
        image = bytes(image["data"]) if image else None

    # the video: main posts follow Admin > Reels video; extra_reel always makes
    # one Reel for its two target accounts and never falls back to an image post.
    sound, vjobs, vnote = video.active_sound(con), [], ""
    wanted = set(video.platforms(con)) - {"telegram"}  # Telegram: thumbnail image only, no video copy
    if audience == "extra_reel":
        seen, vjobs = plan("video_deliveries", {"facebook", "instagram"})
        if vjobs and not sound:
            return ("Published on the website. The extra-account Reel was not sent because no sound has been "
                    "uploaded (Admin > Reels video). Nothing was sent to another account.")
    elif not extra and wanted:
        tt_ok, tt_reason = tiktok_gate(con, post, keys) if "tiktok" in wanted and not is_job else (False, "")
        if "tiktok" in wanted and not tt_ok and tt_reason:
            vnote = " " + tt_reason + "."
        _, vjobs = plan("video_deliveries", wanted, allow_tiktok=tt_ok)
        if vjobs and not sound:
            vjobs, vnote = [], " No video was made because no sound has been uploaded (Admin > Reels video)."
    sjobs = []
    if not is_job and not extra:
        _, sjobs = plan("story_deliveries", set(zernio.STORY_PLATFORMS))
    story_pic = None
    if sjobs and image:
        try:
            story_pic = story_image(image)
        except Exception:
            app.logger.exception("Could not pad the story picture; sending the original")
            story_pic = image
    story_clip = None
    if sjobs and story_pic:
        try:
            story_clip = video.make_story_video(story_pic)
        except Exception:
            app.logger.exception("Could not make story video; sending story picture")
    clip, clip_error = None, ""
    if vjobs:
        try:
            if image is None:
                raise video.VideoError("The social media image is missing.")
            clip_image = extra_reel_frame(image) if audience == "extra_reel" else image
            clip = video.make_video(clip_image, bytes(sound["data"]), os.path.splitext(sound["name"])[1].lower() or ".mp3")
        except Exception as e:
            app.logger.exception("Could not make the video")
            clip_error = str(e)[:300]
    results, vresults, sresults = {}, {}, {}

    def run(k, accounts, old, kind="image"):
        out = {"video": vresults, "story": sresults}.get(kind, results)
        idem = old["idem"] if old else str(uuid.uuid4())
        payload = old["payload"] if old else None
        zid = (old or {}).get("zernio_post_id") or ""
        try:
            if zid:  # already created at Zernio: retry only the platforms that failed
                status, detail, new_id = zernio.retry_post(k["api_key"], zid)
            else:
                if old and old["status"] == "failed" and (old["detail"] or "")[:1] == "4":
                    idem, payload = str(uuid.uuid4()), None  # rejected request: build a fresh one
                if not payload:
                    story_video = kind == "story" and bool(story_clip)
                    if kind == "video" or story_video:
                        data = clip if kind == "video" else story_clip
                        if data is None:
                            raise zernio.ZernioError(clip_error or "The video could not be made.")
                        media_url = zernio.upload_media(k["api_key"], f"{post['slug']}.mp4", data)
                    else:
                        if image is None:
                            raise zernio.ZernioError("The social media image is missing.")
                        if kind == "story":  # 9:16 padded copy, so the card is never cropped
                            media_url = zernio.upload_media(k["api_key"], f"{post['slug']}-story.jpg",
                                                            story_pic or image)
                        elif accounts and all(a["platform"] == "telegram" for a in accounts):
                            # Telegram gets the wide website thumbnail, not the social flyer
                            trow = con.execute("SELECT data FROM media WHERE name=?", (post["thumb"],)).fetchone()
                            if not trow:
                                raise zernio.ZernioError("The thumbnail image is missing.")
                            media_url = zernio.upload_media(k["api_key"], post["thumb"], bytes(trow["data"]))
                        else:
                            media_url = zernio.upload_media(k["api_key"], post["social_image"], image)
                    payload = json.dumps(zernio.build_payload(accounts, text, link, post["title"], media_url, tiktok,
                                                                video=kind == "video" or story_video, story=kind == "story",
                                                                pinterest_board=pinterest_board))
                status, detail, new_id = zernio.create_post(k["api_key"], json.loads(payload), idem)
            out[k["id"]] = (status, detail, new_id or zid, idem, payload)
        except Exception as e:  # network problems must never stop the website post
            out[k["id"]] = ("failed", str(e)[:400], zid, idem, payload)

    threads = [threading.Thread(target=run, args=job) for job in jobs] \
        + [threading.Thread(target=run, args=(*job, "video")) for job in vjobs] \
        + [threading.Thread(target=run, args=(*job, "story")) for job in sjobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for table, rows in (("deliveries", results), ("video_deliveries", vresults), ("story_deliveries", sresults)):
        for key_id, row in rows.items():
            con.execute(f"INSERT INTO {table}(post_id,key_id,status,detail,zernio_post_id,idem,payload,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(post_id,key_id) DO UPDATE SET status=excluded.status, "
                        "detail=excluded.detail, zernio_post_id=excluded.zernio_post_id, idem=excluded.idem, "
                        "payload=excluded.payload, updated_at=excluded.updated_at",
                        (post_id, key_id, *row, now_utc().isoformat()))
    con.commit()
    # first comment = link, on every copy that just went out (jobs keep their "Interested" funnel)
    comment_note = ""
    if comment_link and not is_job:
        sent = [(k["api_key"], results[k["id"]][2], accounts, results[k["id"]][1])
                for k, accounts, _old in jobs if k["id"] in results and results[k["id"]][0] in ("sent", "partial")]
        sent += [(k["api_key"], vresults[k["id"]][2], accounts, vresults[k["id"]][1])
                 for k, accounts, _old in vjobs if k["id"] in vresults and vresults[k["id"]][0] in ("sent", "partial")]
        if sent:
            done, failed = post_first_comments(post_id, comment_link, sent)
            if done:
                comment_note = f" First comment with the link posted on: {', '.join(done)}."
            if failed:
                comment_note += " First comment failed on: " + " | ".join(failed) + "."
    if not keys:
        return "Published on the website. No Zernio API key has been added, so nothing went to social media."
    if is_job and not seen:
        return ("Published on the website. No enabled LinkedIn page is marked 'jobs only' in Admin > Settings, "
                "so this job was not sent to social media.")
    if extra and not jobs and not vjobs:
        return ("Published on the website and already sent to the extra "
                + ("Reel" if audience == "extra_reel" else "image") + " accounts; nothing was sent again.")
    if not jobs and not vjobs and not seen:
        return "Published on the website. No social account is enabled, so nothing went to social media."
    bad = [r for r in results.values() if r[0] != "sent"]
    vbad = [r for r in vresults.values() if r[0] != "sent"]
    extra_label = "extra Reel accounts only" if audience == "extra_reel" else "extra image accounts only"
    msg = ("Published on the website, but some social posts did not finish: " + " | ".join(r[1] for r in bad)) if bad \
        else ("Published on the website and sent to your jobs LinkedIn page only." if is_job
              else f"Published on the website and sent to your {extra_label}." if extra
              else "Published on the website and sent to your social accounts.")
    if vbad:
        msg += " The video did not finish: " + " | ".join(r[1] for r in vbad)
    elif vresults:
        msg += " The video was sent too."
    sbad = [r for r in sresults.values() if r[0] != "sent"]
    if sbad:
        msg += " The story did not finish: " + " | ".join(r[1] for r in sbad)
    elif sresults:
        msg += " The Instagram/Facebook story was sent too."
    if is_job or extra:
        return msg + vnote
    if not tiktok and any(a["platform"] == "tiktok" and a["id"] not in set(json.loads(k["disabled"]))
                          for k in keys for a in json.loads(k["accounts"])):
        msg += " TikTok was skipped: choose a privacy level for TikTok in Admin > Settings."
    # explain why YouTube / TikTok got no video
    enabled = {a["platform"] for k in keys for a in json.loads(k["accounts"]) if a["id"] not in set(json.loads(k["disabled"]))}
    why = []
    for pf in ("youtube", "tiktok"):
        if pf not in enabled:
            why.append(f"{pf.capitalize()}: no connected account (connect it in Zernio, then press Refresh on Admin > Zernio keys)")
        elif pf not in wanted:
            why.append(f"{pf.capitalize()}: not ticked on Admin > Reels video")
    if why:
        msg += " No video for " + "; ".join(why) + "."
    return msg + comment_note + vnote


def public_base(con):
    url = get_setting(con, "public_url").rstrip("/")
    if not url and os.environ.get("VERCEL_PROJECT_PRODUCTION_URL"):
        url = "https://" + os.environ["VERCEL_PROJECT_PRODUCTION_URL"]
    return url


def mail_ready(con):
    """Site mail can go out via Resend (env key) or the Admin > Email SMTP account."""
    if mailer.api_key():
        return True
    ec = globals().get("emailcenter")
    return bool(ec and ec.smtp_available(con))


def email_subscribers(con, post_id, force=False):
    """Email the subscriber list about one published post (through Resend). Never raises.

    Automatic sends happen once per post. force=True (the dashboard button) sends to anyone who has not
    had this post yet, so it also finishes a list that was cut short."""
    try:
        post = con.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        if not post or post["status"] != "published" or re.match(r"sample-\d$", post["slug"]):
            return ""
        if not force and get_setting(con, "email_on_publish", "1") != "1":
            return ""
        if not mail_ready(con):
            return ("Subscribers were not emailed: set RESEND_API_KEY in the server environment "
                    "or fill in the SMTP settings in Admin > Email.")
        base = public_base(con)
        if not base:
            return "Subscribers were not emailed: fill in the public website address in Admin > Settings."
        if not force:  # claim the post so two runners never mail it twice
            claimed = con.execute("UPDATE posts SET emailed_at=? WHERE id=? AND emailed_at IS NULL",
                                  (now_utc().isoformat(), post_id))
            con.commit()
            if claimed.rowcount != 1:
                return ""
        people = [r["email"] for r in con.execute(
            "SELECT email FROM subscribers WHERE confirmed_at IS NOT NULL AND email NOT IN "
            "(SELECT email FROM email_log WHERE post_id=?) "
            "ORDER BY created_at", (post_id,)).fetchall()]
        if not people:
            return "No subscribers to email." if force else ""

        def done(chunk):
            for em in chunk:
                con.execute("INSERT INTO email_log VALUES(?,?,?) ON CONFLICT DO NOTHING", (post_id, em, now_utc().isoformat()))
            con.commit()

        send_fn = mailer.send_post if mailer.api_key() else (
            lambda *a, **kw: emailcenter.send_post_smtp(con, *a, **kw))
        sent, left, error = send_fn(post, CATEGORIES, base, people, app.secret_key,
                                    get_setting(con, "contact_email") or None, done,
                                    get_setting(con, "email_style", "rich"))
        if error:
            return f"Emailed {sent} subscriber(s), but then it stopped: {error}"
        if left:
            return f"Emailed {sent} subscriber(s); {left} more are waiting. Press 'Email subscribers' on the post to send the rest."
        return f"Emailed {sent} subscriber(s)."
    except Exception as e:
        app.logger.exception("Emailing subscribers failed")
        return f"Subscribers were not emailed: {str(e)[:200]}"


def publish(con, post_id):
    con.execute("UPDATE posts SET status='published', published_at=? WHERE id=?", (now_utc().isoformat(), post_id))
    con.commit()
    mail = email_subscribers(con, post_id)  # first: subscribers hear about it at once, before the slower social posting
    message = post_to_social(con, post_id)
    return f"{message} {mail}".strip()


def queue_per_day(con):
    try:
        n = int(get_setting(con, "queue_per_day") or DEFAULT_PER_DAY)
    except ValueError:
        n = DEFAULT_PER_DAY
    return max(1, min(MAX_PER_DAY, n))


def slot_minutes(n):
    """Minute of the German day for each publishing slot: 8 a day = 00:00, 03:00, 06:00 ... 21:00."""
    return [round(i * 1440 / n) for i in range(n)]


def slot_label(n):
    return ", ".join(f"{m // 60:02d}:{m % 60:02d}" for m in slot_minutes(n))


def queue_decision(con, now):
    """Read-only look at the queue: (row to publish or None, why nothing goes out, details).

    Shared by run_due_queue (which then publishes) and the admin 'Test queue' button (which does not).
    `now` is a Berlin datetime.
    """
    today = now.date().isoformat()
    minute_now = now.hour * 60 + now.minute
    n = queue_per_day(con)
    due = sum(1 for m in slot_minutes(n) if m <= minute_now)
    done = int(get_setting(con, "queue_done") or 0) if get_setting(con, "queue_day") == today else 0
    info = {"per_day": n, "due": due, "done": done, "today": today}
    if done >= due:
        return None, f"All {due} slot(s) that have arrived today are already used ({done} post(s) published today)." \
            if due else "The first slot of the German day (00:00) has not arrived yet.", info
    last = get_setting(con, "queue_last")
    if last:
        wait = 30 * (1440 / n) - (now.astimezone(timezone.utc) - datetime.fromisoformat(last)).total_seconds()
        if wait > 0:  # catching up after missed slots: keep half a slot of space between posts
            return None, f"Catching up after missed slots: next post in about {int(wait // 60) + 1} min " \
                "(half a slot is kept between posts).", info
    for r in con.execute("SELECT id, title, created_at FROM posts WHERE status='queued' ORDER BY position, id").fetchall():
        if datetime.fromisoformat(r["created_at"]).astimezone(BERLIN).date().isoformat() < today:
            return r, "", info
    queued = con.execute("SELECT COUNT(*) AS n FROM posts WHERE status='queued'").fetchone()["n"]
    return None, ("The queue is empty." if not queued else
                  "Every queued post was added today; posts go out from the next day on."), info


def finish_pending_emails():
    """A post of the last two days whose email run was cut short (many subscribers) gets the rest now. Never raises."""
    try:
        con = connect()
        try:
            if get_setting(con, "email_on_publish", "1") != "1" or not mail_ready(con):
                return
            since = (now_utc() - timedelta(days=2)).isoformat()
            for r in con.execute("SELECT id FROM posts WHERE status='published' AND emailed_at IS NOT NULL AND published_at >= ? "
                                 "AND slug NOT LIKE 'sample-%' AND EXISTS (SELECT 1 FROM subscribers s WHERE s.confirmed_at IS NOT NULL "
                                 "AND s.email NOT IN (SELECT email FROM email_log WHERE post_id=posts.id)) ORDER BY id LIMIT 1", (since,)).fetchall():
                email_subscribers(con, r["id"], force=True)
        finally:
            con.close()
    except Exception:
        app.logger.exception("Finishing the subscriber emails failed")


def run_due_queue(now=None):
    """Publish one queued post for each publishing slot of the German day that has arrived.

    The number of slots a day is the 'Posts per day' setting (default 8), spread evenly from 00:00.
    A post is only eligible on a day after the day it was queued. Call this often (every 5-15 minutes):
    one post goes out per call, and if slots were missed they are caught up with a gap between posts.
    """
    now = (now or now_utc()).astimezone(BERLIN)
    finish_pending_emails()
    con = connect()
    try:
        con.lock()  # prevents two processes taking the same item
        row, _, info = queue_decision(con, now)
        if not row:
            con.rollback()
            return None
        stamp = now.astimezone(timezone.utc).isoformat()
        set_setting(con, "queue_day", info["today"])
        set_setting(con, "queue_done", str(info["done"] + 1))
        set_setting(con, "queue_last", stamp)
        con.execute("UPDATE posts SET status='published', published_at=? WHERE id=?", (stamp, row["id"]))
        con.commit()
        mail = email_subscribers(con, row["id"])  # first: subscribers hear about it at once
        message = post_to_social(con, row["id"])
        app.logger.warning("Queue: post %s. %s %s", row["id"], message, mail)
        return row["id"]
    finally:
        con.close()


def record_cron_call(result):
    """Remember that the queue runner (GitHub / Vercel cron) reached the site, and what happened."""
    try:
        con = connect()
        try:
            set_setting(con, "cron_last_call", now_utc().isoformat())
            set_setting(con, "cron_last_result", result)
            con.commit()
        finally:
            con.close()
    except Exception:
        app.logger.exception("Could not record the queue runner call")


def start_scheduler():
    """Local use only. On Vercel the daily cron job calls /api/cron/queue instead."""
    def loop():
        while True:
            try:
                run_due_queue()
            except Exception:
                app.logger.exception("Queue check failed")
            try:
                emailcenter.run_all_ticks()  # own server: keeps running email campaigns going
            except Exception:
                app.logger.exception("Email campaign check failed")
            time.sleep(30)
    threading.Thread(target=loop, daemon=True).start()


@app.get("/api/cron/queue")
def cron_queue():
    secret = os.environ.get("CRON_SECRET", "")
    sent = request.headers.get("Authorization", "")
    if not secret or not secrets.compare_digest(sent, f"Bearer {secret}"):
        abort(401)
    try:
        published = run_due_queue()
    except Exception as e:
        record_cron_call(f"error: {type(e).__name__}: {e}"[:300])
        raise
    record_cron_call("published post %s" % published if published else "checked, nothing due")
    try:  # keep the visitor statistics to the last analytics.KEEP_DAYS days
        analytics.purge(db())
    except Exception:
        app.logger.exception("Could not clean old visitor statistics")
    try:  # answer new social comments (only when a Gemini key is saved and the mode is not Off)
        socialcomments.run_cron(db())
    except Exception:
        app.logger.exception("Could not process social comments")
    return jsonify(published=published)


def queue_schedule(con, rows):
    """Expected German publish time for each queued row, in order."""
    n = queue_per_day(con)
    mins = slot_minutes(n)
    now = datetime.now(BERLIN)
    day = now.date()
    idx = int(get_setting(con, "queue_done") or 0) if get_setting(con, "queue_day") == day.isoformat() else 0
    out = []
    for r in rows:
        earliest = datetime.fromisoformat(r["created_at"]).astimezone(BERLIN).date() + timedelta(days=1)
        while True:
            if day < earliest:
                day, idx = earliest, 0
            if idx >= n:
                day, idx = day + timedelta(days=1), 0
                continue
            break
        slot = datetime.combine(day, dtime(mins[idx] // 60, mins[idx] % 60), BERLIN)
        out.append((r, "next run" if slot <= now else slot.strftime("%a %d %b %Y at %H:%M")))
        idx += 1
    return out


def ago(iso):
    mins = int((now_utc() - datetime.fromisoformat(iso)).total_seconds() // 60)
    return "just now" if mins < 1 else f"{mins} min ago" if mins < 90 else f"{mins // 60} h ago" if mins < 2880 else f"{mins // 1440} days ago"


def queue_check(now=None):
    """Health check of the queue; changes nothing. Returns [(level, title, detail)], level = ok / warn / bad."""
    now = (now or now_utc()).astimezone(BERLIN)
    out = []
    con = connect()
    try:
        # 1. is the runner (GitHub workflow) reaching the site?
        last, result = get_setting(con, "cron_last_call"), get_setting(con, "cron_last_result")
        if not os.environ.get("CRON_SECRET"):
            out.append(("bad", "CRON_SECRET is not set on the website",
                        "Add CRON_SECRET to the server environment (or Vercel settings), then restart the app. Without it the queue runner is refused."))
        else:
            out.append(("ok", "CRON_SECRET is set on the website", ""))
        if not last:
            out.append(("bad", "The queue runner has never reached the site",
                        "GitHub repo, Settings, Secrets and variables, Actions: SITE_URL must be your full site address "
                        "(https://...) and CRON_SECRET must equal the one on the server. Then Actions, Run post queue, Run workflow."))
        else:
            age = (now_utc() - datetime.fromisoformat(last)).total_seconds() / 60
            lvl = "ok" if age <= 35 else "warn" if age <= 120 else "bad"
            hint = "" if lvl == "ok" else " It should call every 15 minutes: check the Actions tab on GitHub (failed or disabled runs)."
            out.append((lvl, f"Queue runner last called {ago(last)}", f"Result: {result}.{hint}"))
            if result.startswith("error"):
                out.append(("bad", "The last queue run failed on the site", result))
        # 2. what is in the queue and would anything go out now?
        queued = con.execute("SELECT COUNT(*) AS n FROM posts WHERE status='queued'").fetchone()["n"]
        row, why, info = queue_decision(con, now)
        out.append(("ok" if queued else "warn", f"{queued} post(s) in the queue",
                    f"{info['per_day']} posts per day ({slot_label(info['per_day'])}), Berlin time now {now:%a %d %b %H:%M}. "
                    f"Slots arrived today: {info['due']}, used: {info['done']}."))
        if row:
            out.append(("ok", "A post is due right now", f"'{row['title']}' will be published at the next runner call (within 15 minutes)."))
        else:
            out.append(("ok" if not queued or info["done"] >= info["due"] else "warn", "No post is due right now", why))
        # 3. social posting
        keys = con.execute("SELECT * FROM api_keys").fetchall()
        enabled = sum(len(json.loads(k["accounts"])) - len(json.loads(k["disabled"])) for k in keys)
        if not keys:
            out.append(("warn", "No Zernio API key", "Queued posts go on the website only. Add a key under Settings to also post to social media."))
        elif enabled <= 0:
            out.append(("warn", "No social account is enabled", "Queued posts go on the website only."))
        else:
            out.append(("ok", f"{enabled} social account(s) enabled on {len(keys)} key(s)", ""))
        pub = get_setting(con, "public_url") or os.environ.get("VERCEL_PROJECT_PRODUCTION_URL", "")
        if not pub:
            out.append(("warn", "Website address for social links is not set", "Posts will go out without a link back to the site."))
    finally:
        con.close()
    return out


@app.post("/admin/queue-test")
@admin_required
def queue_test():
    return render_dashboard(checks=queue_check())


@app.post("/admin/queue-settings")
@admin_required
def queue_settings():
    try:
        n = int(request.form.get("per_day", ""))
        if not 1 <= n <= MAX_PER_DAY:
            raise ValueError
    except ValueError:
        flash(f"Posts per day must be a whole number from 1 to {MAX_PER_DAY}.")
        return redirect(url_for("dashboard"))
    set_setting(db(), "queue_per_day", str(n))
    db().commit()
    flash(f"Saved: {n} posts per day ({slot_label(n)}).")
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------- admin

@app.route("/admin/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ip, con = request.remote_addr or "?", db()
        con.execute("DELETE FROM login_attempts WHERE ts < ?", (int(time.time()) - 600,))
        recent = con.execute("SELECT COUNT(*) AS n FROM login_attempts WHERE ip=?", (ip,)).fetchone()["n"]
        if recent >= 8:
            flash("Too many wrong attempts. Wait 10 minutes.")
        elif request.form.get("username") == "admin" and check_password_hash(
                get_setting(con, "password"), request.form.get("password", "")):
            con.execute("DELETE FROM login_attempts WHERE ip=?", (ip,))
            con.commit()
            session.clear()
            session["admin"] = True
            session.permanent = True
            return redirect(url_for("dashboard"))
        else:
            con.execute("INSERT INTO login_attempts VALUES(?,?)", (ip, int(time.time())))
            flash("Wrong user name or password.")
        con.commit()
    return render_template("login.html")


@app.post("/admin/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


@app.get("/admin/comments")
@admin_required
def comments_admin():
    rows = db().execute("SELECT c.*, p.title, p.slug FROM comments c LEFT JOIN posts p ON p.id=c.post_id "
                        "ORDER BY (c.reply='') DESC, c.id DESC LIMIT 500").fetchall()
    return render_template("comments.html", comments=rows, waiting=sum(1 for c in rows if not c["reply"]))


@app.post("/admin/comments/<int:cid>/reply")
@admin_required
def comment_reply(cid):
    reply = request.form.get("reply", "").strip()[:3000]
    db().execute("UPDATE comments SET reply=?, replied_at=? WHERE id=?",
                 (reply, now_utc().isoformat() if reply else None, cid))
    db().commit()
    note = ""
    if reply:  # the person also gets the reply by email
        try:
            c = db().execute("SELECT c.*, p.title, p.slug FROM comments c JOIN posts p ON p.id=c.post_id WHERE c.id=?", (cid,)).fetchone()
            base = public_base(db())
            if c and base and mail_ready(db()):
                if mailer.api_key():
                    mailer.send_comment_reply(base, c["email"], c["name"], c, c["body"], reply, get_setting(db(), "contact_email") or None)
                else:
                    subject, body, text = mailer.build_comment_reply(base, c["email"], c["name"], c, c["body"], reply)
                    emailcenter.send_site_mail(db(), c["email"], subject, text, body,
                                               get_setting(db(), "contact_email") or None)
                note = " It was also emailed to the commenter."
        except Exception:
            app.logger.exception("Could not email the comment reply")
            note = " The email to the commenter could not be sent."
    flash(("Reply saved. It now shows under the comment." + note) if reply else "Reply removed.")
    return redirect(url_for("comments_admin"))


@app.post("/admin/comments/<int:cid>/delete")
@admin_required
def comment_delete(cid):
    db().execute("DELETE FROM comments WHERE id=?", (cid,))
    db().commit()
    flash("Comment deleted.")
    return redirect(url_for("comments_admin"))


@app.get("/admin")
@admin_required
def dashboard():
    return render_dashboard()


def render_dashboard(checks=None):
    con = db()
    queued = con.execute("SELECT * FROM posts WHERE status='queued' ORDER BY position, id").fetchall()
    done = con.execute("SELECT * FROM posts WHERE status='published' ORDER BY published_at DESC LIMIT 100").fetchall()
    deliveries = {}
    for d in con.execute("SELECT d.*, k.label FROM deliveries d LEFT JOIN api_keys k ON k.id=d.key_id"):
        deliveries.setdefault(d["post_id"], []).append(d)
    for table, suffix in (("video_deliveries", "video"), ("story_deliveries", "story"), ("extra_reel_deliveries", "extra reel")):
        for d in con.execute(f"SELECT d.*, k.label FROM {table} d LEFT JOIN api_keys k ON k.id=d.key_id"):
            d = dict(d)
            d["label"] = f"{d['label'] or 'removed key'} ({suffix})"
            deliveries.setdefault(d["post_id"], []).append(d)
    has_samples = con.execute(f"SELECT 1 FROM posts WHERE {SAMPLE_SQL}", SAMPLE_SLUGS).fetchone()
    per_day = queue_per_day(con)
    return render_template("dashboard.html", has_samples=has_samples, samples_hidden=samples_hidden(con), queue=queue_schedule(con, queued), done=done, deliveries=deliveries,
                           per_day=per_day, slots=slot_label(per_day), max_per_day=MAX_PER_DAY, checks=checks,
                           using_default=check_password_hash(get_setting(con, "password"), "admin999"))


def flatten_image(stream):
    """Validate an image, flatten it on white and shrink it to at most 1600 px. Returns a PIL RGB image."""
    try:
        img = Image.open(stream)
        if img.format not in ("JPEG", "PNG", "WEBP", "GIF"):
            raise ValueError
        img = ImageOps.exif_transpose(img).convert("RGBA")
        flat = Image.new("RGB", img.size, "white")
        flat.paste(img, mask=img.getchannel("A"))
        flat.thumbnail((1600, 1600))
    except Exception:
        raise ValueError("Images must be JPG, PNG, WEBP or GIF files.")
    return flat


def put_media(con, img, quality=85):
    """Keep a PIL image as JPEG in the media table and return its (random) file name."""
    name = f"{uuid.uuid4().hex}.jpg"
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality)
    con.execute("INSERT INTO media(name, data) VALUES(?,?)", (name, out.getvalue()))
    return name


def store_image(con, stream):
    """Validate an image, flatten it to JPEG, keep it in the media table and return its file name."""
    return put_media(con, flatten_image(stream))


def save_image(field, required=True):
    f = request.files.get(field)
    if not f or not f.filename:
        if required:
            raise ValueError("Please upload both images.")
        return None
    return store_image(db(), f.stream)


def insert_post(con, data, status="queued"):
    """Add a post at the end of the queue (the caller publishes it if it should go out now)."""
    base = re.sub(r"[^a-z0-9]+", "-", data["title"].lower()).strip("-")
    if len(base) > 70:
        base = base[:70].rsplit("-", 1)[0].strip("-")
    base = base or "post"
    slug = designer.slug_in_design(data.get("design")) or base  # a designed picture may carry a QR code for this address
    while con.execute("SELECT 1 FROM posts WHERE slug=?", (slug,)).fetchone():
        slug = f"{base}-{secrets.token_hex(2)}"
    position = con.execute("SELECT COALESCE(MAX(position),0)+1 AS n FROM posts").fetchone()["n"]
    stamp = now_utc().isoformat()
    data = {**data, "slug": slug, "status": status, "created_at": stamp, "updated_at": stamp, "position": position}
    data.setdefault("share_count", 0)
    data["country"] = country_slug(data.get("country")) or derive_country(data["title"], data.get("design", ""))
    data["deadline_date"] = parse_deadline(data.get("deadline_date")) or derive_deadline(
        data.get("design", ""), data.get("social_html", ""))
    data.setdefault("degree_level", DEGREE_BY_CATEGORY.get(data["category"], ""))
    if not data.get("funding_type") and "fully funded" in (data["title"] + data.get("social_html", "")).lower():
        data["funding_type"] = "Fully Funded"
    data.setdefault("funding_type", "")
    new_id = con.execute(f"INSERT INTO posts({', '.join(data)}) VALUES({', '.join('?' * len(data))}) RETURNING id",
                         tuple(data.values())).fetchone()["id"]
    con.commit()
    return new_id


def read_form(existing=None):
    title = " ".join(request.form.get("title", "").split())[:200]
    category_slug = request.form.get("category")
    content = richtext.sanitize(request.form.get("content_html"))
    social = richtext.sanitize(request.form.get("social_html"))
    if not title or category_slug not in CATEGORIES:
        raise ValueError("Please enter a title and choose a category.")
    if not richtext.to_plain(content) or not richtext.to_plain(social):
        raise ValueError("Please fill in both the website content and the social media description.")
    links = {}
    for field, label in (("official_url", "Official Website"), ("apply_url", "Apply Now")):
        link = request.form.get(field, "").strip()
        if link and not re.match(r"^https?://[^\s]+$", link, re.I):
            raise ValueError(f"The {label} link must start with http:// or https://")
        links[field] = link[:500]
    thumb = save_image("thumb", not existing)
    social_image = save_image("social_image", not existing)
    data = {**links, "title": title, "category": category_slug, "content_html": content, "social_html": social,
            "fancy": 1 if request.form.get("fancy") else 0,
            "thumb": thumb or existing["thumb"], "social_image": social_image or existing["social_image"]}
    if existing and thumb:
        data["design"] = ""  # a new uploaded thumbnail replaces the designed one on the website
    return data


@app.route("/admin/new", methods=["GET", "POST"])
@app.route("/admin/edit/<int:post_id>", methods=["GET", "POST"])
@admin_required
def editor(post_id=None):
    con = db()
    existing = None
    if post_id:
        existing = con.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone() or abort(404)
    if request.method == "POST":
        try:
            data = read_form(existing)
        except ValueError as e:
            con.rollback()
            return jsonify(error=str(e)), 400
        if existing:
            data["updated_at"] = now_utc().isoformat()
            con.execute(f"UPDATE posts SET {', '.join(k + '=?' for k in data)} WHERE id=?", (*data.values(), post_id))
            drop_media(con, (existing["thumb"], existing["social_image"], *designer.design_image_names(existing["design"])),
                       keep=(data["thumb"], data["social_image"], *designer.design_image_names(data.get("design", existing["design"]))))
            con.commit()
            flash("Saved. Posts already sent to social media are not changed.")
        else:
            action = request.form.get("action")
            if action not in ("now", "queue"):
                return jsonify(error="Choose Post now or Add to queue."), 400
            new_id = insert_post(con, data)
            if action == "now":
                flash(publish(con, new_id))
            else:
                flash("Added to the queue.")
        return jsonify(redirect=url_for("dashboard"))
    return render_template("editor.html", post=existing)


@app.post("/admin/remove-samples")
@admin_required
def remove_samples():
    con = db()
    for row in con.execute(f"SELECT id, thumb FROM posts WHERE {SAMPLE_SQL}", SAMPLE_SLUGS).fetchall():
        con.execute("DELETE FROM posts WHERE id=?", (row["id"],))
        drop_media(con, (row["thumb"],))
    con.commit()
    flash("Sample posts removed.")
    return redirect(url_for("dashboard"))


@app.post("/admin/toggle-samples")
@admin_required
def toggle_samples():
    con = db()
    hide = not samples_hidden(con)
    set_setting(con, "hide_samples", "1" if hide else "0")
    con.commit()
    flash("Sample posts are now hidden from the public site." if hide else "Sample posts are visible on the public site again.")
    return redirect(url_for("dashboard"))


@app.post("/admin/preview")
@admin_required
def preview():
    text = richtext.to_plain(request.form.get("social_html"), bool(request.form.get("fancy")))
    return jsonify(text=text, length=len(text))


@app.post("/admin/post/<int:post_id>/<action>")
@admin_required
def post_action(post_id, action):
    con = db()
    post = con.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone() or abort(404)
    queued = post["status"] == "queued"
    if action == "delete":
        con.execute("DELETE FROM posts WHERE id=?", (post_id,))
        con.execute("DELETE FROM deliveries WHERE post_id=?", (post_id,))
        con.execute("DELETE FROM video_deliveries WHERE post_id=?", (post_id,))
        con.execute("DELETE FROM story_deliveries WHERE post_id=?", (post_id,))
        con.execute("DELETE FROM extra_reel_deliveries WHERE post_id=?", (post_id,))
        drop_media(con, (post["thumb"], post["social_image"], *designer.design_image_names(post["design"])))
        flash("Deleted from the website. Anything already on social media stays there.")
    elif action == "now" and queued:
        con.commit()
        flash(publish(con, post_id))
    elif action == "retry" and not queued and not re.match(r"sample-\d$", post["slug"]):
        flash(post_to_social(con, post_id))
    elif action == "email" and not queued and not re.match(r"sample-\d$", post["slug"]):
        flash(email_subscribers(con, post_id, force=True) or "Nothing to send.")
    elif action in ("up", "down") and queued:
        op, order = ("<", "DESC") if action == "up" else (">", "ASC")
        other = con.execute(f"SELECT id, position FROM posts WHERE status='queued' AND position {op} ? "
                            f"ORDER BY position {order} LIMIT 1", (post["position"],)).fetchone()
        if other:
            con.execute("UPDATE posts SET position=? WHERE id=?", (other["position"], post_id))
            con.execute("UPDATE posts SET position=? WHERE id=?", (post["position"], other["id"]))
    else:
        abort(400)
    con.commit()
    return redirect(url_for("dashboard"))


@app.route("/admin/settings", methods=["GET", "POST"])
@admin_required
def settings():
    con = db()
    if request.method == "POST":
        what = request.form.get("what")
        key_id = request.form.get("key_id", type=int)
        try:
            if what == "add_key":
                key = request.form.get("api_key", "").strip()
                if not key:
                    raise ValueError("Paste an API key first.")
                if con.execute("SELECT 1 FROM api_keys WHERE api_key=?", (key,)).fetchone():
                    raise ValueError("That key has already been added.")
                accounts = zernio.list_accounts(key)
                label = request.form.get("label", "").strip() or "Zernio key"
                con.execute("INSERT INTO api_keys(label, api_key, accounts) VALUES(?,?,?)",
                            (label, key, json.dumps(accounts)))
                flash(f"Key added. {len(accounts)} connected account(s) found.")
            elif what in ("save_accounts", "refresh", "delete_key"):
                row = con.execute("SELECT * FROM api_keys WHERE id=?", (key_id,)).fetchone() or abort(404)
                if what == "refresh":
                    accounts = zernio.list_accounts(row["api_key"])
                    con.execute("UPDATE api_keys SET accounts=? WHERE id=?", (json.dumps(accounts), key_id))
                    flash(f"{len(accounts)} connected account(s) found.")
                elif what == "save_accounts":
                    enabled = set(request.form.getlist("enabled"))
                    off = [a["id"] for a in json.loads(row["accounts"]) if a["id"] not in enabled]
                    con.execute("UPDATE api_keys SET disabled=? WHERE id=?", (json.dumps(off), key_id))
                    mine = {a["id"] for a in json.loads(row["accounts"])}
                    marked = (jobs_accounts(con) - mine) | (set(request.form.getlist("jobs_only")) & mine)
                    set_setting(con, "jobs_accounts", json.dumps(sorted(marked)))
                    flash("Account choice saved.")
                else:
                    con.execute("DELETE FROM api_keys WHERE id=?", (key_id,))
                    flash("Key removed.")
            elif what == "site":
                url = request.form.get("public_url", "").strip().rstrip("/")
                if url and not re.match(r"^https?://[^\s]+$", url):
                    raise ValueError("The website address must start with https://")
                level = request.form.get("tiktok_privacy", "")
                set_setting(con, "public_url", url)
                set_setting(con, "contact_email", request.form.get("contact_email", "").strip())
                set_setting(con, "email_on_publish", "1" if request.form.get("email_on_publish") else "0")
                set_setting(con, "email_style", "rich" if request.form.get("email_style") == "rich" else "plain")
                set_setting(con, "tiktok_privacy", level if level in TIKTOK_LEVELS else "")
                set_setting(con, "pinterest_board_id", request.form.get("pinterest_board_id", "").strip()[:100])
                for key, label, _, _ in SOCIALS:
                    link = request.form.get("social_" + key, "").strip()
                    if link and not re.match(r"^https?://[^\s]+$", link):
                        raise ValueError(f"The {label} link must start with https://")
                    set_setting(con, "social_" + key, link)
                flash("Settings saved.")
            elif what == "test_email":
                to = request.form.get("to", "").strip().lower()
                if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", to):
                    raise ValueError("Enter a valid email address for the test.")
                if not mail_ready(con):
                    raise ValueError("Set RESEND_API_KEY in the server environment or fill in the SMTP settings in Admin > Email.")
                base = public_base(con)
                if not base:
                    raise ValueError("Fill in the public website address above first.")
                post = con.execute("SELECT * FROM posts WHERE status='published' AND slug NOT LIKE 'sample-%' "
                                   "ORDER BY published_at DESC, id DESC LIMIT 1").fetchone() \
                    or con.execute("SELECT * FROM posts WHERE status='published' ORDER BY published_at DESC LIMIT 1").fetchone()
                if not post:
                    raise ValueError("Publish a post first; the test email shows your newest post.")
                if mailer.api_key():
                    mailer.send_one(post, CATEGORIES, base, to, app.secret_key, get_setting(con, "contact_email") or None,
                                    get_setting(con, "email_style", "rich"))
                else:
                    subject, body, text, unsub = mailer.build(post, CATEGORIES, base, to, app.secret_key,
                                                              get_setting(con, "email_style", "rich"))
                    emailcenter.send_site_mail(con, to, subject, text, body,
                                               get_setting(con, "contact_email") or None, unsub)
                flash(f"Test email sent to {to}. Check the inbox and the spam folder.")
            elif what == "password":
                if not check_password_hash(get_setting(con, "password"), request.form.get("old", "")):
                    raise ValueError("The current password is wrong.")
                if len(request.form.get("new", "")) < 8:
                    raise ValueError("Use at least 8 characters.")
                set_setting(con, "password", generate_password_hash(request.form["new"]))
                flash("Password changed.")
            con.commit()
        except (ValueError, zernio.ZernioError, mailer.MailError) as e:
            flash(str(e))
        except OSError as e:  # requests errors are OSError subclasses
            flash(f"Could not reach Zernio: {e}")
        return redirect(url_for("settings"))
    keys = [{"id": r["id"], "label": r["label"], "tail": r["api_key"][-4:],
             "accounts": json.loads(r["accounts"]), "disabled": json.loads(r["disabled"])}
            for r in con.execute("SELECT * FROM api_keys ORDER BY id")]
    return render_template("settings.html", jobs_only=jobs_accounts(con), keys=keys, unsupported=zernio.UNSUPPORTED, levels=TIKTOK_LEVELS,
                           public_url=get_setting(con, "public_url"),
                           contact_email=get_setting(con, "contact_email"),
                           email_on_publish=get_setting(con, "email_on_publish", "1") == "1",
                           email_style=get_setting(con, "email_style", "rich"),
                           mail_ready=mail_ready(con), mail_from=mailer.sender(),
                           tiktok_privacy=get_setting(con, "tiktok_privacy"),
                           pinterest_board_id=get_setting(con, "pinterest_board_id"),
                           socials=[(k, l, get_setting(con, "social_" + k) or SOCIAL_DEFAULTS[k]) for k, l, _, _ in SOCIALS],
                           subscribers=con.execute("SELECT * FROM subscribers ORDER BY created_at DESC").fetchall())


@app.errorhandler(413)
def too_big(_):
    return jsonify(error="The images are too large. Use smaller pictures."), 413


@app.errorhandler(404)
def not_found(_):
    html = ('<p>Sorry, this page does not exist or has moved. Try one of these instead:</p><ul>'
            '<li><a href="/scholarships">Scholarships by country</a></li>'
            '<li><a href="/deadline-soon">Deadlines closing soon</a></li>'
            '<li><a href="/guides">Guides for students</a></li>'
            '<li><a href="/">Latest articles</a></li></ul>'
            '<form action="/" method="get"><input type="search" name="q" placeholder="Search opportunities" '
            'aria-label="Search opportunities"> <button class="btn">Search</button></form>')
    return render_template("page.html", title="Page not found", html=Markup(html), og_title="Page not found"), 404


import designer  # noqa: E402  (thumbnail + social post designer; adds its own routes)
designer.init(sys.modules[__name__])
import library  # noqa: E402  (image library for Gemini posts; adds its own routes)
library.init(sys.modules[__name__])
import connector  # noqa: E402  (Gemini / MCP connector; adds its own routes)
connector.init(sys.modules[__name__])
import analytics  # noqa: E402  (visitor statistics + admin Analytics page; adds its own routes)
analytics.init(sys.modules[__name__])
import socialcomments  # noqa: E402  (AI replies to social comments; adds its own admin page)
socialcomments.init(sys.modules[__name__])
import storage  # noqa: E402  (database usage page; adds its own admin page)
storage.init(sys.modules[__name__])
import video  # noqa: E402  (reel-style video: image + sound; adds its own admin page)
video.init(sys.modules[__name__])
import social_insights  # noqa: E402  (platform insights from Zernio; adds the admin Social insights page)
social_insights.init(sys.modules[__name__])
import emailcenter  # noqa: E402  (Admin > Email: mailbox settings, inbox, compose, bulk campaigns)
emailcenter.init(sys.modules[__name__])
import google_dashboard  # noqa: E402  (Admin > Google: GA4 + Search Console via official APIs)
google_dashboard.init(sys.modules[__name__])


if os.environ.get("RUN_SCHEDULER", "").strip().lower() in ("1", "true", "yes", "on") and not ON_VERCEL:
    start_scheduler()  # own server: the app runs the post queue itself (no cron needed); the DB lock prevents doubles

if __name__ == "__main__":
    if not os.environ.get("RUN_SCHEDULER"):
        start_scheduler()
    port = int(os.environ.get("PORT", 5000))
    host = os.environ.get("HOST", "127.0.0.1")
    print(f"\n  ScholarHunt is running: http://localhost:{port}\n  Admin: http://localhost:{port}/admin\n")
    app.run(host=host, port=port, threaded=True)
