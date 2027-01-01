"""Gemini connector for ScholarHunt (MCP server + plain JSON tool API).

Lets an AI assistant such as Gemini work like the admin: read every post (to avoid repeats), write posts,
make images, queue or publish them and change the number of posts per day.

Endpoints
  POST /mcp                      MCP (Streamable HTTP, JSON-RPC). Add this URL in Gemini > Connected apps.
  GET  /api/tools                same tools as plain JSON, for scripts and the Gemini API
  POST /api/tools/<name>
  /oauth/*, /.well-known/*       sign-in flow the Gemini app uses (OAuth 2.1 with PKCE)
  /admin/connector               admin page: create the key, revoke sessions, Gemini image key

Sign-in: either the connector key (Authorization: Bearer shc_...) or an OAuth token made from it.
Tokens are signed with the site secret, so nothing but the key hash is stored.
"""
import base64
from datetime import datetime, timedelta
import difflib
import hashlib
import hmac
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import textwrap
import threading
import time
from html import escape
from urllib.parse import urlencode, urlparse

import requests
from flask import abort, jsonify, make_response, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

import designer as D
import library as L

A = None  # the app module, set by init()
PROTOCOL = "2025-03-26"
ACCESS_SECONDS = 3600 * 8
REFRESH_SECONDS = 3600 * 24 * 90
STATIC_CLIENT = "scholarhunt-gemini"  # for apps that ask for a client id and secret instead of registering


class ToolError(Exception):
    """A problem the AI should see and fix (bad input, duplicate, missing key ...)."""


# ------------------------------------------------------------------ signed tokens

def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _key():
    return hmac.new(A.app.secret_key.encode(), b"scholarhunt-connector", hashlib.sha256).digest()


def _generation(con):
    return A.get_setting(con, "connector_gen") or "0"


def sign(kind, ttl, **data):
    payload = {"t": kind, "exp": int(time.time()) + ttl, "gen": _generation(A.db()), **data}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    return body + "." + _b64(hmac.new(_key(), body.encode(), hashlib.sha256).digest())


