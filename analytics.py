"""Visitor analytics: who visits ScholarHunt, from where, on what device, and what they do.

No cookies and no JavaScript tracker. Every public page view is recorded on the server in the `visits`
table, together with a few clicks ("Apply Now", "Official Website") sent by a tiny script on article pages.

Privacy by design (GDPR):
- the IP address is never stored: only a one-way keyed hash of IP + browser, which lets the dashboard count
  unique and returning visitors but cannot be turned back into an address;
- the country comes from headers added by Vercel / Cloudflare when present, otherwise from a small offline
  database (geoip2fast) that is queried on the server: no third-party service ever sees the address;
- your own visits (logged in as admin), bots and visitors who send Do Not Track / Global Privacy Control
  are not counted;
- rows are deleted automatically after KEEP_DAYS days.
"""
import hashlib
import hmac
import math
import re
from datetime import datetime, timedelta
from urllib.parse import unquote, urlparse

from flask import flash, redirect, render_template, request, session, url_for

A = None  # the app module, set by init()
KEEP_DAYS = 90
RANGES = {"1": "Today", "7": "7 days", "30": "30 days", "90": "90 days"}
TRACKED = {"home", "category", "article", "page", "subscribe"}  # public pages that count as a visit
CLICKS = {"apply": "Apply Now", "official": "Official Website"}

BOT = re.compile(r"bot|crawl|spider|slurp|facebookexternalhit|facebot|preview|monitor|uptime|headless|lighthouse|"
                 r"pingdom|python-requests|python-urllib|aiohttp|curl/|wget|httpclient|okhttp|go-http|java/|scrapy|"
                 r"axios|node-fetch|postman|vercel|whatsapp/|telegram|discord|embedly|feedfetcher|validator", re.I)

COUNTRIES = dict(p.split(":", 1) for p in (
    "AF:Afghanistan|AL:Albania|DZ:Algeria|AD:Andorra|AO:Angola|AR:Argentina|AM:Armenia|AU:Australia|AT:Austria|"
    "AZ:Azerbaijan|BH:Bahrain|BD:Bangladesh|BY:Belarus|BE:Belgium|BJ:Benin|BT:Bhutan|BO:Bolivia|"
    "BA:Bosnia and Herzegovina|BW:Botswana|BR:Brazil|BN:Brunei|BG:Bulgaria|BF:Burkina Faso|BI:Burundi|"
    "KH:Cambodia|CM:Cameroon|CA:Canada|TD:Chad|CL:Chile|CN:China|CO:Colombia|CD:DR Congo|CG:Congo|CR:Costa Rica|"
    "CI:Côte d'Ivoire|HR:Croatia|CU:Cuba|CY:Cyprus|CZ:Czechia|DK:Denmark|DO:Dominican Republic|EC:Ecuador|"
    "EG:Egypt|SV:El Salvador|ER:Eritrea|EE:Estonia|SZ:Eswatini|ET:Ethiopia|FJ:Fiji|FI:Finland|FR:France|"
    "GA:Gabon|GM:Gambia|GE:Georgia|DE:Germany|GH:Ghana|GR:Greece|GT:Guatemala|GN:Guinea|HT:Haiti|HN:Honduras|"
    "HK:Hong Kong|HU:Hungary|IS:Iceland|IN:India|ID:Indonesia|IR:Iran|IQ:Iraq|IE:Ireland|IL:Israel|IT:Italy|"
    "JM:Jamaica|JP:Japan|JO:Jordan|KZ:Kazakhstan|KE:Kenya|XK:Kosovo|KW:Kuwait|KG:Kyrgyzstan|LA:Laos|LV:Latvia|"
    "LB:Lebanon|LS:Lesotho|LR:Liberia|LY:Libya|LT:Lithuania|LU:Luxembourg|MG:Madagascar|MW:Malawi|MY:Malaysia|"
    "MV:Maldives|ML:Mali|MT:Malta|MR:Mauritania|MU:Mauritius|MX:Mexico|MD:Moldova|MN:Mongolia|ME:Montenegro|"
    "MA:Morocco|MZ:Mozambique|MM:Myanmar|NA:Namibia|NP:Nepal|NL:Netherlands|NZ:New Zealand|NI:Nicaragua|"
    "NE:Niger|NG:Nigeria|MK:North Macedonia|NO:Norway|OM:Oman|PK:Pakistan|PS:Palestine|PA:Panama|"
    "PG:Papua New Guinea|PY:Paraguay|PE:Peru|PH:Philippines|PL:Poland|PT:Portugal|QA:Qatar|RO:Romania|"
    "RU:Russia|RW:Rwanda|SA:Saudi Arabia|SN:Senegal|RS:Serbia|SL:Sierra Leone|SG:Singapore|SK:Slovakia|"
    "SI:Slovenia|SO:Somalia|ZA:South Africa|KR:South Korea|SS:South Sudan|ES:Spain|LK:Sri Lanka|SD:Sudan|"
    "SE:Sweden|CH:Switzerland|SY:Syria|TW:Taiwan|TJ:Tajikistan|TZ:Tanzania|TH:Thailand|TG:Togo|"
    "TT:Trinidad and Tobago|TN:Tunisia|TR:Türkiye|TM:Turkmenistan|UG:Uganda|UA:Ukraine|AE:United Arab Emirates|"
    "GB:United Kingdom|US:United States|UY:Uruguay|UZ:Uzbekistan|VE:Venezuela|VN:Vietnam|YE:Yemen|ZM:Zambia|"
    "ZW:Zimbabwe").split("|"))