def verify(token, kind):
    try:
        body, sig = token.split(".")
        good = _b64(hmac.new(_key(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        payload = json.loads(_unb64(body))
    except Exception:
        return None
    if payload.get("t") != kind or payload.get("exp", 0) < time.time() or payload.get("gen") != _generation(A.db()):
        return None
    return payload


def key_hash(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def authorized():
    header = request.headers.get("Authorization", "")
    if not header.lower().startswith("bearer "):
        return False
    token = header[7:].strip()
    stored = A.get_setting(A.db(), "connector_key_hash")
    if stored and hmac.compare_digest(key_hash(token), stored):
        return True
    return verify(token, "access") is not None


def base_url():
    """Public address of the site.

    PUBLIC_URL (env) wins, then the saved Admin public_url (so the pull-inbox
    cron worker, which has no Flask request, can build links), then what the
    proxy told us (needs BEHIND_PROXY=1).
    """
    if A.PUBLIC_URL:
        return A.PUBLIC_URL
    try:
        saved = A.get_setting(A.db(), "public_url").rstrip("/")
        if saved:
            return saved
    except Exception:
        pass
    try:
        return request.url_root.rstrip("/")
    except Exception:
        return "https://scholarhunt.site"


def unauthorized():
    resp = jsonify(error="unauthorized", message="Missing or invalid connector key or token.")
    resp.status_code = 401
    resp.headers["WWW-Authenticate"] = (f'Bearer realm="ScholarHunt", '
                                        f'resource_metadata="{base_url()}/.well-known/oauth-protected-resource"')
    return resp


# ------------------------------------------------------------------ helpers for tools

def label_to_slug(value):
    v = (value or "").strip().lower()
    for slug, name in A.CATEGORIES.items():
        if v in (slug, name.lower(), slug.replace("-", " ")):
            return slug
    raise ToolError("Unknown category. Use one of: " + ", ".join(f"{s} ({n})" for s, n in A.CATEGORIES.items()))


def as_html(text):
    """Accept HTML or plain text (blank line = new paragraph)."""
    text = (text or "").strip()
    if "<" in text and ">" in text:
        return text
    return "".join(f"<p>{escape(p.strip()).replace(chr(10), '<br>')}</p>" for p in re.split(r"\n\s*\n", text) if p.strip())


def clean_url(value, label):
    value = (value or "").strip()
    if value and not re.match(r"^https?://[^\s]+$", value, re.I):
        raise ToolError(f"{label} must start with http:// or https://")
    return value[:500]


# Job boards and social networks: a job link must lead to the employer's own career page (or its hiring system).
JOB_BOARDS = ("linkedin.com", "lnkd.in", "indeed.com", "glassdoor.com", "ziprecruiter.com", "monster.com",
              "simplyhired.com", "careerbuilder.com", "dice.com", "talent.com", "jooble.org", "adzuna.com",
              "lensa.com", "snagajob.com", "wellfound.com", "joinhandshake.com", "google.com", "facebook.com",
              "craigslist.org", "jobrapido.com", "neuvoo.com", "getwork.com", "builtin.com")


def check_job_link(url, label):
    host = (urlparse(url).hostname or "").lower()
    board = next((d for d in JOB_BOARDS if host == d or host.endswith("." + d)), None)
    if board or re.search(r"(^|\.)indeed\.", host):
        raise ToolError(f"{label} points to {host}. Jobs must link to the employer's own career page, "
                        "not to LinkedIn, Indeed or another job board. Find the job on the company's website.")


def check_job_date(value):
    """The day the employer posted the job: today or yesterday (a date has no time, so 'last 24 hours' is by day)."""
    try:
        day = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00")).date()
    except ValueError:
        raise ToolError("job_posted_date is required for jobs: the date shown on the career page, as YYYY-MM-DD.")
    age = (A.now_utc().date() - day).days
    if not -1 <= age <= 1:
        raise ToolError(f"This job was posted on {day}. Only jobs posted within the last 24 hours are accepted.")


def post_url(slug):
    return f"{base_url()}/post/{slug}"


def brief(r):
    keys = r.keys()
    extra = {k: r[k] for k in ("deadline_date", "country", "degree_level", "funding_type") if k in keys and r[k]}
    return {"id": r["id"], "title": r["title"], "category": r["category"], "status": r["status"], **extra,
            "created_at": r["created_at"], "published_at": r["published_at"],
            ("url" if r["status"] == "published" else "url_after_publish"): post_url(r["slug"]),
            "official_url": r["official_url"], "apply_url": r["apply_url"]}


STOP = {"the", "of", "for", "in", "and", "to", "a", "an", "program", "programme", "programs", "scholarship",
        "scholarships", "fully", "funded", "fellowship", "fellowships", "applications", "application", "open",
        "apply", "now", "by", "at", "with", "on", "from", "is", "are"}


def _tokens(title):
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if w not in STOP}


def _norm_url(u):
    if not u:
        return ""
    p = urlparse(u.strip().lower())
    return (p.netloc.removeprefix("www.") + p.path.rstrip("/"))


def find_similar(con, title="", official_url="", apply_url="", exclude_id=None):
    """Existing posts that look like the same opportunity. 'duplicate' = almost certainly the same."""
    mine, out = _tokens(title), []
    urls = {_norm_url(official_url), _norm_url(apply_url)} - {""}
    for r in con.execute("SELECT id, title, slug, status, category, official_url, apply_url, created_at, published_at "
                         "FROM posts WHERE slug NOT LIKE 'sample-%'").fetchall():
        if r["id"] == exclude_id:
            continue
        theirs = _tokens(r["title"])
        jac = len(mine & theirs) / len(mine | theirs) if mine | theirs else 0
        seq = difflib.SequenceMatcher(None, " ".join(sorted(mine)), " ".join(sorted(theirs))).ratio() if mine else 0
        contain = len(mine & theirs) / min(len(mine), len(theirs)) if min(len(mine), len(theirs)) >= 3 else 0
        score = max(jac, seq, contain * 0.9)
        years_a, years_b = {t for t in mine if t.isdigit()}, {t for t in theirs if t.isdigit()}
        other_round = bool(years_a and years_b and years_a != years_b)  # 2026/27 and 2027/28 are different rounds
        same_url = bool(urls & ({_norm_url(r["official_url"]), _norm_url(r["apply_url"])} - {""}))
        if same_url or score >= 0.55:
            out.append({**brief(r), "similarity": round(score, 2), "same_link": same_url,
                        "duplicate": (same_url or score >= 0.8) and not other_round})
    return sorted(out, key=lambda x: (not x["duplicate"], -x["similarity"]))[:10]


# ------------------------------------------------------------------ images

def _private_host(host):
    try:
        for info in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return True
    except OSError:
        return True
    return False


def fetch_image(url):
    for _ in range(4):
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.hostname or _private_host(p.hostname):
            raise ToolError("That image address cannot be used (it must be a public http(s) link).")
        r = requests.get(url, timeout=15, stream=True, allow_redirects=False, headers={"User-Agent": "ScholarHuntBot/1.0"})
        if r.is_redirect and r.headers.get("Location"):
            url = requests.compat.urljoin(url, r.headers["Location"])
            continue
        if r.status_code != 200:
            raise ToolError(f"The image address answered with status {r.status_code}.")
        data = r.raw.read(6 * 1024 * 1024 + 1, decode_content=True)
        if len(data) > 6 * 1024 * 1024:
            raise ToolError("The image is larger than 6 MB.")
        return data
    raise ToolError("Too many redirects while fetching the image.")


def gemini_image(prompt, con):
    key = os.environ.get("GEMINI_API_KEY") or A.get_setting(con, "gemini_api_key")
    if not key:
        raise ToolError("AI image generation is not set up. Add a Gemini API key in Admin > Gemini connector, "
                        "or send a 'card' (text card made by the site), an 'image_url' or 'image_base64' instead.")
    model = os.environ.get("GEMINI_IMAGE_MODEL") or A.get_setting(con, "gemini_image_model") or "gemini-2.5-flash-image"
    try:
        r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                          headers={"x-goog-api-key": key, "Content-Type": "application/json"}, timeout=55,
                          json={"contents": [{"parts": [{"text": prompt}]}],
                                "generationConfig": {"responseModalities": ["IMAGE"]}})
    except requests.RequestException as e:
        raise ToolError(f"Could not reach the Gemini image service: {e}")
    if r.status_code != 200:
        raise ToolError(f"The Gemini image service refused the request ({r.status_code}): {r.text[:300]}")
    for cand in r.json().get("candidates", []):
        for part in cand.get("content", {}).get("parts", []):
            blob = part.get("inlineData") or part.get("inline_data")
            if blob and blob.get("data"):
                return base64.b64decode(blob["data"])
    raise ToolError("The Gemini image service returned no picture. Try a different prompt or use a 'card'.")


def site_name(con):
    host = urlparse(A.get_setting(con, "public_url") or "").netloc
    return ("www." + host.removeprefix("www.")) if host else D.SITE_ADDRESS


def _template_for(con, layout, card):
    """(theme, template id) for one kind of picture from card.thumb_template / social_template / template (a saved name)."""
    ref = card.get(f"{layout}_template")
    try:
        if not ref and card.get("template"):
            for lay in D.LAYOUTS:  # a general 'template' name is looked up in both kinds
                if D.find_template_or_none(con, lay, card["template"]):
                    ref = card["template"] if lay == layout else None
                    break
            else:
                raise D.DesignError(f"There is no saved template '{card['template']}'. See list_design_templates.")
        return D.template_theme(con, layout, ref)
    except D.DesignError as e:
        raise ToolError(str(e))


def card_design(con, card, title, base_json=""):
    """Draw the thumbnail and the social picture from a 'card'. Returns (thumb_name, social_name, design_json).
    When the post already has a design (base_json) only the fields in the card change."""
    base = D.unpack(base_json)
    spec = dict(base[0]) if base else {}
    for key, value in card.items():
        if value is not None and key not in ("image_url", "country_code"):
            spec[key] = value
    if card.get("heading") or card.get("title"):
        spec["title"] = card.get("heading") or card.get("title")
    spec["title"] = spec.get("title") or title
    if not spec.get("url"):
        spec["url"] = site_name(con)
    try:
        if card.get("image_url"):
            flat = A.flatten_image(io.BytesIO(fetch_image(card["image_url"])))
            spec["image"], spec["image_ar"] = D.store_picture(con, flat)
        elif card.get("country_code") or card.get("country"):
            try:
                spec["image"], spec["image_ar"] = D.flag_picture(con, card.get("country_code") or card.get("country"))
            except D.DesignError:
                if card.get("country_code"):
                    raise  # an explicit code that fails is reported; a plain country name just skips the flag
                spec["image"] = ""
        tt, ttpl = (base[1], base[3]) if base and not (card.get("thumb_template") or card.get("template")) else _template_for(con, D.THUMB, card)
        st, stpl = (base[2], base[4]) if base and not (card.get("social_template") or card.get("template")) else _template_for(con, D.SOCIAL, card)
        return D.make_post_images(con, spec, tt, st, ttpl, stpl)
    except D.DesignError as e:
        raise ToolError(str(e))
    except ValueError as e:
        raise ToolError(str(e))


def make_images(con, args, title="", base_design=""):
    """Returns (site_image_name, social_image_name, design_json) from card / image_prompt / image_url / image_base64."""
    def store(data):
        try:
            return A.store_image(con, io.BytesIO(data))
        except ValueError as e:
            raise ToolError(str(e))

    if args.get("image_base64"):
        raw = args["image_base64"].split(",", 1)[-1]
        try:
            data = base64.b64decode(raw, validate=False)
        except Exception:
            raise ToolError("image_base64 is not valid base64.")
        if len(data) > 4 * 1024 * 1024:
            raise ToolError("image_base64 is larger than 4 MB. Use image_url, card or image_prompt instead.")
        name = store(data)
        return name, store(data), ""
    if args.get("image_url"):
        data = fetch_image(args["image_url"])
        return store(data), store(data), ""
    if args.get("image_prompt"):
        data = gemini_image(args["image_prompt"], con)
        return store(data), store(data), ""
    card = args.get("card")
    if card is not None or args.get("_auto_card"):
        return card_design(con, card if isinstance(card, dict) else {}, title, base_design)
    return None, None, ""


IMAGE_PROPS = {
    "card": {"type": "object", "description": "BEST OPTION. The site designs BOTH pictures itself from your text, in the site's template: a wide "
             "website thumbnail (shown as sharp HTML, never blurry) and a portrait social media post. Text is always sharp and correctly spelled. "
             "Give everything you know: title; facts = 3-5 short rows for the thumbnail (Organisation, Degree Level Required, Host Country, Funding Type); "
             "deadline (e.g. '18 December 2026'); intro = 1-3 sentences for the social post; key_details = 4-6 rows for the social post "
             "(Provider, Funding, Open to All Nationalities, Degree Level ...); benefits = 3-5 short lines; fields = up to 10 study fields; "
             "country_code = two-letter code of the host country (au, gb, de, us ...) which adds that country's flag. "
             "FOR JOBS (category jobs) the card draws the NOW HIRING design instead: heading = job title, company, location, salary "
             "(e.g. 'SAR 10,000 - 18,000 / month' or 'Not disclosed'), job_type (Full-time, Internship, Remote ...), deadline, country (name, shown top right), "
             "country_code (flag). Optional key_details = extra rows. "
             "Example: {\"heading\":\"University of Sydney RTP Scholarship 2027\",\"facts\":[{\"label\":\"Organisation\",\"value\":\"University of Sydney\"},"
             "{\"label\":\"Degree Level Required\",\"value\":\"Master by Research and PhD\"},{\"label\":\"Host Country\",\"value\":\"Australia\"},"
             "{\"label\":\"Funding Type\",\"value\":\"Fully Funded with Living Stipend\"}],\"deadline\":\"18 December 2026\","
             "\"intro\":\"Applications are now open ...\",\"key_details\":[{\"label\":\"Provider\",\"value\":\"University of Sydney, Australia\"}],"
             "\"benefits\":[\"AUD 44,293 annual living stipend\"],\"fields\":[\"Engineering\",\"Law\"],\"country_code\":\"au\"}. "
             "With update_post only the fields you send change. Optional: thumb_template / social_template = name of a template the user saved in Admin > Designer "
             "(see list_design_templates); image_url = a public picture used instead of the flag.",
             "properties": {"heading": {"type": "string"}, "intro": {"type": "string"}, "company": {"type": "string"},
                            "location": {"type": "string"}, "salary": {"type": "string"}, "job_type": {"type": "string"},
                            "kind": {"type": "string", "description": "'job' for the NOW HIRING design (automatic for category jobs)."},
                            "facts": {"type": "array", "items": {"type": "object", "properties": {
                                "label": {"type": "string"}, "value": {"type": "string"}}, "required": ["label", "value"]}},
                            "key_details": {"type": "array", "items": {"type": "object", "properties": {
                                "label": {"type": "string"}, "value": {"type": "string"}}, "required": ["label", "value"]}},
                            "benefits": {"type": "array", "items": {"type": "string"}},
                            "fields": {"type": "array", "items": {"type": "string"}},
                            "deadline": {"type": "string"}, "country_code": {"type": "string"}, "country": {"type": "string"},
                            "image_url": {"type": "string"}, "thumb_template": {"type": "string"},
                            "social_template": {"type": "string"}}},
    "image_prompt": {"type": "string", "description": "Alternative: describe a picture and the site asks Gemini to paint it (needs the Gemini API key in Admin). Text inside AI pictures is often misspelled; prefer 'card' when words matter."},
    "image_url": {"type": "string", "description": "Alternative: a public link to an existing picture (JPG/PNG/WEBP)."},
    "image_base64": {"type": "string", "description": "Alternative: the picture itself as base64 (max about 3 MB)."},
    "thumb_image_id": {"type": "integer", "description": "BEST when the user uploaded pictures: id of an unused THUMBNAIL from next_library_pairs / "
                       "list_library_images. Give it together with social_image_id; both get ticked as used. Do not combine with card / image_*."},
    "social_image_id": {"type": "integer", "description": "Id of the unused SOCIAL MEDIA picture that belongs to the same scholarship (see thumb_image_id)."},
}


def library_images(con, a):
    """(thumb_name, social_name, library_ids) when the call names library pictures, else None. Reserves them."""
    t, sc = a.get("thumb_image_id"), a.get("social_image_id")
    if t is None and sc is None:
        return None
    if any(a.get(k) for k in ("card", "image_prompt", "image_url", "image_base64")):
        raise ToolError("Use either thumb_image_id + social_image_id (library pictures) or card / image_*, not both.")
    if t is None or sc is None:
        raise ToolError("Give both thumb_image_id and social_image_id (see next_library_pairs).")
    try:
        return L.take(con, t, sc)
    except L.LibraryError as e:
        raise ToolError(str(e))


def lib_json(r):
    return {"id": r["id"], "kind": "thumbnail" if r["kind"] == L.THUMB else "social", "label": r["label"],
            "filename": r["filename"], "url": f"{base_url()}/media/{r['media']}", "used": bool(r["used_at"])}


# ------------------------------------------------------------------ tools

CAPTION_TEMPLATE = """🎓 UM Postdoctoral Research Fellowship
🏛️ Universiti Malaya | 📍 Kuala Lumpur, Malaysia 🇲🇾
💎 What You Get
      ▪️ 💰 RM8,000 monthly salary
      ▪️ 🏥 Medical allowance + paid leave
      ▪️ ⏳ Extendable up to 3 years
🔑 Key Details
     ▪️ 🏛️ Host University: Universiti Malaya
     ▪️ 🌏 Host Country: Malaysia (Kuala Lumpur)
     ▪️ 🎓 Degree Level: Postdoctoral
     ▪️ 💵 Funding Type: Salaried Fellowship
     ▪️ 🌍 Open to All Nationalities: Yes
     ▪️ 🆓 Application Fee: None
📅 Deadline: Open all year
🔗More Details👇🏻
{link}
Apply Fast
#UMPostdoctoralResearchFellowship #UniversitiMalaya #PostdoctoralFellowship2026 #PostdocMalaysia #KualaLumpur #FundedPostdoc"""

def t_overview(a):
    con = A.db()
    counts = {r["category"]: r["n"] for r in con.execute(
        "SELECT category, COUNT(*) n FROM posts WHERE status='published' AND slug NOT LIKE 'sample-%' GROUP BY category")}
    per_day = A.queue_per_day(con)
    recent = con.execute("SELECT * FROM posts WHERE slug NOT LIKE 'sample-%' ORDER BY id DESC LIMIT 15").fetchall()
    return {
        "site": base_url(), "timezone": "Europe/Berlin",
        "categories": [{"slug": s, "name": n, "published_posts": counts.get(s, 0)} for s, n in A.CATEGORIES.items()],
        "published_total": sum(counts.values()),
        "queued_total": con.execute("SELECT COUNT(*) n FROM posts WHERE status='queued'").fetchone()["n"],
        "posts_per_day": per_day, "daily_times": A.slot_label(per_day),
        "latest_15_posts": [brief(r) for r in recent],
        "image_library": L.counts(con),
        "how_to_work": [
            "0. The user keeps ready-made pictures in the image library. If image_library.pairs_ready > 0, call next_library_pairs, "
            "write each post about the scholarship named in the pair's label, and pass its thumb_image_id and social_image_id to create_post "
            "(they are ticked as used, so the next call offers the next pair).",
            "1. First call list_posted (for jobs also list_posted with category jobs and hours 24) and pick an opportunity that is not in it, "
            "then call check_duplicate (or list_posts with query) before writing. For scholarships target the WHOLE WORLD (every continent, not a few countries) and "
            "ALL categories; choose a country, field and category that the lists show are under-represented. For jobs pick a different employer, "
            "state and field from the jobs of the last 24 hours. When the user says 'post 2 scholarships and 1 job', make exactly that many posts, "
            "each one a different opportunity.",
            "2. DEEP RESEARCH FIRST: open the official page of the opportunity and confirm every fact (organisation, who may apply, funding, "
            "deadline, fees, documents, how to apply, links) from the official source, ideally a second source too. Never guess or copy from "
            "aggregator sites; if a fact cannot be confirmed write 'Check the official website'. Wrong information misleads students, so stop and "
            "skip the opportunity if it is closed, expired or not real. Then write the article as clean HTML: <h2> headings, <p>, <ul><li>, "
            "AT LEAST 400 WORDS (overview, who can apply, benefits, eligibility, documents, step-by-step how to apply, deadline, tips).",
            "2b. Social caption (social_text) in EXACTLY this layout (plain text, one item per line, emoji as shown; {link} is replaced by the post's "
            "address on OUR website, never put the official or apply link here, people must come to ScholarHunt first; hashtags are plain #Words):\n"
            + CAPTION_TEMPLATE + "\nThis layout is for scholarships. Jobs have their own layout, see JOBS below.",
            "3. Without library pictures call create_post with a FULL 'card' (best: heading, facts, deadline, intro, key_details, benefits, fields, "
            "country_code - the site designs the thumbnail and the social picture from it), the two links (official_url, apply_url) and action 'queue'. "
            "Use action 'now' only when the user asks to publish immediately.",
            JOB_RULES,
            "4. Queued posts are published automatically, posts_per_day a day, oldest first, never on the day they were added.",
        ],
    }


def t_list(a):
    con = A.db()
    where, args = ["slug NOT LIKE 'sample-%'"], []
    status = (a.get("status") or "all").lower()
    if status in ("queued", "published"):
        where.append("status=?")
        args.append(status)
    if a.get("category"):
        where.append("category=?")
        args.append(label_to_slug(a["category"]))
    if a.get("query"):
        where.append("LOWER(title) LIKE ?")
        args.append("%" + a["query"].lower() + "%")
    limit = max(1, min(int(a.get("limit") or 30), 100))
    offset = max(0, int(a.get("offset") or 0))
    sql = f"SELECT * FROM posts WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ? OFFSET ?"
    rows = con.execute(sql, (*args, limit, offset)).fetchall()
    total = con.execute(f"SELECT COUNT(*) n FROM posts WHERE {' AND '.join(where)}", args).fetchone()["n"]
    return {"total_matching": total, "returned": len(rows), "offset": offset, "posts": [brief(r) for r in rows]}


def t_posted(a):
    """Compact list of everything already on the site (title, category, date) so Gemini can skip repeats."""
    con = A.db()
    where, args = ["slug NOT LIKE 'sample-%'"], []
    if a.get("category"):
        where.append("category=?")
        args.append(label_to_slug(a["category"]))
    if a.get("hours"):
        cutoff = (A.now_utc() - timedelta(hours=max(1, min(int(a["hours"]), 24 * 90)))).isoformat()
        where.append("created_at >= ?")
        args.append(cutoff)
    rows = con.execute(f"SELECT title, category, status, COALESCE(published_at, created_at) d FROM posts WHERE {' AND '.join(where)} "
                       "ORDER BY id DESC LIMIT ?", (*args, max(1, min(int(a.get("limit") or 300), 1000)))).fetchall()
    week = (A.now_utc() - timedelta(days=7)).isoformat()
    mix = {r["category"]: r["n"] for r in con.execute(
        "SELECT category, COUNT(*) n FROM posts WHERE slug NOT LIKE 'sample-%' AND created_at >= ? GROUP BY category", (week,))}
    return {"count": len(rows), "already_posted": [f"{r['title']} | {r['category']} | {r['status']} | {str(r['d'])[:10]}" for r in rows],
            "posts_added_last_7_days_by_category": mix,
            "advice": "If the opportunity (same program, same round/year) is in this list, do NOT write about it again: pick another. "
                      "Spread new posts over the whole world (every continent) and over all categories; prefer a category, country "
                      "and field that is under-represented here. Still call check_duplicate before create_post."}


def t_check(a):
    title = (a.get("title") or "").strip()
    if not title and not a.get("official_url") and not a.get("apply_url"):
        raise ToolError("Give a title and/or an official_url / apply_url.")
    found = find_similar(A.db(), title, a.get("official_url", ""), a.get("apply_url", ""))
    return {"already_posted": any(x["duplicate"] for x in found), "similar_posts": found,
            "advice": "Do not create this post again unless it is a new year or round of the program (then put the year in the title)."
            if found else "No similar post found. It is safe to create."}


def _get(a):
    con = A.db()
    if a.get("id") is not None:
        r = con.execute("SELECT * FROM posts WHERE id=?", (int(a["id"]),)).fetchone()
    elif a.get("slug"):
        r = con.execute("SELECT * FROM posts WHERE slug=?", (a["slug"],)).fetchone()
    else:
        raise ToolError("Give the post id.")
    if not r:
        raise ToolError("No post with that id.")
    return r


def t_get(a):
    r = _get(a)
    con = A.db()
    out = brief(r)
    out.update(content_html=r["content_html"], social_html=r["social_html"], fancy=bool(r["fancy"]),
               image_url=f"{base_url()}/media/{r['thumb']}", shares=r["share_count"])
    got = D.unpack(r["design"])
    if got:  # the card behind the pictures, so it can be changed with update_post(card={...})
        out["card"] = {k: v for k, v in got[0].items() if v and k not in ("image", "image_ar")}
    out["social_deliveries"] = [{"key": d["label"] or "removed key", "status": d["status"], "detail": d["detail"]} for d in con.execute(
        "SELECT d.*, k.label FROM deliveries d LEFT JOIN api_keys k ON k.id=d.key_id WHERE d.post_id=?", (r["id"],)).fetchall()]
    try:
        out["extra_reel_deliveries"] = [{"key": d["label"] or "removed key", "account_id": d["account_id"],
                                         "status": d["status"], "detail": d["detail"]} for d in con.execute(
            "SELECT d.*, k.label FROM extra_reel_deliveries d LEFT JOIN api_keys k ON k.id=d.key_id WHERE d.post_id=?",
            (r["id"],)).fetchall()]
    except Exception:
        con.rollback()
        out["extra_reel_deliveries"] = []
    return out


def _social_default(title, content_html):
    text = A.richtext.to_plain(content_html, False)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    short = text[:600].rsplit(" ", 1)[0] + ("..." if len(text) > 600 else "")
    return f"<p><strong>{escape(title)}</strong></p><p>" + escape(short).replace("\n", "<br>") + "</p>"


_LABEL_EMOJI = (("provider", "🏛️"), ("organi", "🏛️"), ("host institution", "🏛️"), ("host country", "🌏"), ("country", "🌏"),
                ("location", "📍"), ("degree", "🎓"), ("level", "🎓"), ("funding", "💵"), ("salary", "💰"), ("nationalit", "🌍"),
                ("fee", "🆓"), ("duration", "⏳"), ("type", "📌"), ("company", "🏢"))


def _flag(code):
    code = (code or "").strip().upper()
    return "".join(chr(0x1F1E6 + ord(c) - 65) for c in code) if re.fullmatch(r"[A-Z]{2}", code) else ""


def _caption_from_card(title, card, category):
    """Social caption in the site's template when Gemini gave a card but no social_text. {link} = the post on the website."""
    card = card or {}
    rows = [(str(x.get("label", "")).strip(), str(x.get("value", "")).strip()) for x in (card.get("key_details") or card.get("facts") or [])
            if isinstance(x, dict) and x.get("value")]
    org = card.get("company") or next((v for k, v in rows if re.search("provider|organi|institution|company", k, re.I)), "")
    place = card.get("location") or card.get("country") or next((v for k, v in rows if re.search("country|location", k, re.I)), "")
    head = [f"{'💼' if category == 'jobs' else '🎓'} {card.get('heading') or title}"]
    who = " | ".join(x for x in (f"🏛️ {org}" if org else "", f"📍 {place} {_flag(card.get('country_code'))}".strip() if place else "") if x)
    if who:
        head.append(who)
    out = head
    if card.get("benefits"):
        out += ["💎 What You Get"] + [f"      ▪️ ✅ {b}" for b in card["benefits"][:5]]
    if rows:
        out += ["🔑 Key Details"]
        for k, v in rows[:7]:
            emoji = next((e for key, e in _LABEL_EMOJI if key in k.lower()), "🔹")
            out.append(f"     ▪️ {emoji} {k.rstrip(':')}: {v}")
    if card.get("deadline"):
        out.append(f"📅 Deadline: {card['deadline']}")
    out += ["🔗More Details👇🏻", "{link}", "Apply Fast"]
    tags = ["#" + re.sub(r"[^A-Za-z0-9]", "", w.title()) for w in re.findall(r"[A-Za-z0-9]+", title) if len(w) > 3 and not w.isdigit()][:6]
    tags += ["#ScholarHunt"]
    return "\n".join(out + [" ".join(dict.fromkeys(tags))])


def t_create(a):
    con = A.db()
    title = " ".join((a.get("title") or "").split())[:200]
    if not title:
        raise ToolError("title is required.")
    category = label_to_slug(a.get("category"))
    content = A.richtext.sanitize(as_html(a.get("content_html") or a.get("content")))
    if not A.richtext.to_plain(content):
        raise ToolError("content_html is required (the article text).")
    if a.get("social_text"):
        social = A.richtext.sanitize(as_html(a["social_text"]))
    elif isinstance(a.get("card"), dict) and a["card"]:
        social = A.richtext.sanitize(as_html(_caption_from_card(title, a["card"], category)))
    else:
        social = A.richtext.sanitize(_social_default(title, content))
    official, apply_ = clean_url(a.get("official_url"), "official_url"), clean_url(a.get("apply_url"), "apply_url")
    audience = str(a.get("audience") or "").strip().lower()
    if audience in ("main", "default"):
        audience = ""
    if audience not in ("", *A.EXTRA_AUDIENCES):
        raise ToolError("audience must be 'main', 'extra_image' or 'extra_reel'.")
    if audience and category == "jobs":
        raise ToolError("Extra-account audiences are for scholarships, not jobs.")
    if audience:
        card = a.get("card") if isinstance(a.get("card"), dict) else {}
        missing = [f for f in ("heading", "intro", "facts", "deadline", "country_code", "key_details", "benefits", "fields")
                   if not card.get(f)]
        if missing:
            raise ToolError("Extra-account posts need a complete card for the v10 flyer; missing: " + ", ".join(missing) + ".")
    action = (a.get("action") or ("now" if category == "jobs" else "queue")).lower()
    if category == "jobs":
        if not apply_:
            raise ToolError("apply_url is required for jobs: the job's page on the employer's career site.")
        check_job_link(apply_, "apply_url")
        check_job_link(official, "official_url")
        check_job_date(a.get("job_posted_date"))
        if "is #hiring" not in (a.get("social_text") or ""):
            raise ToolError("social_text is required for jobs, in this layout. " + JOB_CAPTION)
        card = a.get("card") if isinstance(a.get("card"), dict) else {}
        if str(card.get("country_code") or "us").lower() != "us":
            raise ToolError("Jobs must be located in the United States (card.country_code 'us').")
    if action not in ("queue", "now"):
        raise ToolError("action must be 'queue' or 'now'.")
    dupes = find_similar(con, title, official, apply_)
    if any(x["duplicate"] for x in dupes) and not a.get("allow_duplicate"):
        raise ToolError("This looks like a post that already exists: " + json.dumps(dupes[:3]) +
                        " . Nothing was created. If it really is a new round, change the title (add the year) or set allow_duplicate=true.")
    args = dict(a)
    lib = library_images(con, a)
    args["_auto_card"] = not lib and not any(args.get(k) for k in ("card", "image_prompt", "image_url", "image_base64"))
    if category == "jobs" and (args["_auto_card"] or isinstance(args.get("card"), dict)):  # job posts get the NOW HIRING design
        args["card"] = {"kind": "job", "country": "United States", **(args.get("card") or {})}
    design = ""
    if lib:
        thumb, social_image, lib_ids = lib
    else:
        thumb, social_image, design = make_images(con, args, title)
    card = a.get("card") if isinstance(a.get("card"), dict) else {}
    data = {"title": title, "category": category, "content_html": content, "social_html": social,
            "fancy": 0 if a.get("fancy") is False else 1, "thumb": thumb, "social_image": social_image,
            "official_url": official, "apply_url": apply_, "design": design,
            "deadline_date": A.parse_deadline(a.get("deadline_date") or card.get("deadline")),
            "country": A.country_slug(a.get("country") or card.get("country") or card.get("country_code")),
            "degree_level": str(a.get("degree_level") or "")[:60],
            "funding_type": str(a.get("funding_type") or "")[:60], "audience": audience}
    new_id = A.insert_post(con, data)  # commits the post together with the reserved library pictures
    result = {"created": True, "id": new_id, "action": action, "audience": audience or "main"}
    words = len(A.richtext.to_plain(content, False).split())
    if words < 400:
        result["warning"] = (f"The article has only {words} words. Write at least 400 words (who can apply, benefits, eligibility, "
                             "documents, how to apply, deadline, tips). Call update_post with a longer content_html now.")
    if lib:
        L.attach(con, lib_ids, new_id)
        con.commit()
        result["library_pictures_used"] = lib_ids
        result["library_pairs_left"] = L.counts(con)["pairs_ready"]
    if action == "now":
        result["publishing"] = A.publish(con, new_id)
    else:
        row = con.execute("SELECT * FROM posts WHERE id=?", (new_id,)).fetchone()
        result["expected_publish"] = A.queue_schedule(con, [row])[0][1] if row else None
        result["note"] = "Added to the queue." + (" A design was made from the title only because no card or image was sent. Send a full card next time." if args["_auto_card"] else "")
    row = con.execute("SELECT slug FROM posts WHERE id=?", (new_id,)).fetchone()
    # Not a full link: Gemini opens every link it sees in a tool result and reports a page it cannot open as 403 PERMISSION_DENIED,
    # even though the post is already saved. A path plus the host name is enough for it to tell the user where the post lives.
    result["post_path"] = "/post/" + row["slug"]
    result["site"] = urlparse(base_url()).netloc
    result["live"] = action == "now"
    result["image_url"] = f"{base_url()}/media/{thumb}"
    result["similar_posts_for_info"] = [x for x in dupes if not x["duplicate"]][:3]
    return result


def t_update(a):
    con = A.db()
    r = _get(a)
    sets = {}
    if a.get("title"):
        sets["title"] = " ".join(a["title"].split())[:200]
    if a.get("category"):
        sets["category"] = label_to_slug(a["category"])
    if a.get("content_html") or a.get("content"):
        sets["content_html"] = A.richtext.sanitize(as_html(a.get("content_html") or a.get("content")))
        if not A.richtext.to_plain(sets["content_html"]):
            raise ToolError("The new content is empty.")
    if a.get("social_text"):
        sets["social_html"] = A.richtext.sanitize(as_html(a["social_text"]))
    for f in ("official_url", "apply_url"):
        if f in a and a[f] is not None:
            sets[f] = clean_url(a[f], f)
    if "fancy" in a and a["fancy"] is not None:
        sets["fancy"] = 1 if a["fancy"] else 0
    if a.get("deadline_date") is not None:
        sets["deadline_date"] = A.parse_deadline(a["deadline_date"])
    if a.get("country") is not None:
        sets["country"] = A.country_slug(a["country"])
    for f in ("degree_level", "funding_type"):
        if a.get(f) is not None:
            sets[f] = str(a[f])[:60]
    if a.get("audience") is not None:
        audience = str(a.get("audience") or "").strip().lower()
        if audience in ("main", "default"):
            audience = ""
        if audience not in ("", *A.EXTRA_AUDIENCES):
            raise ToolError("audience must be 'main', 'extra_image' or 'extra_reel'.")
        if audience and sets.get("category", r["category"]) == "jobs":
            raise ToolError("Extra-account audiences are for scholarships, not jobs.")
        sent = con.execute("SELECT 1 FROM deliveries WHERE post_id=? UNION SELECT 1 FROM video_deliveries WHERE post_id=? "
                           "UNION SELECT 1 FROM extra_reel_deliveries WHERE post_id=? LIMIT 1",
                           (r["id"], r["id"], r["id"])).fetchone()
        if sent and audience != (r["audience"] if "audience" in r.keys() else ""):
            raise ToolError("The audience cannot be changed after social delivery has started.")
        sets["audience"] = audience
    if sets.get("category", r["category"]) == "jobs":
        for f in ("official_url", "apply_url"):
            if f in sets:
                check_job_link(sets[f], f)
    lib = library_images(con, a)
    if lib:
        sets["thumb"], sets["social_image"], lib_ids = lib
        sets["design"] = ""
    else:
        thumb, social_image, design = make_images(con, a, sets.get("title", r["title"]), r["design"])
        if thumb:
            sets["thumb"], sets["social_image"], sets["design"] = thumb, social_image, design
    if not sets:
        raise ToolError("Nothing to change. Send at least one field to update.")
    sets["updated_at"] = A.now_utc().isoformat()
    con.execute(f"UPDATE posts SET {', '.join(k + '=?' for k in sets)} WHERE id=?", (*sets.values(), r["id"]))
    A.drop_media(con, (r["thumb"], r["social_image"], *D.design_image_names(r["design"])),
                 keep=(sets.get("thumb", r["thumb"]), sets.get("social_image", r["social_image"]),
                       *D.design_image_names(sets.get("design", r["design"]))))
    if lib:
        L.attach(con, lib_ids, r["id"])
    con.commit()
    return {"updated": True, "id": r["id"], "changed": sorted(sets), "note": "Posts already sent to social media are not changed."}


def t_delete(a):
    r = _get(a)
    if a.get("confirm") is not True:
        raise ToolError(f"Deleting '{r['title']}' cannot be undone. Ask the user, then call again with confirm=true.")
    con = A.db()
    con.execute("DELETE FROM posts WHERE id=?", (r["id"],))
    con.execute("DELETE FROM deliveries WHERE post_id=?", (r["id"],))
    con.execute("DELETE FROM extra_reel_deliveries WHERE post_id=?", (r["id"],))
    A.drop_media(con, (r["thumb"], r["social_image"], *D.design_image_names(r["design"])))
    con.commit()
    return {"deleted": True, "id": r["id"], "title": r["title"], "note": "Anything already on social media stays there."}


def _social_copies(con, post_id, platform):
    """Copies of one post on one platform that were sent through Zernio and not removed yet."""
    out = []
    keys = {k["id"]: k for k in con.execute("SELECT * FROM api_keys").fetchall()}
    for table in ("deliveries", "video_deliveries", "telegram_deliveries", "extra_reel_deliveries"):
        try:
            rows = con.execute(f"SELECT * FROM {table} WHERE post_id=?", (post_id,)).fetchall()
        except Exception:
            con.rollback()
            continue
        for d in rows:
            k = keys.get(d["key_id"])
            if not (k and d["zernio_post_id"] and d["payload"]):
                continue
            names = {x["id"]: x["name"] for x in json.loads(k["accounts"])}
            for p in json.loads(d["payload"])["platforms"]:
                if p["platform"] == platform and f"removed:{p['accountId']}" not in (d["detail"] or ""):
                    out.append({"table": table, "key_id": k["id"], "api_key": k["api_key"], "zid": d["zernio_post_id"],
                                "account_id": p["accountId"], "account": names.get(p["accountId"], p["accountId"]),
                                "video": table in ("video_deliveries", "extra_reel_deliveries")})
    return out


def t_remove_social(a):
    con = A.db()
    platform = (a.get("platform") or "linkedin").strip().lower()
    if platform not in A.zernio.REMOVABLE:
        raise ToolError(f"Posts cannot be removed from {platform} through Zernio. Delete it in the {platform} app.")
    wanted = (a.get("account") or "").strip().lower()

    words = re.findall(r"[a-z0-9]+", wanted)

    def copies(post_id):
        every = _social_copies(con, post_id, platform)
        if not words:
            return every
        # "Jobs America" also finds a page stored as jobs-america or America Jobs
        named = [c for c in every if all(w in re.sub(r"[^a-z0-9]", "", c["account"].lower()) for w in words)]
        if not named and any(w.startswith("job") for w in words):  # else: the page marked 'jobs only' in Settings
            named = [c for c in every if c["account_id"] in A.jobs_accounts(con)]
        return named

    def pages(post_id):
        return ", ".join(sorted({c["account"] for c in _social_copies(con, post_id, platform)}))

    if a.get("id") is not None or a.get("slug"):
        r = _get(a)
    else:  # "delete the previous one": the newest job that is still on that platform
        rows = con.execute("SELECT * FROM posts WHERE status='published' AND category='jobs' "
                           "ORDER BY published_at DESC, id DESC LIMIT 100").fetchall()
        r = next((x for x in rows if copies(x["id"])), None)
        if not r:
            have = sorted({p for x in rows for p in pages(x["id"]).split(", ") if p})
            raise ToolError(f"No job that is still on {platform} was found" + (f" on a page matching '{wanted}'. The pages "
                            f"holding jobs are: {', '.join(have)}. Ask the user which one is meant." if have else "."))
    found = copies(r["id"])
    if not found:
        have = pages(r["id"])
        raise ToolError(f"'{r['title']}' has no copy on a {platform} page matching '{wanted}'. It is on: {have}. "
                        "Ask the user which one is meant." if have else
                        f"'{r['title']}' has no copy on {platform} that this site can remove.")
    if a.get("confirm") is not True:
        raise ToolError(f"Ask the user to confirm: remove post id {r['id']} '{r['title']}' from {platform} page(s) "
                        f"{', '.join(sorted({c['account'] for c in found}))}. This cannot be undone. "
                        f"Then call again with id={r['id']} and confirm=true.")
    removed, failed = [], []
    for c in found:
        try:
            A.zernio.unpublish_post(c["api_key"], c["zid"], platform, c["account_id"])
        except (A.zernio.ZernioError, OSError) as e:
            failed.append({"account": c["account"], "error": str(e)[:300]})
            continue
        con.execute(f"UPDATE {c['table']} SET status='removed', detail=COALESCE(detail,'') || ?, updated_at=? "
                    "WHERE post_id=? AND key_id=?",
                    (f"; removed:{c['account_id']}", A.now_utc().isoformat(), r["id"], c["key_id"]))
        con.commit()
        removed.append(c["account"] + (" (video)" if c["video"] else ""))
    return {"id": r["id"], "title": r["title"], "platform": platform, "removed_from": removed, "failed": failed,
            "note": "The article is still on the website. Use delete_post if the user also wants it gone there."}


def t_publish(a):
    r = _get(a)
    if r["status"] != "queued":
        raise ToolError("Only queued posts can be published now. This post is already " + r["status"] + ".")
    return {"id": r["id"], "result": A.publish(A.db(), r["id"]), "post_path": "/post/" + r["slug"],
            "site": urlparse(base_url()).netloc, "live": True}


def t_retry(a):
    r = _get(a)
    if r["status"] != "published":
        raise ToolError("Only published posts can be retried on social media.")
    return {"id": r["id"], "result": A.post_to_social(A.db(), r["id"])}


def t_send_extra_reel(a):
    r = _get(a)
    if r["status"] != "published":
        raise ToolError("Only published posts can be sent to the extra reel accounts.")
    return {"id": r["id"], "result": A.post_extra_reel(A.db(), r["id"], force=a.get("force") is True)}


def t_send_telegram(a):
    r = _get(a)
    if r["status"] != "published":
        raise ToolError("Only published posts can be sent to Telegram.")
    return {"id": r["id"], "result": A.post_to_telegram(A.db(), r["id"], force=a.get("force") is True)}


def _comment_targets(con, post_id, platform=""):
    """Every social copy of a post that can take a comment: (api_key, zernio_post_id, account dict, video)."""
    out = []
    keys = {k["id"]: k for k in con.execute("SELECT * FROM api_keys").fetchall()}
    for table in ("deliveries", "video_deliveries", "extra_reel_deliveries"):
        for d in con.execute(f"SELECT * FROM {table} WHERE post_id=?", (post_id,)).fetchall():
            k = keys.get(d["key_id"])
            if not (k and d["zernio_post_id"] and d["payload"] and d["status"] in ("sent", "partial")):
                continue
            names = {x["id"]: x["name"] for x in json.loads(k["accounts"])}
            bad = {ln.split(":")[0].strip() for ln in (d["detail"] or "").split(";")
                   if ": failed" in ln or ": error" in ln}
            for p in json.loads(d["payload"])["platforms"]:
                if p["platform"] not in A.zernio.COMMENT_PLATFORMS or p["platform"] in bad:
                    continue
                if platform and p["platform"] != platform:
                    continue
                if f"removed:{p['accountId']}" in (d["detail"] or ""):
                    continue
                out.append((k["api_key"], d["zernio_post_id"],
                            {"id": p["accountId"], "platform": p["platform"],
                             "name": names.get(p["accountId"], p["accountId"])},
                            table in ("video_deliveries", "extra_reel_deliveries")))
    return out


def t_first_comment(a):
    """Post the link comment under an already published post's social copies (also happens automatically on publish)."""
    r = _get(a)
    con = A.db()
    platform = (a.get("platform") or "").strip().lower()
    link = f"{base_url()}/post/{r['slug']}?utm_source=social&utm_medium=first_comment"
    message = (a.get("message") or "").strip() or A.first_comment_message(link)
    targets = _comment_targets(con, r["id"], platform)
    only = a.get("only") or []
    if only:
        want = {(x.split(":")[0].strip().lower(), x.split(":")[1].strip().lower() == "video")
                for x in only if ":" in x}
        targets = [t for t in targets if (t[2]["platform"], t[3]) in want]
    if not targets:
        raise ToolError(f"'{r['title']}' has no sent social copy that can take a comment"
                        + (f" on {platform}." if platform else "."))
    done, failed = [], []

    def one(api_key, zid, account, video):
        label = f"{account['platform']}/{account['name']}" + (" (video)" if video else "")
        idem = f"sh-first-{r['id']}-{account['id']}-{zid}" + (f"-{secrets.token_hex(4)}" if a.get("force") else "")
        try:
            cid = A.zernio.post_comment(api_key, zid, account["id"], message, idem)
            done.append({"platform": account["platform"], "account": account["name"], "video": video,
                         "comment_id": cid})
        except Exception as e:
            failed.append({"platform": account["platform"], "account": account["name"], "video": video,
                           "error": str(e)[:300]})

    threads = [threading.Thread(target=one, args=t) for t in targets]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return {"id": r["id"], "title": r["title"], "message": message,
            "commented": sorted(done, key=lambda x: x["platform"]),
            "failed": sorted(failed, key=lambda x: x["platform"]),
            "note": "Calling again without force=true is safe: the same idempotency key stops a duplicate comment."}


def t_list_comments(a):
    con = A.db()
    if a.get("sync"):
        new, problems = A.socialcomments.sync(con)
    else:
        new, problems = None, []
    limit = max(1, min(int(a.get("limit") or 30), 100))
    if a.get("id") is not None or a.get("slug"):
        r = _get(a)
        rows = con.execute("SELECT * FROM social_comments WHERE post_id=? ORDER BY id DESC LIMIT ?",
                           (r["id"], limit)).fetchall()
    else:
        status = (a.get("status") or "").strip().lower()
        if status:
            rows = con.execute("SELECT * FROM social_comments WHERE status=? ORDER BY id DESC LIMIT ?",
                               (status, limit)).fetchall()
        else:
            rows = con.execute("SELECT * FROM social_comments ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = {"comments": [{"stored_comment_id": x["id"], "platform": x["platform"], "author": x["author"],
                         "message": x["message"], "created": x["created"], "post_id": x["post_id"],
                         "post_title": x["post_title"], "status": x["status"], "category": x["category"],
                         "reply": x["reply"], "detail": x["detail"]} for x in rows],
           "how_to_reply": "Call reply_comment with stored_comment_id and your message. "
                           "Use sync=true first to fetch fresh comments from Zernio."}
    if new is not None:
        out["synced_new"] = new
        out["sync_problems"] = problems
    return out


def t_reply_comment(a):
    con = A.db()
    cid = a.get("stored_comment_id")
    message = (a.get("message") or "").strip()
    if cid is None or not message:
        raise ToolError("Give stored_comment_id (from list_comments) and message.")
    row = con.execute("SELECT * FROM social_comments WHERE id=?", (int(cid),)).fetchone()
    if not row:
        raise ToolError("No stored comment with that id. Call list_comments (sync=true) first.")
    if row["status"] == "replied":
        raise ToolError("That comment already has a reply.")
    ok = A.socialcomments.send(con, int(cid), message)
    row = con.execute("SELECT * FROM social_comments WHERE id=?", (int(cid),)).fetchone()
    return {"stored_comment_id": int(cid), "platform": row["platform"], "sent": ok,
            "status": row["status"], "reply": row["reply"], "detail": row["detail"]}


def t_analytics(a):
    con = A.db()
    days = max(1, min(int(a.get("days") or 30), 90))
    rep = A.analytics.report(con, days)
    keep = ("visitors", "views", "returning", "returning_pct", "apply", "official", "active_now",
            "apply_rate", "per_visitor", "series", "visitors_delta", "views_delta", "vs_label",
            "countries", "cities", "sources", "devices", "systems", "browsers", "languages",
            "pages", "best_clicked", "interest")
    return {"days": days, **{k: rep.get(k) for k in keep}}