LANGUAGES = {"en": "English", "de": "German", "ur": "Urdu", "ar": "Arabic", "fr": "French", "es": "Spanish",
             "pt": "Portuguese", "tr": "Turkish", "hi": "Hindi", "bn": "Bengali", "fa": "Persian", "ru": "Russian",
             "zh": "Chinese", "id": "Indonesian", "it": "Italian", "nl": "Dutch", "pl": "Polish", "ja": "Japanese",
             "ko": "Korean", "ps": "Pashto", "sw": "Swahili", "uk": "Ukrainian", "vi": "Vietnamese", "th": "Thai"}

HOSTS = [  # (pattern for the referrer host, label); the first match wins
    (r"(^|\.)gemini\.google\.com$", "Gemini"), (r"(^|\.)google\.", "Google"), (r"(^|\.)bing\.com$", "Bing"),
    (r"(^|\.)duckduckgo\.com$", "DuckDuckGo"), (r"(^|\.)yahoo\.", "Yahoo"), (r"(^|\.)ecosia\.org$", "Ecosia"),
    (r"(^|\.)yandex\.", "Yandex"), (r"(^|\.)baidu\.com$", "Baidu"),
    (r"(^|\.)(facebook\.com|fb\.com|fb\.me|messenger\.com)$", "Facebook"), (r"(^|\.)instagram\.com$", "Instagram"),
    (r"(^|\.)(t\.co|twitter\.com|x\.com)$", "X (Twitter)"), (r"(^|\.)(youtube\.com|youtu\.be)$", "YouTube"),
    (r"(^|\.)tiktok\.com$", "TikTok"), (r"(^|\.)(linkedin\.com|lnkd\.in)$", "LinkedIn"),
    (r"(^|\.)(whatsapp\.com|wa\.me)$", "WhatsApp"), (r"(^|\.)pinterest\.", "Pinterest"),
    (r"(^|\.)reddit\.com$", "Reddit"), (r"(^|\.)(t\.me|telegram\.org|telegram\.me)$", "Telegram"),
    (r"(^|\.)snapchat\.com$", "Snapchat"), (r"(^|\.)threads\.(net|com)$", "Threads"),
    (r"(^|\.)(chatgpt\.com|openai\.com)$", "ChatGPT"), (r"(^|\.)perplexity\.ai$", "Perplexity"),
]
SOURCE_LABELS = {"Direct": "Direct / App clicks (WhatsApp, Telegram)"}  # display name only; stored value stays "Direct"
SOURCE_COLORS = {"Direct": "#64748b", "Google": "#ea4335", "Facebook": "#1877f2", "Instagram": "#e1306c",
                 "LinkedIn": "#0a66c2", "X (Twitter)": "#111827", "Threads": "#111827", "WhatsApp": "#25d366",
                 "Telegram": "#229ed9", "YouTube": "#ff0000", "TikTok": "#111827", "Bing": "#0c8484",
                 "Gemini": "#8b5cf6", "ChatGPT": "#10a37f", "Reddit": "#ff4500", "Pinterest": "#e60023",
                 "DuckDuckGo": "#de5833", "Gmail": "#d93025", "Yahoo": "#6001d2"}