def t_queue(a):
    con = A.db()
    rows = con.execute("SELECT * FROM posts WHERE status='queued' ORDER BY position, id").fetchall()
    n = A.queue_per_day(con)
    limit = max(1, min(int(a.get("limit") or 50), 200))
    sched = A.queue_schedule(con, rows)
    return {"posts_per_day": n, "daily_times_berlin": A.slot_label(n), "queued_total": len(rows),
            "queue": [{**brief(r), "position": i + 1, "expected_publish": when} for i, (r, when) in enumerate(sched[:limit])]}


def t_move(a):
    con = A.db()
    r = _get(a)
    if r["status"] != "queued":
        raise ToolError("Only queued posts can be moved.")
    where = (a.get("to") or "").lower()
    if where == "top":
        pos = con.execute("SELECT COALESCE(MIN(position),1)-1 n FROM posts").fetchone()["n"]
        con.execute("UPDATE posts SET position=? WHERE id=?", (pos, r["id"]))
    elif where == "bottom":
        pos = con.execute("SELECT COALESCE(MAX(position),0)+1 n FROM posts").fetchone()["n"]
        con.execute("UPDATE posts SET position=? WHERE id=?", (pos, r["id"]))
    elif where in ("up", "down"):
        op, order = ("<", "DESC") if where == "up" else (">", "ASC")
        other = con.execute(f"SELECT id, position FROM posts WHERE status='queued' AND position {op} ? ORDER BY position {order} LIMIT 1",
                            (r["position"],)).fetchone()
        if other:
            con.execute("UPDATE posts SET position=? WHERE id=?", (other["position"], r["id"]))
            con.execute("UPDATE posts SET position=? WHERE id=?", (r["position"], other["id"]))
    else:
        raise ToolError("'to' must be top, bottom, up or down.")
    con.commit()
    return {"moved": True, "id": r["id"], "to": where}


def t_per_day(a):
    try:
        n = int(a.get("count"))
    except (TypeError, ValueError):
        raise ToolError("count must be a whole number.")
    if not 1 <= n <= A.MAX_PER_DAY:
        raise ToolError(f"count must be between 1 and {A.MAX_PER_DAY}.")
    con = A.db()
    A.set_setting(con, "queue_per_day", str(n))
    con.commit()
    return {"posts_per_day": n, "daily_times_berlin": A.slot_label(n)}


def t_email_campaigns(a):
    """Email campaigns with pace settings and counts. No recipient addresses."""
    con = A.db()
    ec = A.emailcenter
    ec.ensure_tables(con)
    out = []
    for camp in con.execute("SELECT * FROM email_campaigns ORDER BY id DESC LIMIT 20").fetchall():
        d = dict(camp)
        keep = ("id", "name", "status", "chunk_size", "wait_min", "wait_max", "send_delay", "win_on", "win_start",
                "win_end", "tz", "warm_on", "warm_start", "warm_step", "auto_pace", "hour_cap", "daily_limit",
                "limit_day", "manual_daily_limit", "manual_until", "next_run_at", "last_error", "note", "pace_log",
                "created_at", "started_at", "bounce_paused", "track_opens")
        out.append({**{k: d.get(k) for k in keep}, "counts": ec.counts_of(con, camp["id"]),
                    "sent_today": ec.sent_today(con, camp, A.now_utc()), "day_cap": ec.day_cap(camp, A.now_utc())})
    return {"campaigns": out}