ANDROID_APPS = {"com.google.android.gm": "Gmail", "com.google.android.googlequicksearchbox": "Google",
                "com.facebook.katana": "Facebook", "com.instagram.android": "Instagram", "com.whatsapp": "WhatsApp",
                "org.telegram.messenger": "Telegram", "com.twitter.android": "X (Twitter)",
                "com.linkedin.android": "LinkedIn", "com.zhiliaoapp.musically": "TikTok"}
IN_APP = [(r"FBAN|FBAV|FB_IAB", "Facebook"), (r"Instagram", "Instagram"), (r"TikTok|musical_ly|Bytedance", "TikTok"),
          (r"Snapchat", "Snapchat"), (r"LinkedInApp", "LinkedIn"), (r"Twitter", "X (Twitter)")]


# ------------------------------------------------------------------ reading the request

def parse_ua(ua):
    """(device, operating system, browser) from a User-Agent string; the browser says '... app' for in-app browsers."""
    if re.search(r"iPad|Tablet|PlayBook|Silk", ua) or ("Android" in ua and "Mobile" not in ua):
        device = "Tablet"
    elif re.search(r"Mobi|iPhone|iPod|Android", ua):
        device = "Mobile"
    else:
        device = "Desktop"
    if re.search(r"iPhone|iPad|iPod", ua):
        system = "iOS"
    elif "Android" in ua:
        system = "Android"
    elif "Windows" in ua:
        system = "Windows"
    elif "CrOS" in ua:
        system = "ChromeOS"
    elif re.search(r"Macintosh|Mac OS X", ua):
        system = "macOS"
    elif "Linux" in ua:
        system = "Linux"
    else:
        system = "Other"
    browser = next((f"{name} app" for pat, name in IN_APP if re.search(pat, ua)), "")
    if not browser:
        for pat, name in ((r"Edg(e|A|iOS)?/", "Edge"), (r"OPR/|Opera", "Opera"), (r"SamsungBrowser", "Samsung Internet"),
                          (r"Firefox/|FxiOS", "Firefox"), (r"Chrome/|CriOS", "Chrome"), (r"Safari/", "Safari")):
            if re.search(pat, ua):
                browser = name
                break
        else:
            browser = "Other"
    return device, system, browser


def classify_host(host):
    host = host.lower().removeprefix("www.")
    for pattern, label in HOSTS:
        if re.search(pattern, host):
            return label
    return None


def own_host(host):
    """True when the host is this very website (with or without www., on any port)."""
    host = (host or "").lower().removeprefix("www.")
    mine = {(request.host or "").split(":")[0].lower().removeprefix("www.")}
    public = urlparse(getattr(A, "PUBLIC_URL", "") or "").hostname
    if public:
        mine.add(public.lower().removeprefix("www."))
    return bool(host) and host in mine


def traffic_source(ua, browser):
    """Where the visitor came from: '' for a click inside the website, otherwise Google, Facebook, Direct ..."""
    utm = request.args.get("utm_source", "").strip().lower()[:40]
    if utm:
        return classify_host(utm if "." in utm else utm + ".com") or utm.capitalize()
    ref = urlparse(request.referrer or "")
    if ref.scheme == "android-app":
        return ANDROID_APPS.get(ref.netloc, "App")
    if ref.netloc:
        if own_host(ref.hostname or ""):
            return ""
        return classify_host(ref.hostname or "") or (ref.hostname or "Other").removeprefix("www.")[:60]
    return browser[:-4] if browser.endswith(" app") else "Direct"  # in-app browsers often hide the referrer