def t_set_campaign_pace(a):
    """Set a fixed daily pace for N days plus batch rhythm. Bounce/throttle guards still apply."""
    con = A.db()
    ec = A.emailcenter
    ec.ensure_tables(con)
    camp = con.execute("SELECT * FROM email_campaigns WHERE id=?", (int(a.get("id") or 0),)).fetchone()
    if not camp:
        raise ToolError("No campaign with that id.")
    def clamp(key, low, high, default):
        try:
            return max(low, min(high, int(a[key])))
        except (KeyError, TypeError, ValueError):
            return default
    days = clamp("days", 1, 14, 3)
    tz = ec.tz_of(camp["tz"])
    until = (A.now_utc().astimezone(tz).date() + timedelta(days=days - 1)).isoformat()
    fields = {"manual_daily_limit": clamp("daily_limit", 1, 1000, 0), "manual_until": until,
              "hour_cap": clamp("hour_cap", 1, 200, camp["hour_cap"]),
              "chunk_size": clamp("chunk_size", 1, 100, camp["chunk_size"]),
              "wait_min": clamp("wait_min", 0, 240, camp["wait_min"]),
              "wait_max": clamp("wait_max", 0, 240, camp["wait_max"]),
              "send_delay": clamp("send_delay", 0, 60, camp["send_delay"]),
              "win_on": 1, "win_start": clamp("win_start", 0, 23, camp["win_start"]),
              "win_end": clamp("win_end", 1, 24, camp["win_end"]), "next_run_at": None}
    if fields["wait_min"] > fields["wait_max"]:
        fields["wait_min"], fields["wait_max"] = fields["wait_max"], fields["wait_min"]
    if fields["win_start"] >= fields["win_end"]:
        raise ToolError("win_start must be before win_end.")
    ec.set_campaign(con, camp["id"], **fields)
    return t_email_campaigns(a)


def t_lib_list(a):
    con = A.db()
    status = (a.get("status") or "unused").lower()
    kind = (a.get("kind") or "").lower()
    query = (a.get("query") or "").strip().lower()
    rows = L.all_rows(con)
    shown = [r for r in rows
             if (status == "all" or (status == "used") == bool(r["used_at"]))
             and (not kind or r["kind"] == (L.THUMB if kind.startswith("thumb") else L.SOCIAL))
             and (not query or query in r["label"].lower() or query in r["filename"].lower())]
    limit = max(1, min(int(a.get("limit") or 50), 200))
    offset = max(0, int(a.get("offset") or 0))
    posts = {p["id"]: p for p in con.execute("SELECT id, slug, title FROM posts").fetchall()}
    out = []
    for r in shown[offset:offset + limit]:
        item = lib_json(r)
        if r["used_post_id"] in posts:
            item["used_in_post"] = {"id": r["used_post_id"], "title": posts[r["used_post_id"]]["title"]}
        out.append(item)
    return {**L.counts(con), "matching": len(shown), "returned": len(out), "images": out}


def t_templates(a):
    con = A.db()
    rows = D.list_templates(con)
    return {"templates": [{"name": r["name"], "for": "thumbnail" if r["layout"] == D.THUMB else "social post",
                           "is_default": D.default_template(con, r["layout"]) == r["id"]} for r in rows],
            "note": "Nothing saved yet: the built-in look is used." if not rows else
                    "Use the name in card.thumb_template or card.social_template. Default templates are used when you pass none."}


def t_lib_next(a):
    con = A.db()
    count = max(1, min(int(a.get("count") or 5), 25))
    pairs, left = L.next_pairs(con, count)
    total = L.counts(con)
    return {"pairs_ready_in_total": total["pairs_ready"], "returned": len(pairs),
            "pairs": [{"scholarship": t["label"], "thumb_image_id": t["id"], "social_image_id": s["id"],
                       "thumb_url": f"{base_url()}/media/{t['media']}", "social_url": f"{base_url()}/media/{s['media']}",
                       "thumb_filename": t["filename"], "social_filename": s["filename"]} for t, s in pairs],
            "pictures_without_partner": [lib_json(r) for r in left[:20]],
            "how_to_use": "Write each post about the scholarship named in 'scholarship' (check_duplicate first), then call create_post "
                          "with that pair's thumb_image_id and social_image_id. Used pictures are ticked and never offered again. "
                          "If a picture's name does not match a real scholarship you can research, skip that pair."
            if pairs else "No unused thumbnail + social pair is left. Tell the user to upload more pictures in Admin > Image library "
                          "(name them after the scholarship, one thumbnail and one social picture each)."}


def obj(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}


ID = {"id": {"type": "integer", "description": "Post id (from list_posts or get_queue)."}}
def t_send_sample_guide(a):
    con = A.db()
    try:
        msg = A.send_sample_guide_social(con, (a.get("slug") or "").strip(), a.get("caption") or "", bool(a.get("force")))
    finally:
        con.close()
    return {"id": 0, "slug": a.get("slug"), "message": msg, "ok": not msg.startswith("Refused")}


def t_remove_sample_guide(a):
    con = A.db()
    try:
        msg = A.remove_sample_guide_social(con, (a.get("slug") or "").strip())
    finally:
        con.close()
    return {"id": 0, "slug": a.get("slug"), "message": msg, "ok": True}


TOOLS = [
    ("site_overview", "Start here. Shows the categories, how many posts exist, the queue settings, the 15 newest posts and how to work.",
     obj({}), t_overview),
    ("list_posts", "List posts (newest first) so you know what is already on the site. Use query to search titles.",
     obj({"status": {"type": "string", "enum": ["all", "queued", "published"]}, "category": {"type": "string"},
          "query": {"type": "string", "description": "Words that appear in the title."},
          "limit": {"type": "integer"}, "offset": {"type": "integer"}}), t_list),
    ("list_posted", "FIRST STEP when looking for a new scholarship or job: one short line per post already on the site or in the queue "
     "(title | category | status | date). Choose something that is NOT in this list.",
     obj({"category": {"type": "string"}, "hours": {"type": "integer", "description": "Only posts added in the last N hours (e.g. 24 for jobs)."},
          "limit": {"type": "integer", "description": "Default 300, max 1000."}}), t_posted),
    ("check_duplicate", "ALWAYS call this before creating a post. Finds posts about the same opportunity by title or by the official/apply link.",
     obj({"title": {"type": "string"}, "official_url": {"type": "string"}, "apply_url": {"type": "string"}}), t_check),
    ("next_library_pairs", "Shows the next unused picture pairs (thumbnail + social picture) the user uploaded to the image library, "
     "named after their scholarship. Use these pictures for new posts: write the post about the scholarship named, then pass the two ids to create_post.",
     obj({"count": {"type": "integer", "description": "How many pairs to show (default 5, max 25)."}}), t_lib_next),
    ("list_library_images", "List pictures in the image library with their public address and whether they are already used (ticked). "
     "Default shows unused pictures only.",
     obj({"status": {"type": "string", "enum": ["unused", "used", "all"]}, "kind": {"type": "string", "enum": ["thumbnail", "social"]},
          "query": {"type": "string", "description": "Part of the scholarship name or file name."},
          "limit": {"type": "integer"}, "offset": {"type": "integer"}}), t_lib_list),
    ("list_design_templates", "List the looks (colours, sizes) the user saved in Admin > Designer for the website thumbnail and the social picture. "
     "Without a choice the site uses the user's default look. Pass a name as card.thumb_template / card.social_template to use another.",
     obj({}), t_templates),
    ("get_post", "Read one post in full (article HTML, social text, links, delivery status).", obj(ID, ["id"]), t_get),
    ("create_post", "Create a post. Refuses likely duplicates. Default action 'queue' (published automatically later). "
     "content_html: clean HTML article (h2/p/ul/li). social_text: short text for social media (plain or HTML; made from the article if left out). "
     "Add official_url and apply_url for the two buttons at the end of the article.",
     obj({"title": {"type": "string"}, "category": {"type": "string", "description": "Category slug or name, see site_overview."},
          "content_html": {"type": "string"}, "social_text": {"type": "string"},
          "official_url": {"type": "string"}, "apply_url": {"type": "string"},
"deadline_date": {"type": "string", "description": "Application deadline YYYY-MM-DD if known (never invent)."},
          "country": {"type": "string", "description": "Host country name or slug, e.g. Germany (powers /scholarships/<country> pages)."},
          "degree_level": {"type": "string", "description": "e.g. Bachelor's, Master's, PhD, PostDoc."},
          "funding_type": {"type": "string", "description": "e.g. Fully Funded, Partially Funded."},
          "job_posted_date": {"type": "string", "description": "Required for jobs: the date the career page says the job was posted (YYYY-MM-DD)."},
          "action": {"type": "string", "enum": ["queue", "now"], "description": "'queue' (default, except jobs) or 'now' (default for jobs) = publish immediately on the site and social media."},
          "fancy": {"type": "boolean", "description": "Bold headings in social text (default true)."},
          "audience": {"type": "string", "enum": ["main", "extra_image", "extra_reel"],
                       "description": "Default main. extra_image sends only to api6 FullyFundedScholarshipsDaily Facebook + api7 @fullyfundedscholarshipsdaily Instagram with the v10 flyer; extra_reel sends only to api6 StudyAbroadScholarshipsDaily Facebook + api7 @studyabroadscholarshipsdaily Instagram as a Reel. Extra posts need a complete card and never go to main/WhatsApp/X/Telegram/stories."},
          "allow_duplicate": {"type": "boolean", "description": "Only when the user confirms it is a different round of the same program."},
          **IMAGE_PROPS}, ["title", "category", "content_html"]), t_create),
    ("update_post", "Change a post. Send only the fields to change. Sending card / image_prompt / image_url / image_base64 replaces the pictures.",
     obj({**ID, "title": {"type": "string"}, "category": {"type": "string"}, "content_html": {"type": "string"},
          "social_text": {"type": "string"}, "official_url": {"type": "string"}, "apply_url": {"type": "string"},
          "deadline_date": {"type": "string"}, "country": {"type": "string"},
          "degree_level": {"type": "string"}, "funding_type": {"type": "string"},
          "audience": {"type": "string", "enum": ["main", "extra_image", "extra_reel"]},
          "fancy": {"type": "boolean"}, **IMAGE_PROPS}, ["id"]), t_update),
    ("delete_post", "Delete a post from the WEBSITE only. To take it off social media too, call remove_from_social FIRST. Delete a post for good. Ask the user first, then call with confirm=true.",
     obj({**ID, "confirm": {"type": "boolean"}}, ["id"]), t_delete),
    ("remove_from_social", "Delete an ALREADY PUBLISHED post from a social media page (LinkedIn by default). Without id it takes "
     "the newest job still on that platform ('delete the previous job'). The first call (without confirm) says which post and page "
     "would be removed; ask the user, then call again with that id and confirm=true. Not possible on Instagram, TikTok or Snapchat.",
     obj({**ID, "platform": {"type": "string", "description": "Default linkedin."},
          "account": {"type": "string", "description": "Part of the page name, only to limit it to one page."},
          "confirm": {"type": "boolean"}}), t_remove_social),
    ("publish_post_now", "Publish a queued post immediately on the website and all connected social accounts.", obj(ID, ["id"]), t_publish),
    ("retry_social", "Retry social media sending for a published post whose delivery failed.", obj(ID, ["id"]), t_retry),
    ("send_telegram", "Send ONE published main scholarship post to Telegram only (wide thumbnail + long caption), "
     "without re-sending any other platform. Skips if already on Telegram unless force=true (use force only after "
     "removing the old Telegram copy). Jobs and extra-account posts are refused.",
     obj({**ID, "force": {"type": "boolean"}}, ["id"]), t_send_telegram),
    ("send_extra_reel", "Send ONE published extra_image post as a Reel to the extra reel pair only "
     "(api6 StudyAbroadScholarshipsDaily Facebook + api7 @studyabroadscholarshipsdaily Instagram), "
     "without creating a new website post and without re-sending the static image copy or any main/"
     "WhatsApp/X/Telegram/story copy. If either reel account is not connected/enabled, nothing is sent "
     "anywhere. Skips an account that already has the reel unless force=true (use force only after "
     "removing the old reel copy). Main, extra_reel and job posts are refused.",
     obj({**ID, "force": {"type": "boolean"}}, ["id"]), t_send_extra_reel),
    ("post_first_comment", "Post the first comment (the link to the article on the website) under a published post's social copies. "
     "This already happens automatically when a post is published; use this for older posts. Safe to call again "
     "(idempotent) unless force=true.",
     obj({**ID, "platform": {"type": "string", "description": "Only this platform, e.g. facebook."},
          "message": {"type": "string", "description": "Custom comment text instead of the standard link comment."},
          "force": {"type": "boolean", "description": "Post again even if the link comment is already there."},
          "only": {"type": "array", "items": {"type": "string"},
                   "description": "Only these copies, e.g. ['facebook:image','instagram:video']."}}, ["id"]),
     t_first_comment),
    ("list_comments", "List comments people left on the social posts (newest first), with the stored_comment_id needed to reply. "
     "sync=true fetches fresh comments from Zernio first. Filter by status (new, pending, replied, skipped, failed) or by post id.",
     obj({**ID, "status": {"type": "string"}, "sync": {"type": "boolean"}, "limit": {"type": "integer"}}),
     t_list_comments),
    ("reply_comment", "Reply to one social comment as the page/account. Get stored_comment_id from list_comments first.",
     obj({"stored_comment_id": {"type": "integer"}, "message": {"type": "string"}},
         ["stored_comment_id", "message"]), t_reply_comment),
    ("get_analytics", "Website visitor analytics (same numbers as Admin > Analytics): visitors, page views, Apply/official clicks, "
     "daily series, sources, countries, devices, top pages and category interest. days defaults to 30, max 90.",
     obj({"days": {"type": "integer"}}), t_analytics),
    ("get_queue", "Show the queue in order with the expected publish time of each post, and the posts-per-day setting.",
     obj({"limit": {"type": "integer"}}), t_queue),
    ("move_queue_item", "Move a queued post: to top, bottom, up or down.",
     obj({**ID, "to": {"type": "string", "enum": ["top", "bottom", "up", "down"]}}, ["id", "to"]), t_move),
    ("set_posts_per_day", "Set how many queued posts go out each day (1-48, default 8). They are spread evenly from 00:00 German time "
     "(8 = every 3 hours, 12 = every 2 hours).", obj({"count": {"type": "integer"}}, ["count"]), t_per_day),
    ("send_sample_guide", "Send ONE sample-library guide (slug starting 'sample-') to the MAIN social accounts only "
     "(Facebook/Instagram/LinkedIn/Pinterest/Threads as connected), image + hook caption linking to the guide page. "
     "Never jobs/extra/Telegram/TikTok/WhatsApp/X. Per-account dedupe: a repeat call skips accounts already sent. "
     "Caption must stay truthful: sample/fictional applicant, never claim it won a real scholarship. Use {link} for the guide URL.",
     obj({"slug": {"type": "string"}, "caption": {"type": "string"}, "force": {"type": "boolean"}}, ["slug", "caption"]), t_send_sample_guide),
    ("remove_sample_guide", "Remove a sample-guide social post from EVERY account it was sent to "
     "(Facebook/Threads/LinkedIn/Pinterest removable via Zernio; Instagram/TikTok reported as manual-delete).",
     obj({"slug": {"type": "string"}}, ["slug"]), t_remove_sample_guide),
    ("email_campaigns", "List Admin > Email campaigns with counts and pace settings (no recipient addresses).",
     obj({}), t_email_campaigns),
    ("set_email_campaign_pace", "Set a fixed daily sending pace for a campaign for N days (manual_daily_limit until a date), "
     "plus hour cap, chunk size, wait minutes, send delay and sending window hours in the campaign timezone. "
     "Bounce and mail-server throttle guards still pause/halve sending. Returns the campaign list.",
     obj({**ID, "daily_limit": {"type": "integer"}, "days": {"type": "integer"}, "hour_cap": {"type": "integer"},
          "chunk_size": {"type": "integer"}, "wait_min": {"type": "integer"}, "wait_max": {"type": "integer"},
          "send_delay": {"type": "integer"}, "win_start": {"type": "integer"}, "win_end": {"type": "integer"}},
         ["id", "daily_limit"]), t_set_campaign_pace),
]
TOOL_MAP = {name: (desc, schema, fn) for name, desc, schema, fn in TOOLS}
# the category help text needs the live category list, so it is filled in by init()


def call_tool(name, args):
    if name not in TOOL_MAP:
        raise ToolError(f"Unknown tool '{name}'.")
    try:
        result = TOOL_MAP[name][2](args or {})
        return result, False
    except ToolError as e:
        A.db().rollback()
        return {"error": str(e)}, True
    except (ValueError, TypeError) as e:
        A.db().rollback()
        return {"error": f"Invalid input: {e}"}, True


# ------------------------------------------------------------------ MCP + JSON API

JOB_CAPTION = """Job social_text must use EXACTLY this layout, as plain text, with the real facts of the job:
<Company name> is #hiring <Job title> in <City>, <State>
Expected Salary: <only if the career page states it, else leave this line out>
Industry: <industry>
Job Type: <Full Time / Part Time ...> - <On-site / Hybrid / Remote>

Job Requirements:
-<requirement from the career page>
-<6 to 9 such lines: degree, years of experience, skills>
-<a line naming well-known companies of this industry. Write 'is highly preferred' only if the career page says so; otherwise write 'Relevant experience may come from companies such as A, B, C.'>

Comment "Interested" below and we will reply with the application link.

#<City>Jobs #<State>Jobs #<JobTitle> #<Field>
Never put any link in a job's social_text."""

JOB_RULES = ("JOBS: when the user just says 'job' or 'find a new job', research one and publish it right away (action 'now'). It must be located in the United States, posted by the employer within the last 24 hours, and found and verified on the employer's OWN career page. apply_url and official_url must be that career page (or the employer's hiring system), never LinkedIn, Indeed, Glassdoor, ZipRecruiter or another job board. Send job_posted_date exactly as the career page shows it; if the page shows no date, pick another job and never guess. The site sends jobs only to the jobs LinkedIn page. If the user says to delete or remove a posted job, use remove_from_social.\n" + JOB_CAPTION)

INSTRUCTIONS = ("ScholarHunt is a scholarship website. You can read, write, queue and publish posts like the admin. "
                "Call site_overview first. If the image library has unused pairs, take the next ones with next_library_pairs and pass their ids to create_post. Before choosing a new scholarship or job call list_posted and skip anything already there; always call check_duplicate before create_post. Do deep research on the official source before every post, never invent deadlines or eligibility, write at least 400 words per article, use the caption layout from site_overview, for scholarships target the whole world and all categories: "
                "use the official source. Use action 'queue' for scholarships unless the user asks to publish right now. " + JOB_RULES)