def visitor_id(ua):
    """Keyed one-way hash of IP + browser. The address itself is never stored."""
    ip = request.remote_addr or ""
    return hmac.new(A.app.secret_key.encode(), f"{ip}|{ua}".encode(), hashlib.sha256).hexdigest()[:20]


def skip_request(ua):
    return bool(session.get("admin") or request.headers.get("DNT") == "1" or request.headers.get("Sec-GPC") == "1"
                or not ua or BOT.search(ua))


_GEO = None  # the offline country database, loaded on first use (False = not available)


def geo_country(ip):
    """Two-letter country code for an IP address from the offline geoip2fast database, or ''."""
    global _GEO
    if _GEO is None:
        try:
            from geoip2fast import GeoIP2Fast
            _GEO = GeoIP2Fast(verbose=False)
        except Exception:
            _GEO = False
    if not _GEO or not ip:
        return ""
    try:
        code = (_GEO.lookup(ip).country_code or "").upper()
    except Exception:
        return ""
    return code if re.fullmatch(r"[A-Z]{2}", code) and code not in ("XX", "T1") else ""


def place():
    """(country code, city): from the headers the host adds (Vercel, Cloudflare), else from the offline database."""
    h = request.headers
    country = (h.get("x-vercel-ip-country") or h.get("cf-ipcountry") or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", country) or country in ("XX", "T1"):
        country = geo_country(request.remote_addr or "")
    return country, unquote(h.get("x-vercel-ip-city", ""))[:60]


def language():
    tag = request.headers.get("Accept-Language", "").split(",")[0].split(";")[0].strip().lower()
    code = tag.split("-")[0][:3]
    return code if re.fullmatch(r"[a-z]{2,3}", code) else ""


def record(kind, path):
    ua = request.headers.get("User-Agent", "")
    device, system, browser = parse_ua(ua)
    now = A.now_utc()
    country, city = place()
    con = A.db()
    con.execute("INSERT INTO visits(ts, day, vid, kind, path, country, city, device, os, browser, lang, source) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (now.isoformat(), now.astimezone(A.BERLIN).date().isoformat(), visitor_id(ua), kind, path[:300],
                 country, city, device, system, browser, language(),
                 traffic_source(ua, browser) if kind == "view" else ""))
    con.commit()


def purge(con):
    """Delete rows older than KEEP_DAYS days."""
    oldest = (datetime.now(A.BERLIN).date() - timedelta(days=KEEP_DAYS)).isoformat()
    con.execute("DELETE FROM visits WHERE day < ?", (oldest,))
    con.commit()


# ------------------------------------------------------------------ the report

def page_label(path, titles):
    if path == "/":
        return "Home page"
    if path.startswith("/post/"):
        return titles.get(path[6:]) or path
    if path.startswith("/category/"):
        return A.CATEGORIES.get(path[10:], path)
    if path.startswith("/page/"):
        return (A.PAGES.get(path[6:]) or (path[6:].replace("-", " ").title(),))[0]
    return {"/subscribe": "Subscribe"}.get(path, path)


def share_list(rows, total, names=None, chips=False):
    out = []
    for r in rows:
        code = r["label"] or ""
        label = (names or {}).get(code, code) if code else "Unknown"
        out.append({"label": label, "code": code if chips and code else "", "n": r["n"],
                    "pct": round(100 * r["n"] / total) if total else 0, "muted": not code})
    return out


def delta(now, before):
    """Change against the previous period as {'pct', 'dir'}, or None when there is nothing to compare with."""
    if not before:
        return None
    pct = round(100 * (now - before) / before)
    return {"pct": abs(pct), "dir": "up" if pct > 0 else "down" if pct < 0 else "flat"}