def rpc(msg):
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:  # notification: no answer
        return None
    ok = lambda result: {"jsonrpc": "2.0", "id": mid, "result": result}
    if method == "initialize":
        return ok({"protocolVersion": params.get("protocolVersion") or PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "scholarhunt", "version": "1.0"}, "instructions": INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [{"name": n, "description": d, "inputSchema": s} for n, (d, s, _) in TOOL_MAP.items()]})
    if method == "tools/call":
        result, is_error = call_tool(params.get("name"), params.get("arguments"))
        return ok({"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=1, default=str)}], "isError": is_error})
    if method in ("resources/list", "prompts/list"):
        return ok({method.split("/")[0]: []})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


# ------------------------------------------------------------------ OAuth (for the Gemini app)

def _redirect_ok(uri):
    p = urlparse(uri or "")
    return (p.scheme == "https" and p.hostname) or (p.scheme == "http" and p.hostname in ("localhost", "127.0.0.1"))


def _client_uris(client_id):
    """Redirect addresses allowed for a client id, or None."""
    if client_id == STATIC_CLIENT:
        return "any-google"
    c = verify(client_id or "", "client")
    return c["uris"] if c else None


def _static_ok(uri):
    host = urlparse(uri).hostname or ""
    google = host in ("google.com", "googleusercontent.com") or host.endswith((".google.com", ".googleusercontent.com"))
    return _redirect_ok(uri) and (google or host in ("localhost", "127.0.0.1"))


def oauth_error(error, desc, status=400):
    resp = jsonify(error=error, error_description=desc)
    resp.status_code = status
    resp.headers["Cache-Control"] = "no-store"
    return resp


def issue_tokens(extra=None):
    return {"access_token": sign("access", ACCESS_SECONDS), "token_type": "Bearer", "expires_in": ACCESS_SECONDS,
            "refresh_token": sign("refresh", REFRESH_SECONDS), "scope": "scholarhunt"}


def _attempts_ok(con):
    ip = request.remote_addr or "?"
    con.execute("DELETE FROM login_attempts WHERE ts < ?", (int(time.time()) - 600,))
    return con.execute("SELECT COUNT(*) AS n FROM login_attempts WHERE ip=?", (ip,)).fetchone()["n"] < 8


# ------------------------------------------------------------------ registration of routes

def init(app_module):
    global A
    A = app_module
    app = A.app
    # fill the live category list into the tool descriptions
    cats = ", ".join(f"{s} ({n})" for s, n in A.CATEGORIES.items())
    for name in ("create_post", "update_post"):
        d, schema, fn = TOOL_MAP[name]
        schema["properties"]["category"]["description"] = "One of: " + cats

    @app.route("/mcp", methods=["POST", "GET", "DELETE"], endpoint="mcp", strict_slashes=False)
    def mcp():
        if not authorized():
            return unauthorized()
        if request.method != "POST":
            resp = make_response("", 405)
            resp.headers["Allow"] = "POST"
            return resp
        body = request.get_json(silent=True)
        if body is None:
            return jsonify({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}), 400
        batch = body if isinstance(body, list) else [body]
        replies = [r for r in (rpc(m) for m in batch if isinstance(m, dict)) if r is not None]
        if not replies:
            return "", 202
        return jsonify(replies if isinstance(body, list) else replies[0])

    @app.get("/api/tools", endpoint="api_tools")
    def api_tools():
        if not authorized():
            return unauthorized()
        return jsonify(tools=[{"name": n, "description": d, "parameters": s} for n, (d, s, _) in TOOL_MAP.items()])

    @app.post("/api/tools/<name>", endpoint="api_tool")
    def api_tool(name):
        if not authorized():
            return unauthorized()
        if name not in TOOL_MAP:
            abort(404)
        result, is_error = call_tool(name, request.get_json(silent=True) or {})
        return jsonify(result), (400 if is_error else 200)

    # ---- OAuth discovery
    @app.get("/.well-known/oauth-protected-resource", endpoint="oauth_resource")
    @app.get("/.well-known/oauth-protected-resource/mcp", endpoint="oauth_resource_mcp")
    def oauth_resource():
        return jsonify(resource=base_url() + "/mcp", authorization_servers=[base_url()], bearer_methods_supported=["header"],
                       scopes_supported=["scholarhunt"])

    @app.get("/.well-known/oauth-authorization-server", endpoint="oauth_meta")
    @app.get("/.well-known/oauth-authorization-server/mcp", endpoint="oauth_meta_mcp")
    @app.get("/.well-known/openid-configuration", endpoint="oauth_meta_oidc")  # Gemini tries this second
    def oauth_meta():
        b = base_url()
        return jsonify(issuer=b, authorization_endpoint=b + "/oauth/authorize", token_endpoint=b + "/oauth/token",
                       registration_endpoint=b + "/oauth/register", revocation_endpoint=b + "/oauth/revoke", response_types_supported=["code"],
                       grant_types_supported=["authorization_code", "refresh_token"], code_challenge_methods_supported=["S256"],
                       token_endpoint_auth_methods_supported=["none", "client_secret_post"], scopes_supported=["scholarhunt"])

    @app.post("/oauth/register", endpoint="oauth_register")
    def oauth_register():
        body = request.get_json(silent=True) or {}
        uris = body.get("redirect_uris") or []
        if not isinstance(uris, list) or not uris or len(uris) > 5 or not all(_redirect_ok(u) for u in uris):
            return oauth_error("invalid_redirect_uri", "redirect_uris must be 1-5 https (or localhost) addresses.")
        cid = sign("client", 3600 * 24 * 365 * 5, uris=uris)
        resp = jsonify(client_id=cid, client_id_issued_at=int(time.time()), redirect_uris=uris,
                       client_name=str(body.get("client_name") or "AI assistant")[:80], token_endpoint_auth_method="none",
                       grant_types=["authorization_code", "refresh_token"], response_types=["code"])
        resp.status_code = 201
        return resp

    @app.route("/oauth/authorize", methods=["GET", "POST"], endpoint="oauth_authorize")
    def oauth_authorize():
        src = request.form if request.method == "POST" else request.args
        params = {k: src.get(k, "") for k in ("client_id", "redirect_uri", "state", "code_challenge", "code_challenge_method", "response_type", "scope")}
        uris = _client_uris(params["client_id"])
        problem = None
        if uris is None:
            problem = "Unknown app (client_id). Add the connector again in Gemini."
        elif uris == "any-google":
            if not _static_ok(params["redirect_uri"]):
                problem = "This redirect address is not allowed for the shared client."
        elif params["redirect_uri"] not in uris:
            problem = "The redirect address does not match the one the app registered."
        if not problem and (params["response_type"] != "code" or params["code_challenge_method"] != "S256" or not params["code_challenge"]):
            problem = "The app must use the authorization-code flow with PKCE (S256)."
        if problem:
            return render_template("connector_authorize.html", problem=problem, params=params), 400

        def back(**q):
            if params["state"]:
                q["state"] = params["state"]
            sep = "&" if "?" in params["redirect_uri"] else "?"
            return redirect(params["redirect_uri"] + sep + urlencode(q), 302)

        if request.method == "POST":
            if request.form.get("deny"):
                return back(error="access_denied")
            con = A.db()
            if not session.get("admin"):
                if not _attempts_ok(con):
                    return render_template("connector_authorize.html", params=params, error="Too many wrong attempts. Wait 10 minutes."), 429
                if not check_password_hash(A.get_setting(con, "password"), request.form.get("password", "")):
                    con.execute("INSERT INTO login_attempts VALUES(?,?)", (request.remote_addr or "?", int(time.time())))
                    con.commit()
                    return render_template("connector_authorize.html", params=params, error="Wrong admin password."), 403
            code = sign("code", 300, cid=params["client_id"], ru=params["redirect_uri"], cc=params["code_challenge"])
            return back(code=code)
        return render_template("connector_authorize.html", params=params, is_admin=bool(session.get("admin")))

    @app.post("/oauth/token", endpoint="oauth_token")
    def oauth_token():
        f = request.form
        grant = f.get("grant_type")
        if f.get("client_id") == STATIC_CLIENT and f.get("client_secret"):
            stored = A.get_setting(A.db(), "connector_key_hash")
            if not stored or not hmac.compare_digest(key_hash(f["client_secret"]), stored):
                return oauth_error("invalid_client", "Wrong client secret.", 401)
        if grant == "authorization_code":
            c = verify(f.get("code", ""), "code")
            if not c or c["cid"] != f.get("client_id") or c["ru"] != f.get("redirect_uri"):
                return oauth_error("invalid_grant", "The code is wrong or has expired.")
            challenge = _b64(hashlib.sha256((f.get("code_verifier") or "").encode()).digest())
            if not hmac.compare_digest(challenge, c["cc"]):
                return oauth_error("invalid_grant", "PKCE check failed.")
        elif grant == "refresh_token":
            if not verify(f.get("refresh_token", ""), "refresh"):
                return oauth_error("invalid_grant", "The refresh token is wrong or has expired.")
        else:
            return oauth_error("unsupported_grant_type", "Use authorization_code or refresh_token.")
        resp = jsonify(issue_tokens())
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/oauth/revoke", endpoint="oauth_revoke")
    def oauth_revoke():
        # Gemini calls this when the user disconnects the app. Tokens are stateless, so a single token cannot be
        # cancelled; RFC 7009 says to answer 200 anyway. "Sign out everything" in the admin page cuts all tokens.
        resp = make_response("", 200)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ---- admin page
    @app.route("/admin/connector", methods=["GET", "POST"], endpoint="connector_admin")
    @A.admin_required
    def connector_admin():
        con = A.db()
        new_key = None
        if request.method == "POST":
            what = request.form.get("what")
            if what == "new_key":
                new_key = "shc_" + secrets.token_urlsafe(32)
                A.set_setting(con, "connector_key_hash", key_hash(new_key))
                A.set_setting(con, "connector_gen", str(int(_generation(con)) + 1))  # old sessions stop working
                con.commit()
            elif what == "revoke":
                A.set_setting(con, "connector_key_hash", "")
                A.set_setting(con, "connector_gen", str(int(_generation(con)) + 1))
                con.commit()
                A.flash("Connector key removed and every connected assistant signed out.")
            elif what == "gemini":
                key = request.form.get("gemini_api_key", "").strip()
                if key:
                    A.set_setting(con, "gemini_api_key", key)
                if request.form.get("clear_gemini_key"):
                    A.set_setting(con, "gemini_api_key", "")
                A.set_setting(con, "gemini_image_model", request.form.get("gemini_image_model", "").strip())
                con.commit()
                A.flash("Saved.")
            if not new_key:
                return redirect(url_for("connector_admin"))
        return render_template("connector.html", new_key=new_key, mcp_url=base_url() + "/mcp",
                               has_key=bool(A.get_setting(con, "connector_key_hash")),
                               has_gemini=bool(os.environ.get("GEMINI_API_KEY") or A.get_setting(con, "gemini_api_key")),
                               gemini_from_env=bool(os.environ.get("GEMINI_API_KEY")),
                               model=A.get_setting(con, "gemini_image_model"), tools=[(n, d) for n, (d, _, _) in TOOL_MAP.items()])