def build_chart(series, top_pv):
    """Geometry for the daily SVG chart (columns for page views and visitors, grid lines, axis labels)."""
    width, height, left, right, upper, lower = 760, 250, 40, 8, 12, 26
    pw, ph = width - left - right, height - upper - lower
    raw = max(top_pv, 4) / 4
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    top = int(math.ceil(step * 4))
    n = len(series)
    slot = pw / n
    bar = min(slot * 0.72, 46)
    cols = []
    for i, s in enumerate(series):
        h_pv, h_v = ph * s["pv"] / top, ph * s["v"] / top
        cols.append({"day": s["day"], "v": s["v"], "pv": s["pv"], "x": round(left + i * slot + (slot - bar) / 2, 2),
                     "w": round(bar, 2), "y_pv": round(upper + ph - h_pv, 2), "h_pv": round(h_pv, 2),
                     "y_v": round(upper + ph - h_v, 2), "h_v": round(h_v, 2),
                     "hit_x": round(left + i * slot, 2), "hit_w": round(slot, 2)})
    ticks = [{"y": round(upper + ph - ph * i / 4, 2), "label": f"{top * i // 4:,}"} for i in range(5)]
    picks = list(range(n)) if n <= 8 else sorted({0, n - 1} | {round((n - 1) * k / 4) for k in (1, 2, 3)})
    if n > 12:  # a long range: fewer labels so they never overlap on a phone
        picks = sorted({0, n - 1, (n - 1) // 2})
    labels = [{"x": round(left + (i + 0.5) * slot, 2), "text": datetime.fromisoformat(series[i]["day"]).strftime("%d %b"),
               "anchor": "start" if i == 0 and n > 1 else "end" if i == n - 1 and n > 1 else "middle"} for i in picks]
    return {"w": width, "h": height, "left": left, "right": width - right, "base": upper + ph, "cols": cols,
            "ticks": ticks, "labels": labels, "wide": n > 40}


def report(con, days):
    today = datetime.now(A.BERLIN).date()
    start = (today - timedelta(days=days - 1)).isoformat()
    q = lambda sql, *args: con.execute(sql, args).fetchall()  # noqa: E731
    one = lambda sql, *args: con.execute(sql, args).fetchone()["n"]  # noqa: E731

    visitors = one("SELECT COUNT(DISTINCT vid) AS n FROM visits WHERE kind='view' AND day>=?", start)
    views = one("SELECT COUNT(*) AS n FROM visits WHERE kind='view' AND day>=?", start)
    returning = one("SELECT COUNT(*) AS n FROM (SELECT v.vid FROM visits v WHERE v.kind='view' AND v.day>=? "
                    "GROUP BY v.vid HAVING COUNT(DISTINCT v.day)>1 OR EXISTS("
                    "SELECT 1 FROM visits o WHERE o.vid=v.vid AND o.kind='view' AND o.day<?)) AS r", start, start)
    clicks = {k: one("SELECT COUNT(*) AS n FROM visits WHERE kind=? AND day>=?", k, start) for k in CLICKS}
    article_views = one("SELECT COUNT(*) AS n FROM visits WHERE kind='view' AND day>=? AND path LIKE '/post/%'", start)
    since = (A.now_utc() - timedelta(minutes=30)).isoformat()
    active_now = one("SELECT COUNT(DISTINCT vid) AS n FROM visits WHERE kind='view' AND ts>=?", since)

    daily = {r["day"]: r for r in q("SELECT day, COUNT(DISTINCT vid) AS v, COUNT(*) AS pv FROM visits "
                                    "WHERE kind='view' AND day>=? GROUP BY day", start)}
    series = []
    for i in range(days):
        d = (today - timedelta(days=days - 1 - i)).isoformat()
        r = daily.get(d)
        series.append({"day": d, "v": r["v"] if r else 0, "pv": r["pv"] if r else 0})
    top_pv = max([s["pv"] for s in series] + [1])
    chart = build_chart(series, top_pv)

    prev_start = (today - timedelta(days=2 * days - 1)).isoformat()
    prev_visitors = one("SELECT COUNT(DISTINCT vid) AS n FROM visits WHERE kind='view' AND day>=? AND day<?",
                        prev_start, start)
    prev_views = one("SELECT COUNT(*) AS n FROM visits WHERE kind='view' AND day>=? AND day<?", prev_start, start)

    def top(col, limit=8):
        assert col in ("country", "device", "os", "browser", "lang", "city")
        rows = q(f"SELECT {col} AS label, COUNT(DISTINCT vid) AS n FROM visits WHERE kind='view' AND day>=? "
                 f"GROUP BY {col} ORDER BY n DESC, {col} LIMIT {limit}", start)
        return rows

    sources = q("SELECT source AS label, COUNT(*) AS n FROM visits WHERE kind='view' AND day>=? AND source<>'' "
                "GROUP BY source ORDER BY n DESC, source LIMIT 8", start)
    entry_total = sum(r["n"] for r in sources) or 1
    entry_all = one("SELECT COUNT(*) AS n FROM visits WHERE kind='view' AND day>=? AND source<>''", start) or 1

    pages = q("SELECT path, COUNT(*) AS views, COUNT(DISTINCT vid) AS people FROM visits WHERE kind='view' AND day>=? "
              "GROUP BY path ORDER BY views DESC, path LIMIT 15", start)
    click_rows = q("SELECT path, kind, COUNT(*) AS n FROM visits WHERE kind IN ('apply','official') AND day>=? "
                   "GROUP BY path, kind", start)
    page_clicks = {}
    for r in click_rows:
        page_clicks.setdefault(r["path"], {})[r["kind"]] = r["n"]
    best_clicked = sorted(({"path": p, **c} for p, c in page_clicks.items()),
                          key=lambda x: (-(x.get("apply", 0) + x.get("official", 0)), x["path"]))[:8]

    interest = {}
    for r in q("SELECT p.category AS cat, COUNT(*) AS n FROM visits v JOIN posts p ON v.path = '/post/' || p.slug "
               "WHERE v.kind='view' AND v.day>=? GROUP BY p.category", start):
        interest[r["cat"]] = interest.get(r["cat"], 0) + r["n"]
    for r in q("SELECT path, COUNT(*) AS n FROM visits WHERE kind='view' AND day>=? AND path LIKE '/category/%' "
               "GROUP BY path", start):
        interest[r["path"][10:]] = interest.get(r["path"][10:], 0) + r["n"]
    interest = sorted(((A.CATEGORIES[k], v) for k, v in interest.items() if k in A.CATEGORIES), key=lambda x: -x[1])
    interest_total = sum(v for _, v in interest) or 1

    recent = q("SELECT ts, kind, path, country, city, device, os, browser, source FROM visits "
               "ORDER BY id DESC LIMIT 30")
    slugs = {p[6:] for p in [r["path"] for r in pages] + [r["path"] for r in recent] + [b["path"] for b in best_clicked]
             if p.startswith("/post/")}
    titles = {}
    if slugs:
        titles = {r["slug"]: r["title"] for r in q(
            f"SELECT slug, title FROM posts WHERE slug IN ({','.join('?' * len(slugs))})", *slugs)}

    return {
        "visitors": visitors, "views": views, "returning": returning,
        "returning_pct": round(100 * returning / visitors) if visitors else 0,
        "apply": clicks["apply"], "official": clicks["official"], "active_now": active_now,
        "apply_rate": round(100 * clicks["apply"] / article_views, 1) if article_views else 0,
        "per_visitor": round(views / visitors, 1) if visitors else 0,
        "series": series, "first_day": series[0]["day"], "last_day": series[-1]["day"], "top_pv": top_pv,
        "chart": chart, "visitors_delta": delta(visitors, prev_visitors), "views_delta": delta(views, prev_views),
        "vs_label": "yesterday" if days == 1 else f"prev. {days} days",
        "countries": share_list(top("country", 10), visitors, COUNTRIES, chips=True),
        "cities": [{"label": f"{r['label']}", "n": r["n"]} for r in top("city", 8) if r["label"]],
        "sources": [{"label": SOURCE_LABELS.get(r["label"], r["label"]), "n": r["n"], "pct": round(100 * r["n"] / entry_all),
                     "color": SOURCE_COLORS.get(r["label"], "#0b2457")} for r in sources],
        "devices": share_list(top("device"), visitors), "systems": share_list(top("os"), visitors),
        "browsers": share_list(top("browser"), visitors), "languages": share_list(top("lang", 6), visitors, LANGUAGES),
        "pages": [{"label": page_label(r["path"], titles), "path": r["path"], "views": r["views"], "people": r["people"],
                   "apply": page_clicks.get(r["path"], {}).get("apply", 0),
                   "official": page_clicks.get(r["path"], {}).get("official", 0)} for r in pages],
        "best_clicked": [{"label": page_label(b["path"], titles), "path": b["path"], "apply": b.get("apply", 0),
                          "official": b.get("official", 0)} for b in best_clicked],
        "interest": [{"label": k, "n": v, "pct": round(100 * v / interest_total)} for k, v in interest],
        "recent": [{"when": datetime.fromisoformat(r["ts"]).astimezone(A.BERLIN).strftime("%d %b %H:%M"),
                    "action": f"Clicked {CLICKS[r['kind']]}" if r["kind"] in CLICKS else "Viewed",
                    "page": page_label(r["path"], titles), "path": r["path"],
                    "place": ", ".join(x for x in (r["city"], COUNTRIES.get(r["country"], r["country"])) if x) or "Unknown",
                    "tech": f"{r['device']} · {r['os']} · {r['browser']}", "source": SOURCE_LABELS.get(r["source"], r["source"]),
                    "kind": r["kind"], "color": SOURCE_COLORS.get(r["source"], "#0b2457")} for r in recent],
        "total_rows": one("SELECT COUNT(*) AS n FROM visits"),
        "geo_known": one("SELECT COUNT(*) AS n FROM visits WHERE kind='view' AND day>=? AND country<>''", start),
    }


# ------------------------------------------------------------------ wiring

def init(app_module):
    global A
    A = app_module
    app = A.app

    @app.after_request
    def track_view(resp):
        """Count a public page view. Never breaks or slows the page when anything goes wrong."""
        try:
            if (request.method == "GET" and resp.status_code == 200 and request.endpoint in TRACKED
                    and not request.args.get("partial") and not skip_request(request.headers.get("User-Agent", ""))):
                record("view", request.path)
        except Exception:
            app.logger.exception("Could not record the visit")
            try:
                A.db().rollback()
            except Exception:
                pass
        return resp

    @app.get("/t/click", endpoint="track_click_gone")
    def track_click_gone():
        """Beacon endpoint is POST-only; tell crawlers the GET URL is gone/noindex."""
        return "", 410

    @app.post("/t/click", endpoint="track_click")
    def track_click():
        """Beacon from the Apply Now / Official Website buttons on an article."""
        kind = request.form.get("k", "")
        path = unquote(request.form.get("p", ""))[:300]
        try:
            if (kind in CLICKS and path.startswith("/post/") and not skip_request(request.headers.get("User-Agent", ""))
                    and A.db().execute("SELECT 1 FROM posts WHERE slug=? AND status='published'", (path[6:],)).fetchone()):
                record(kind, path)
        except Exception:
            app.logger.exception("Could not record the click")
            try:
                A.db().rollback()
            except Exception:
                pass
        return "", 204

    @app.get("/admin/analytics", endpoint="analytics_page")
    @A.admin_required
    def analytics_page():
        rng = request.args.get("range", "7")
        rng = rng if rng in RANGES else "7"
        con = A.db()
        try:
            purge(con)
        except Exception:
            con.rollback()
        return render_template("analytics.html", rng=rng, ranges=RANGES, keep_days=KEEP_DAYS, **report(con, int(rng)))

    @app.post("/admin/analytics/clear", endpoint="analytics_clear")
    @A.admin_required
    def analytics_clear():
        A.db().execute("DELETE FROM visits")
        A.db().commit()
        flash("All visitor statistics were deleted.")
        return redirect(url_for("analytics_page"))
