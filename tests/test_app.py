"""Run:  python tests/test_app.py   (uses a temporary SQLite file and a fake Zernio).
Against Postgres:  TEST_DATABASE_URL=postgresql://user@host/db python tests/test_app.py   (tables are wiped first)."""
import io, json, os, sys, tempfile, threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ["EMAIL_DNS_CHECK"] = "0"
CALLS = []
GEMINI_CALLS = []
COMMENT_SLUG = "sample-0"
MAILS = []


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def reply(self, code, data):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_GET(self):
        if self.path.startswith("/inbox/comments/"):
            return self.reply(200, {"comments": [
                {"id": "cm1", "message": "Is IELTS required?", "createdTime": datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z", "from": {"username": "ali", "isOwner": False}},
                {"id": "cm2", "message": "Buy followers cheap http://spam.example", "createdTime": datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z", "from": {"username": "bot", "isOwner": False}},
                {"id": "cm3", "message": "our own", "createdTime": datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z", "from": {"username": "us", "isOwner": True}}]})
        if self.path.startswith("/inbox/comments"):
            return self.reply(200, {"data": [{"id": "zp1", "platform": "facebook", "accountId": "k1-facebook",
                                              "content": "Apply: https://x.test/post/" + COMMENT_SLUG, "commentCount": 3}]})
        key = self.headers["Authorization"].split()[1]
        if self.path.startswith("/analytics/daily-metrics") and key != "bad":
            return self.reply(200, {"dailyData": [{"date": datetime.now(timezone.utc).date().isoformat(), "postCount": 2, "platforms": {"facebook": 2},
                                                   "metrics": {"impressions": 1200, "reach": 800, "likes": 40, "comments": 5, "shares": 3, "saves": 2, "clicks": 9, "views": 300}}],
                                    "platformBreakdown": [{"platform": "facebook", "postCount": 2, "impressions": 1000, "reach": 700, "likes": 30, "comments": 5, "shares": 3, "saves": 2, "clicks": 9, "views": 100},
                                                          {"platform": "threads", "postCount": 1, "impressions": 200, "reach": 100, "likes": 10, "comments": 0, "shares": 0, "saves": 0, "clicks": 0, "views": 200}],
                                    "totals": {"postCount": 2, "impressions": 1200, "reach": 800, "likes": 40, "comments": 5, "shares": 3, "saves": 2, "clicks": 9, "views": 300}})
        if self.path.startswith("/accounts/follower-stats") and key != "bad":
            return self.reply(200, {"accounts": [{"platform": "facebook", "username": "scholarhunt", "currentFollowers": 1500, "growth": 25,
                                                  "history": [{"date": "2026-12-01", "followers": 1475}, {"date": "2026-12-15", "followers": 1500}]}]})
        if key == "bad":
            return self.reply(401, {"error": "Invalid API key"})
        self.reply(200, {"accounts": [{"_id": f"{key}-{p}", "platform": p, "username": "u"}
                                      for p in ("facebook", "twitter", "youtube")]})

    def do_PUT(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.reply(200, {})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if ":generateContent" in self.path:
            GEMINI_CALLS.append(json.loads(body))
            txt = json.loads(body)["contents"][0]["parts"][0]["text"]
            if "visa" in txt.lower():
                return self.reply(200, {"candidates": [{"content": {"parts": [{"text": json.dumps({"category": "question", "reply": "Yes, a visa is guaranteed!", "confident": False})}]}}]})
            out = {"category": "spam", "reply": "", "confident": False} if "spam.example" in txt else \
                {"category": "question", "reply": "IELTS is not stated in the listing. Please check the official link.", "confident": True}
            return self.reply(200, {"candidates": [{"content": {"parts": [{"text": json.dumps(out)}]}}]})
        if self.path.startswith("/webhooks/settings"):
            CALLS.append(("webhook", json.loads(body)))
            return self.reply(200, {"success": True, "webhook": {"_id": "wh1"}})
        if self.path.startswith("/inbox/comments/"):
            CALLS.append(("comment-reply", json.loads(body), self.headers.get("Idempotency-Key")))
            return self.reply(200, {"success": True, "data": {"commentId": "r1"}})
        if self.path.startswith("/emails"):  # fake Resend
            MAILS.append((self.path, self.headers["Authorization"], json.loads(body)))
            return self.reply(200, {"data": []})
        base = f"http://127.0.0.1:{self.server.server_port}"
        if self.path.endswith("/presign"):
            return self.reply(200, {"uploadUrl": base + "/up", "publicUrl": "https://cdn.test/a.jpg"})
        if self.path.endswith("/retry"):
            CALLS.append(("retry", self.path))
            return self.reply(200, {"post": {"_id": "z2"}, "platformResults": [{"platform": "facebook", "status": "published"}]})
        key = self.headers["Authorization"].split()[1]
        CALLS.append(("create", key, json.loads(body), self.headers["Idempotency-Key"]))
        if key == "k2":
            return self.reply(207, {"post": {"_id": "z2", "status": "partial"},
                                    "platformResults": [{"platform": "facebook", "status": "failed", "error": "boom"}]})
        self.reply(201, {"post": {"_id": "z1", "platforms": [{"platform": "facebook", "status": "published"}]}})


server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ["ZERNIO_BASE_URL"] = f"http://127.0.0.1:{server.server_port}"
os.environ["GEMINI_BASE_URL"] = f"http://127.0.0.1:{server.server_port}"
os.environ["RESEND_BASE_URL"] = f"http://127.0.0.1:{server.server_port}"
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"
os.environ["SCHOLARHUNT_DATA"] = tempfile.mkdtemp()
os.environ["CRON_SECRET"] = "cron-test-secret"
if os.environ.get("TEST_DATABASE_URL"):
    import psycopg
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as pg:
        for t in ("posts", "api_keys", "deliveries", "subscribers", "settings", "media", "login_attempts", "comments"):
            pg.execute(f"DROP TABLE IF EXISTS {t}")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as A
import richtext
from PIL import Image

c = A.app.test_client()
import designer as DZ
_buf = io.BytesIO(); Image.new('RGB', (400, 200), (0, 36, 125)).save(_buf, 'PNG'); _png_bytes = io.BytesIO(_buf.getvalue())


def token():
    c.get("/subscribe")
    with c.session_transaction() as s:
        return s["csrf"]


def png():
    b = io.BytesIO()
    Image.new("RGB", (954, 510), "navy").save(b, "PNG")
    b.seek(0)
    return (b, "a.png")


def new_post(title, action, social="<h2>Head</h2><ul><li>One</li><li>Two</li></ul>"):
    r = c.post("/admin/new", data={"csrf": token(), "title": title, "category": "phd-scholarships", "action": action,
                                   "content_html": '<h2 style="color:#ff0000;font-size:30px">Hi</h2><script>bad()</script><ul><li>x</li></ul>',
                                   "social_html": social, "fancy": "1", "thumb": png(), "social_image": png()})
    assert r.status_code == 200, r.get_data(as_text=True)


def one(sql, *args):
    con = A.connect()
    try:
        return con.execute(sql, args).fetchone()
    finally:
        con.close()


assert c.get("/admin").status_code == 302
assert c.post("/admin/login", data={"username": "admin", "password": "admin999"}).status_code == 400  # no CSRF
c.post("/admin/login", data={"csrf": token(), "username": "admin", "password": "nope"})
assert c.get("/admin").status_code == 302
c.post("/admin/login", data={"csrf": token(), "username": "admin", "password": "admin999"})
assert c.get("/admin").status_code == 200
for url in ["/", "/category/conferences", "/category/internships", "/post/sample-0", "/page/about-us", "/subscribe", "/admin/new", "/admin/settings", "/?partial=1"]:
    assert c.get(url).status_code == 200, url

for key in ("k1", "k2", "bad"):
    c.post("/admin/settings", data={"csrf": token(), "what": "add_key", "api_key": key, "label": key})
assert one("SELECT COUNT(*) n FROM api_keys")["n"] == 2

# images live in the database and are served with long cache headers
thumb = one("SELECT thumb FROM posts WHERE slug='sample-0'")["thumb"]
r = c.get("/media/" + thumb)
assert r.status_code == 200 and r.mimetype == "image/jpeg" and "immutable" in r.headers["Cache-Control"]
assert Image.open(io.BytesIO(r.data)).size == (954, 510)
assert c.get("/media/nope.jpg").status_code == 404
assert "Sample: Doctoral" in c.get("/?q=doctoral").get_data(as_text=True)  # search ignores case

new_post("Now Post", "now", "<h2>Head</h2><ul><li><p>One</p></li><li>Two</li></ul><p>" + "word " * 100 + "</p>")
creates = [x for x in CALLS if x[0] == "create"]
# picture to every account, plus an Instagram/Facebook story copy (here: facebook) per key
stories = [x for x in creates if any(p.get("platformSpecificData", {}).get("contentType") == "story" for p in x[2]["platforms"])]
assert sorted(x[1] for x in stories) == ["k1", "k2"] and all({p["platform"] for p in x[2]["platforms"]} == {"facebook"} for x in stories)
# story picture: the 4:5 card is padded whole onto a 9:16 canvas, edges (incl. corners) intact
_card = Image.new("RGB", (1080, 1350), "white")
for _x in (0, 1079):
    for _y in range(1350):
        _card.putpixel((_x, _y), (255, 0, 0))
_buf = io.BytesIO(); _card.save(_buf, "JPEG", quality=95)
_story = Image.open(io.BytesIO(A.story_image(_buf.getvalue())))
assert _story.size == (1080, 1920)
assert _story.getpixel((41, 960))[0] > 200 and _story.getpixel((1038, 960))[0] > 200  # card edges inside safe margins, not cropped
assert _story.getpixel((540, 960)) == (255, 255, 255)  # card centred inside the canvas
creates = [x for x in creates if x not in stories]
assert sorted(x[1] for x in creates) == ["k1", "k2"]
payload = creates[0][2]
assert payload["publishNow"] and {p["platform"] for p in payload["platforms"]} == {"facebook", "twitter"}
assert "• One\n• Two" in payload["content"], payload["content"]
tw = [p for p in payload["platforms"] if p["platform"] == "twitter"][0]
assert sum(map(A.zernio._units, tw["customContent"])) <= 280
html = one("SELECT content_html h FROM posts WHERE title='Now Post'")["h"]
assert "color: #ff0000" in html and "font-size: 30px" in html and "bad()" not in html

np_ = one("SELECT thumb, social_image FROM posts WHERE title='Now Post'")
assert one("SELECT COUNT(*) n FROM media WHERE name IN (?,?)", np_["thumb"], np_["social_image"])["n"] == 2
pid = one("SELECT id FROM posts WHERE title='Now Post'")["id"]
c.post(f"/admin/post/{pid}/retry", data={"csrf": token()})
assert [x[0] for x in CALLS].count("create") == 4 and [x[0] for x in CALLS].count("retry") == 2  # no duplicates (2 picture + 2 story, k2 partial retried for each)

# queue: 8 slots per Berlin day by default (00:00, 03:00 ...), never on the day it was added, FIFO
assert A.slot_minutes(8) == [0, 180, 360, 540, 720, 900, 1080, 1260] and A.slot_minutes(12)[:3] == [0, 120, 240]
for t in ("Q1", "Q2", "Q3", "R1", "R2"):
    new_post(t, "queue")
today = datetime.now(A.BERLIN).replace(hour=0, minute=0, second=0, microsecond=0)
at = lambda days, h, m=0: (today + timedelta(days=days)).replace(hour=h, minute=m)
title = lambda i: one("SELECT title FROM posts WHERE id=?", i)["title"] if i else None
assert A.run_due_queue(at(0, 23)) is None            # added today: not before tomorrow
assert title(A.run_due_queue(at(1, 0))) == "Q1"       # slot 1 at 00:00
assert A.run_due_queue(at(1, 0, 5)) is None           # same slot, nothing more
assert A.run_due_queue(at(1, 2, 59)) is None
assert title(A.run_due_queue(at(1, 3))) == "Q2"       # slot 2 at 03:00
assert title(A.run_due_queue(at(1, 23))) == "Q3"      # a missed slot is caught up
assert A.run_due_queue(at(1, 23, 59)) is None
assert title(A.run_due_queue(at(3, 5))) == "R1"       # new day starts again from slot 1
assert A.run_due_queue(at(3, 5, 10)) is None          # catching up keeps half a slot between posts
assert title(A.run_due_queue(at(3, 6, 31))) == "R2"
r = c.post("/admin/queue-settings", data={"csrf": token(), "per_day": "0"}, follow_redirects=True)
assert "whole number from 1 to 48" in r.get_data(as_text=True) and A.queue_per_day(A.connect()) == 8
r = c.post("/admin/queue-settings", data={"csrf": token(), "per_day": "12"}, follow_redirects=True)
assert "12 posts per day" in r.get_data(as_text=True) and "02:00" in r.get_data(as_text=True)
assert one("SELECT value FROM settings WHERE key='queue_per_day'")["value"] == "12"

# ---------------------------------------------------------------- Gemini connector (MCP + OAuth)
import base64, hashlib, re as _re
from urllib.parse import urlparse, parse_qs

assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401  # needs a key
r = c.post("/admin/connector", data={"csrf": token(), "what": "new_key"})
KEY = _re.search(r"shc_[A-Za-z0-9_\-]+", r.get_data(as_text=True)).group(0)
H = {"Authorization": "Bearer " + KEY}
assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Authorization": "Bearer nope"}).status_code == 401


def rpc(method, params=None, headers=None, id=1):
    headers = headers or H
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}}, headers=headers)
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def tool(name, args=None, headers=None):
    headers = headers or H
    res = rpc("tools/call", {"name": name, "arguments": args or {}}, headers)["result"]
    return json.loads(res["content"][0]["text"]), res["isError"]


init = rpc("initialize", {"protocolVersion": "2025-03-26"})["result"]
assert init["serverInfo"]["name"] == "scholarhunt" and "tools" in init["capabilities"]
assert c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=H).status_code == 202
names = {t["name"] for t in rpc("tools/list", None, H)["result"]["tools"]}
assert {"create_post", "check_duplicate", "list_posts", "set_posts_per_day", "get_queue", "delete_post"} <= names

tool("set_posts_per_day", {"count": 8})
ov, err = tool("site_overview")
assert not err and ov["posts_per_day"] == 8 and ov["daily_times"].startswith("00:00, 03:00, 06:00")

CARD = {"heading": "Chevening Scholarships 2027/2028",
        "facts": [{"label": "Degree level", "value": "Master's Degree"}, {"label": "Host country", "value": "United Kingdom"},
                  {"label": "Open to all nationalities", "value": "No. Only citizens of eligible countries can apply"},
                  {"label": "Application fee", "value": "None"}], "deadline": "5 November 2026"}
out, err = tool("create_post", {"title": "Chevening Scholarships 2027/2028", "category": "BS MS Scholarships",
                                "content_html": "<h2>About</h2><p>Fully funded.</p><script>bad()</script>",
                                "official_url": "https://www.chevening.org/scholarships/", "apply_url": "https://application.chevening.org/",
                                "card": CARD})
assert not err and out["created"] and out["action"] == "queue", out
cid = out["id"]
row = one("SELECT * FROM posts WHERE id=?", cid)
assert row["status"] == "queued" and row["category"] == "bs-ms-scholarships" and "bad()" not in row["content_html"]
assert row["official_url"].startswith("https://www.chevening") and "chevening" in row["social_html"].lower()
assert Image.open(io.BytesIO(c.get(f"/media/{row['thumb']}").data)).size == (1280, 720)
assert Image.open(io.BytesIO(c.get(f"/media/{row['social_image']}").data)).size == (1080, 1350)

# the post keeps its design, so the website draws the thumbnail as sharp SVG
assert row["design"] and DZ.design_svg_for(row).startswith("<svg") and "Chevening" in DZ.design_svg_for(row)
FULL = {"heading": "University of Sydney RTP Scholarship 2027", "intro": "Applications are open.", "deadline": "18 December 2026",
        "facts": [{"label": "Host Country", "value": "Australia"}], "benefits": ["Stipend"], "fields": ["Law", "Music"]}
out, err = tool("create_post", {"title": "University of Sydney RTP Scholarship 2027", "category": "bs-ms-scholarships",
                                "content_html": "<p>x</p>", "official_url": "https://sydney.edu.au/", "apply_url": "https://sydney.edu.au/apply",
                                "card": FULL})
assert not err, out
frow = one("SELECT * FROM posts WHERE id=?", out["id"])
assert "Stipend" in frow["design"]
out2, err = tool("update_post", {"id": out["id"], "card": {"deadline": "1 March 2027"}})  # only the sent fields change
assert not err, out2
frow2 = one("SELECT * FROM posts WHERE id=?", out["id"])
assert "1 March 2027" in frow2["design"] and "Stipend" in frow2["design"] and frow2["thumb"] != frow["thumb"]
assert one("SELECT COUNT(*) n FROM media WHERE name=?", frow["thumb"])["n"] == 0  # old pictures are removed
bad, err = tool("create_post", {"title": "Another One 2027", "category": "bs-ms-scholarships", "content_html": "<p>x</p>",
                                "card": {"heading": "X", "thumb_template": "nope"}})
assert err and "no saved" in bad["error"], bad
tl, err = tool("list_design_templates")
assert not err and tl["templates"] == []

# admin designer page
designer_page = c.get("/admin/designer")
assert designer_page.status_code == 200 and b"Extra Accounts Design" in designer_page.data
assert c.get(f"/admin/designer?post={out['id']}").status_code == 200
H2 = {"X-CSRF": token()}
spec_body = {"spec": FULL, "themes": {"thumb": {"title": "#ff0000"}}}
pv = c.post("/admin/designer/preview", json=spec_body, headers=H2).get_json()
assert pv["thumb"].startswith("<svg") and "#FF0000" in pv["thumb"] and pv["social"].startswith("<svg")
extra = c.post("/admin/designer/extra-preview", json=spec_body, headers=H2)
assert extra.status_code == 200 and extra.mimetype == "image/png"
assert Image.open(io.BytesIO(extra.data)).size == (1240, 1620)
import extra_flyer as EF
_short = EF.extra_accounts_flyer(FULL)
_long = EF.extra_accounts_flyer({**FULL, "title": "A Very Long Scholarship Title " * 3,
    "intro": "Detailed introduction. " * 12,
    "key_details": [{"label": f"Detail {i}:", "value": "A long value that wraps across the flyer width " * 2} for i in range(8)],
    "benefits": ["A detailed benefit that wraps across the flyer width " * 2] * 6,
    "fields": ["A long field of study name " * 2] * 8})
assert _short.size == _long.size == (1240, 1620)
assert EF.extra_reel_frame(_short).size == (1080, 1920)
# logo has a safe top margin and content/landmark reaches near the bottom
assert _short.convert("L").point(lambda p: 255 if p < 245 else 0).getbbox()[1] >= 36
assert _short.convert("L").point(lambda p: 255 if p < 245 else 0).getbbox()[3] >= 1540
dl = c.post("/admin/designer/render", json={**spec_body, "layout": "social", "scale": 2}, headers=H2)
assert dl.status_code == 200 and Image.open(io.BytesIO(dl.data)).size == (2160, 2700)
tpl = c.post("/admin/designer/template", json={"layout": "thumb", "name": "Red titles", "theme": {"title": "#ff0000"}}, headers=H2).get_json()
assert tpl["templates"][0]["name"] == "Red titles"
assert c.post("/admin/designer/default", json={"layout": "thumb", "id": tpl["id"]}, headers=H2).status_code == 200
tl, _ = tool("list_design_templates")
assert tl["templates"][0]["name"] == "Red titles" and tl["templates"][0]["is_default"]
out3, err = tool("create_post", {"title": "Third Design 2027", "category": "bs-ms-scholarships", "content_html": "<p>x</p>",
                                 "card": {"heading": "Third Design 2027"}})
assert not err and "#FF0000" in one("SELECT design FROM posts WHERE id=?", out3["id"])["design"]  # default template used
up = c.post("/admin/designer/upload", data={"file": (_png_bytes, "f.png")},
            headers=H2, content_type="multipart/form-data").get_json()
assert up["image"] and up["image_ar"] == 2.0, up
ap = c.post("/admin/designer/apply", json={**spec_body, "post": out["id"]}, headers=H2).get_json()
assert ap.get("ok"), ap
assert c.post(f"/admin/designer/template/{tpl['id']}/delete", json={}, headers=H2).status_code == 200
assert one("SELECT COUNT(*) n FROM design_templates")["n"] == 0

dup, err = tool("create_post", {"title": "Chevening Scholarship 2027/2028 for Master's", "category": "bs-ms-scholarships",
                                "content_html": "<p>again</p>", "card": CARD})
assert err and "already exists" in dup["error"] and one("SELECT COUNT(*) n FROM posts WHERE title LIKE 'Chevening%'")["n"] == 1
chk, _ = tool("check_duplicate", {"title": "Something else entirely", "apply_url": "https://application.chevening.org"})
assert chk["already_posted"] and chk["similar_posts"][0]["id"] == cid  # same apply link, even with a different title
chk, _ = tool("check_duplicate", {"title": "Chevening Scholarships 2026/2027"})
assert not chk["already_posted"]  # a new year is a new post
lst, _ = tool("list_posts", {"query": "cheven", "status": "queued"})
assert lst["total_matching"] == 1 and lst["posts"][0]["id"] == cid
assert tool("create_post", {"title": "No image post", "category": "conferences", "content_html": "Plain text paragraph.\n\nSecond one."})[0]["created"]
assert tool("create_post", {"title": "Bad", "category": "nonsense", "content_html": "<p>x</p>"})[1]
assert tool("create_post", {"title": "Bad link", "category": "conferences", "content_html": "<p>x</p>", "apply_url": "javascript:x"})[1]

q, _ = tool("get_queue")
assert q["queued_total"] >= 2 and q["queue"][-1]["position"] == q["queued_total"]
assert tool("move_queue_item", {"id": cid, "to": "bottom"})[0]["moved"]
assert tool("get_queue")[0]["queue"][-1]["id"] == cid
pd, _ = tool("set_posts_per_day", {"count": 12})
assert pd["posts_per_day"] == 12 and pd["daily_times_berlin"].startswith("00:00, 02:00, 04:00")
assert tool("set_posts_per_day", {"count": 99})[1]
tool("set_posts_per_day", {"count": 8})

up, err = tool("update_post", {"id": cid, "title": "Chevening 2027 Master's", "official_url": "https://example.org/x"})
assert not err and one("SELECT title, official_url FROM posts WHERE id=?", cid)["official_url"] == "https://example.org/x"
assert tool("get_post", {"id": cid})[0]["content_html"].startswith("<h2>")
d, err = tool("delete_post", {"id": cid})
assert err and "confirm" in d["error"] and one("SELECT COUNT(*) n FROM posts WHERE id=?", cid)["n"] == 1
assert tool("delete_post", {"id": cid, "confirm": True})[0]["deleted"] and one("SELECT COUNT(*) n FROM posts WHERE id=?", cid)["n"] == 0
n_calls = [x[0] for x in CALLS].count("create")
pub, err = tool("create_post", {"title": "Publish me now", "category": "internships", "content_html": "<p>x</p>", "action": "now", "card": {"heading": "Publish me now"}})
assert not err and one("SELECT status FROM posts WHERE id=?", pub["id"])["status"] == "published"
assert [x[0] for x in CALLS].count("create") == n_calls + 4  # picture + story, to both Zernio keys

# plain JSON API with the same key
assert c.get("/api/tools").status_code == 401 and len(c.get("/api/tools", headers=H).get_json()["tools"]) == len(names)
assert c.post("/api/tools/list_posts", json={"limit": 2}, headers=H).get_json()["returned"] == 2

# AI image prompt needs a Gemini key: a clear message, nothing created
nk, err = tool("create_post", {"title": "AI picture", "category": "conferences", "content_html": "<p>x</p>", "image_prompt": "a campus"})
assert err and "Gemini API key" in nk["error"] and one("SELECT COUNT(*) n FROM posts WHERE title='AI picture'")["n"] == 0
# pictures by link must be public
assert tool("create_post", {"title": "Local pic", "category": "conferences", "content_html": "<p>x</p>", "image_url": "http://127.0.0.1/a.png"})[1]

# ---- image library: upload many pictures, Gemini takes the next pair, used ones get a tick
def lib_upload(name, size, kind="auto"):
    b = io.BytesIO()
    Image.new("RGB", size, "teal").save(b, "PNG")
    b.seek(0)
    return c.post("/admin/library/upload", data={"file": (b, "blob.png"), "filename": name, "kind": kind},
                  headers={"X-CSRF": token()}, content_type="multipart/form-data").get_json()


WIDE, SQ = (1200, 640), (1080, 1080)
assert c.post("/admin/library/upload", data={"file": (io.BytesIO(b"x"), "a.png"), "filename": "a.png"},
              content_type="multipart/form-data").status_code == 400  # needs the CSRF header
for name, size, kind, label in (("Chevening thumbnail.png", WIDE, "thumb", "Chevening"), ("Chevening social.png", SQ, "social", "Chevening"),
                                ("DAAD_thumb.png", WIDE, "thumb", "DAAD"), ("DAAD_social_media.png", SQ, "social", "DAAD"),
                                ("Fulbright.png", WIDE, "thumb", "Fulbright"), ("Fulbright (1).png", SQ, "social", "Fulbright"),
                                ("Lonely thumbnail.png", WIDE, "thumb", "Lonely")):
    r = lib_upload(name, size)
    assert r["ok"] and r["kind"] == kind and r["label"] == label, (name, r)
assert lib_upload("Chevening thumbnail.png", WIDE).get("skipped")          # same file twice: skipped
assert c.post("/admin/library/upload", data={"file": (io.BytesIO(b"not a picture"), "n.txt"), "filename": "notes.txt"},
              headers={"X-CSRF": token()}, content_type="multipart/form-data").get_json()["ok"] is False  # not a picture
assert lib_upload("Forced.png", WIDE, "social")["kind"] == "social"         # batch choice beats the shape
c.post("/admin/library/%d/delete" % one("SELECT id FROM library WHERE filename='Forced.png'")["id"], data={"csrf": token()})
assert A.library.parse_filename("Chevening social media (2).JPG") == ("Chevening", "social")
lib_media = one("SELECT media, preview FROM library WHERE filename='DAAD_thumb.png'")
assert Image.open(io.BytesIO(c.get("/media/" + lib_media["media"]).data)).size == WIDE        # public address
assert max(Image.open(io.BytesIO(c.get("/media/" + lib_media["preview"]).data)).size) <= 360  # small preview
for url in ("/admin/library", "/admin/library?show=unused", "/admin/library?show=used"):
    assert c.get(url).status_code == 200, url
assert A.library.counts(A.connect()) == {"pairs_ready": 3, "unused": 7, "used": 0, "total": 7}

nx, err = tool("next_library_pairs", {"count": 2})
assert not err and nx["pairs_ready_in_total"] == 3 and [p["scholarship"] for p in nx["pairs"]] == ["Chevening", "DAAD"]
assert [x["filename"] for x in nx["pictures_without_partner"]] == ["Lonely thumbnail.png"]
assert nx["pairs"][0]["thumb_url"].startswith("http://localhost/media/")
assert tool("site_overview")[0]["image_library"]["pairs_ready"] == 3
p1 = nx["pairs"][0]
mk = lambda title, **kw: tool("create_post", {"title": title, "category": "bs-ms-scholarships", "content_html": "<p>Body</p>", **kw})
assert mk("Lib bad kind", thumb_image_id=p1["social_image_id"], social_image_id=p1["thumb_image_id"])[1]   # kinds swapped
assert mk("Lib one only", thumb_image_id=p1["thumb_image_id"])[1]
assert mk("Lib both", thumb_image_id=p1["thumb_image_id"], social_image_id=p1["social_image_id"], card={"heading": "x"})[1]
assert one("SELECT COUNT(*) n FROM posts WHERE title LIKE 'Lib %'")["n"] == 0 and A.library.counts(A.connect())["used"] == 0
res, err = mk("Chevening Library Scholarship", thumb_image_id=p1["thumb_image_id"], social_image_id=p1["social_image_id"])
assert not err and res["library_pairs_left"] == 2 and sorted(res["library_pictures_used"]) == sorted([p1["thumb_image_id"], p1["social_image_id"]])
post = one("SELECT thumb, social_image FROM posts WHERE id=?", res["id"])
assert post["thumb"] != one("SELECT media FROM library WHERE id=?", p1["thumb_image_id"])["media"]  # the post owns a copy
assert Image.open(io.BytesIO(c.get("/media/" + post["thumb"]).data)).size == WIDE
assert one("SELECT used_post_id FROM library WHERE id=?", p1["thumb_image_id"])["used_post_id"] == res["id"]
again, err = mk("Chevening again", thumb_image_id=p1["thumb_image_id"], social_image_id=p1["social_image_id"])
assert err and "already used" in again["error"]
assert [p["scholarship"] for p in tool("next_library_pairs", {"count": 5})[0]["pairs"]] == ["DAAD", "Fulbright"]  # next ones, no repeat
li = tool("list_library_images")[0]
assert li["matching"] == 5 and all(not x["used"] for x in li["images"])
used = tool("list_library_images", {"status": "used"})[0]
assert used["matching"] == 2 and used["images"][0]["used_in_post"]["title"] == "Chevening Library Scholarship"
assert "✓ Used" in c.get("/admin/library").get_data(as_text=True)
# a post's own pictures survive when the library picture is removed, and the library survives when the post is deleted
c.post("/admin/library/clear-used", data={"csrf": token()})
assert A.library.counts(A.connect())["total"] == 5 and one("SELECT COUNT(*) n FROM media WHERE name=?", post["thumb"])["n"] == 1
c.post(f"/admin/post/{res['id']}/delete", data={"csrf": token()})
assert one("SELECT COUNT(*) n FROM media WHERE name=?", post["thumb"])["n"] == 0
# use the next pair on an existing post
daad = tool("next_library_pairs", {"count": 1})[0]["pairs"][0]
up, err = tool("update_post", {"id": pub["id"], "thumb_image_id": daad["thumb_image_id"], "social_image_id": daad["social_image_id"]})
assert not err and A.library.counts(A.connect())["used"] == 2
# admin buttons: un-tick, switch kind, rename a scholarship, delete
tid = daad["thumb_image_id"]
c.post(f"/admin/library/{tid}/unused", data={"csrf": token()})
assert one("SELECT used_at FROM library WHERE id=?", tid)["used_at"] is None
c.post(f"/admin/library/{tid}/kind", data={"csrf": token()})
assert one("SELECT kind FROM library WHERE id=?", tid)["kind"] == "social"
c.post(f"/admin/library/{tid}/kind", data={"csrf": token()})
c.post(f"/admin/library/{tid}/rename", data={"csrf": token(), "label": "DAAD Germany"})
assert {r["label"] for r in A.connect().execute("SELECT label FROM library WHERE id IN (?,?)", (tid, daad["social_image_id"])).fetchall()} == {"DAAD Germany"}
assert c.post(f"/admin/library/{tid}/delete", data={"csrf": token()}).status_code == 302
assert one("SELECT COUNT(*) n FROM media WHERE name=?", lib_media["media"])["n"] == 0
# an older database without the table gets it on start-up
con = A.connect()
con.execute("DROP TABLE library")
con.commit()
A.migrate(con)
assert con.execute("SELECT COUNT(*) n FROM library").fetchone()["n"] == 0
con.close()

# OAuth: discovery -> register -> authorize (PKCE) -> token -> use -> refresh -> sign everything out
assert c.get("/.well-known/oauth-protected-resource").get_json()["authorization_servers"]
meta = c.get("/.well-known/oauth-authorization-server").get_json()
assert meta["code_challenge_methods_supported"] == ["S256"] and meta["token_endpoint"].endswith("/oauth/token")
www = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).headers["WWW-Authenticate"]
assert "resource_metadata" in www
reg = c.post("/oauth/register", json={"redirect_uris": ["https://gemini.google.com/cb"], "client_name": "Gemini"})
assert reg.status_code == 201
client_id = reg.get_json()["client_id"]
assert c.post("/oauth/register", json={"redirect_uris": ["ftp://x"]}).status_code == 400
verifier = "v" * 50
challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
P = {"client_id": client_id, "redirect_uri": "https://gemini.google.com/cb", "state": "st1", "code_challenge": challenge,
     "code_challenge_method": "S256", "response_type": "code"}
oc = app_client = A.app.test_client()  # a browser that is not logged in as admin
page = oc.get("/oauth/authorize", query_string=P)
assert page.status_code == 200 and "Admin password" in page.get_data(as_text=True)
with oc.session_transaction() as s:
    s["csrf"] = "tok"
bad = oc.post("/oauth/authorize", data={**P, "csrf": "tok", "password": "wrong"})
assert bad.status_code == 403
bad2 = oc.get("/oauth/authorize", query_string={**P, "redirect_uri": "https://evil.example/cb"})
assert bad2.status_code == 400
ok = oc.post("/oauth/authorize", data={**P, "csrf": "tok", "password": "admin999"})
assert ok.status_code == 302 and ok.headers["Location"].startswith("https://gemini.google.com/cb?")
qs = parse_qs(urlparse(ok.headers["Location"]).query)
assert qs["state"] == ["st1"]
tk = oc.post("/oauth/token", data={"grant_type": "authorization_code", "code": qs["code"][0], "client_id": client_id,
                                    "redirect_uri": P["redirect_uri"], "code_verifier": "w" * 50})
assert tk.status_code == 400  # wrong PKCE verifier
tk = oc.post("/oauth/token", data={"grant_type": "authorization_code", "code": qs["code"][0], "client_id": client_id,
                                    "redirect_uri": P["redirect_uri"], "code_verifier": verifier})
assert tk.status_code == 200, tk.get_data(as_text=True)
tokens = tk.get_json()
OH = {"Authorization": "Bearer " + tokens["access_token"]}
assert tool("site_overview", headers=OH)[1] is False
assert oc.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}).status_code == 200
assert oc.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": tokens["access_token"]}).status_code == 400
c.post("/admin/connector", data={"csrf": token(), "what": "revoke"})
assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=OH).status_code == 401
assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=H).status_code == 401
assert c.get("/admin/connector").status_code == 200

# Gemini compatibility checks: discovery fallback, revoke endpoint, strict Google redirect hosts, /mcp/ slash
oidc = c.get("/.well-known/openid-configuration").get_json()
assert oidc["authorization_endpoint"].endswith("/oauth/authorize") and oidc["revocation_endpoint"].endswith("/oauth/revoke")
assert c.post("/oauth/revoke", data={"token": "x"}).status_code == 200
assert c.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401  # reaches the endpoint (needs auth)
SP = {**P, "client_id": "scholarhunt-gemini"}
for ok_uri in ("https://oauth-redirect.googleusercontent.com/r/abc", "https://gemini.google.com/cb"):
    assert oc.get("/oauth/authorize", query_string={**SP, "redirect_uri": ok_uri}).status_code == 200, ok_uri
for bad_uri in ("https://evilgoogle.com/cb", "https://evilgoogleusercontent.com/cb", "https://google.com.evil.example/cb"):
    assert oc.get("/oauth/authorize", query_string={**SP, "redirect_uri": bad_uri}).status_code == 400, bad_uri

# designer copes with long text and many rows
long_spec = {"title": "A very long scholarship name " * 4, "intro": "word " * 200,
             "facts": [{"label": f"Label {i}", "value": "word " * 40} for i in range(7)],
             "key_details": [{"label": f"Label {i}", "value": "word " * 40} for i in range(9)],
             "benefits": ["benefit " * 30] * 9, "fields": ["field " * 10] * 20, "deadline": "Rolling"}
for lay, size in ((DZ.THUMB, (1280, 720)), (DZ.SOCIAL, (1080, 1350))):
    assert DZ.render(lay, long_spec).size == size
    assert DZ.svg(lay, long_spec).startswith("<svg")
assert DZ.unpack(DZ.pack({"title": "T"})) is not None and DZ.unpack("not json") is None
assert "<script" not in DZ.svg(DZ.THUMB, {"title": "<script>x</script> & co"})

# deleting a post removes its images too; no stray rows are left behind
c.post(f"/admin/post/{pid}/delete", data={"csrf": token()})
assert one("SELECT COUNT(*) n FROM media WHERE name IN (?,?)", np_["thumb"], np_["social_image"])["n"] == 0
assert one("SELECT COUNT(*) n FROM posts WHERE id=?", pid)["n"] == 0

# the daily cron endpoint only answers to Vercel's secret
assert c.get("/api/cron/queue").status_code == 401
assert c.get("/api/cron/queue", headers={"Authorization": "Bearer wrong"}).status_code == 401
assert c.get("/api/cron/queue", headers={"Authorization": "Bearer cron-test-secret"}).status_code == 200

# the Test queue button: reports on the runner and the queue, publishes nothing
assert c.post("/admin/queue-test", data={"csrf": token()}).status_code == 200  # logged in
r = c.post("/admin/queue-test", data={"csrf": token()})
html = r.get_data(as_text=True)
assert "Queue runner last called just now" in html and "CRON_SECRET is set" in html and "post(s) in the queue" in html, html[-3000:]
before = one("SELECT COUNT(*) n FROM posts WHERE status='published'")["n"]
c.post("/admin/queue-test", data={"csrf": token()})
assert one("SELECT COUNT(*) n FROM posts WHERE status='published'")["n"] == before
assert {k for k, in [(x[0],) for x in A.queue_check()]} <= {"ok", "warn", "bad"}
c2 = A.app.test_client()
assert c2.post("/admin/queue-test", data={"csrf": "x"}).status_code == 400  # not logged in / no csrf

assert richtext.to_plain("<ol start='3'><li>a</li><li>b</li></ol>") == "3. a\n4. b"
assert richtext.to_plain("<h2>Ab</h2>") == "𝗔𝗯" and richtext.to_plain("<h2>Ab</h2>", False) == "Ab"
assert "javascript" not in richtext.sanitize('<a href="javascript:x()">a</a><img src=x onerror=y>')
c.post("/admin/remove-samples", data={"csrf": token()})
assert one("SELECT COUNT(*) n FROM posts WHERE slug LIKE 'sample-%'")["n"] == 0
assert one("SELECT COUNT(*) n FROM media WHERE name LIKE 'sample-%'")["n"] == 0

# a post titled like a sample must survive "remove samples"
new_post("Sample A real one", "queue")
c.post("/admin/remove-samples", data={"csrf": token()})
assert one("SELECT COUNT(*) n FROM posts WHERE title='Sample A real one'")["n"] == 1

# editing: a new picture replaces the old one in the database
row = one("SELECT id, thumb, social_image FROM posts WHERE title='Sample A real one'")
r = c.post(f"/admin/edit/{row['id']}", data={"csrf": token(), "title": "Sample A real one", "category": "phd-scholarships",
          "content_html": "<p>x</p>", "social_html": "<p>x</p>", "thumb": png()})
assert r.status_code == 200, r.get_data(as_text=True)
after = one("SELECT thumb, social_image FROM posts WHERE id=?", row["id"])
assert after["thumb"] != row["thumb"] and after["social_image"] == row["social_image"]
assert one("SELECT COUNT(*) n FROM media WHERE name=?", row["thumb"])["n"] == 0
assert one("SELECT COUNT(*) n FROM media WHERE name=?", row["social_image"])["n"] == 1

# comments: public form under the author box, admin sees emails and replies
slug = one("SELECT slug FROM posts WHERE status='published' LIMIT 1")["slug"]
pc = A.app.test_client()
pc.get("/subscribe")
with pc.session_transaction() as s:
    tok = s["csrf"]
page = pc.get(f"/post/{slug}").get_data(as_text=True)
assert "Leave a Comment" in page and page.index("About the author") < page.index("Leave a Comment")
cm = {"csrf": tok, "comment": "Great <b>post</b>", "name": "Ali", "email": "ali@example.com", "website": "ali.dev", "notify": "1"}
assert pc.post(f"/post/{slug}/comment", data={**cm, "csrf": "x"}).status_code == 400
assert pc.post(f"/post/{slug}/comment", data={**cm, "email": "bad"}).status_code == 302
assert one("SELECT COUNT(*) n FROM comments")["n"] == 0
assert pc.post(f"/post/{slug}/comment", data={**cm, "hp": "spam"}).status_code == 302
assert one("SELECT COUNT(*) n FROM comments")["n"] == 0
assert pc.post(f"/post/{slug}/comment", data=cm).status_code == 302
row = one("SELECT * FROM comments")
assert row["email"] == "ali@example.com" and row["website"] == "https://ali.dev"
assert one("SELECT COUNT(*) n FROM subscribers WHERE email='ali@example.com'")["n"] == 1
page = pc.get(f"/post/{slug}").get_data(as_text=True)
assert "1 Comment" in page and "&lt;b&gt;post&lt;/b&gt;" in page and "ali@example.com" not in page
assert pc.get("/admin/comments").status_code == 302  # visitors cannot open the inbox
adm = c.get("/admin/comments").get_data(as_text=True)
assert "ali@example.com" in adm and "Great" in adm
assert pc.post(f"/admin/comments/{row['id']}/reply", data={"csrf": tok, "reply": "x"}).status_code == 302
assert one("SELECT reply FROM comments")["reply"] == ""
c.post(f"/admin/comments/{row['id']}/reply", data={"csrf": token(), "reply": "Thanks Ali!"})
assert "Thanks Ali!" in pc.get(f"/post/{slug}").get_data(as_text=True)
c.post(f"/admin/comments/{row['id']}/delete", data={"csrf": token()})
assert one("SELECT COUNT(*) n FROM comments")["n"] == 0

# emailing subscribers through Resend
import re as _re
con = A.connect()
for em in ("a@example.com", "b@example.com"):
    con.execute("INSERT INTO subscribers(email, created_at, confirmed_at) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                (em, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
con.commit()
con.close()
r = c.post("/admin/new", data={"csrf": token(), "title": "Mail Test Scholarship", "category": "phd-scholarships",
                               "action": "queue", "content_html": "<p>Fully funded <b>PhD</b> in Geneva for everyone.</p>",
                               "social_html": "<p>x</p>", "fancy": "1", "thumb": png(), "social_image": png()})
mail_id = one("SELECT id FROM posts WHERE title='Mail Test Scholarship'")["id"]
del MAILS[:]
os.environ["RESEND_API_KEY"] = "re_test"
con = A.connect(); A.set_setting(con, "public_url", "https://example.test"); con.commit(); con.close()
# double opt-in: a new address only joins after clicking the link in the confirmation mail
con = A.connect()
con.execute("INSERT INTO subscribers(email, created_at) VALUES('pending@example.com','2026-01-01T00:00:00+00:00')")
con.commit(); con.close()
del MAILS[:]
r = pc.post("/subscribe", data={"csrf": tok, "email": "new@example.com"}, follow_redirects=True)
assert "You&#39;ve got mail!" in r.get_data(as_text=True) or "You've got mail!" in r.get_data(as_text=True)
assert len(MAILS) == 1 and MAILS[-1][0] == "/emails" and MAILS[-1][2]["to"] == ["new@example.com"]
assert "html" not in MAILS[-1][2] and "/confirm?e=" in MAILS[-1][2]["text"]
assert one("SELECT confirmed_at FROM subscribers WHERE email='new@example.com'")["confirmed_at"] is None
pc.post("/subscribe", data={"csrf": tok, "email": "new@example.com"})
assert len(MAILS) == 1  # no second confirmation mail within 5 minutes
link = _re.search(r"https://example.test(/confirm\?e=\S+)", MAILS[-1][2]["text"]).group(1)
assert pc.get("/confirm?e=new@example.com&t=bad").status_code == 404
assert "is confirmed" in pc.get(link).get_data(as_text=True)
assert one("SELECT confirmed_at FROM subscribers WHERE email='new@example.com'")["confirmed_at"] is not None
del MAILS[:]
r = c.post(f"/admin/post/{mail_id}/now", data={"csrf": token()}, follow_redirects=True)
assert "Emailed 4 subscriber(s)." in r.get_data(as_text=True), _re.findall(r"Published[^<]*", r.get_data(as_text=True))
path, auth, items = MAILS[-1]
assert path == "/emails/batch" and auth == "Bearer re_test" and len(items) == 4
assert "pending@example.com" not in [i["to"][0] for i in items]
m = [i for i in items if i["to"] == ["a@example.com"]][0]
assert m["from"] == "Umair from ScholarHunt <admin@scholarhunt.site>" and m["to"] == ["a@example.com"]
assert m["subject"] == "Mail Test Scholarship" and "Fully funded PhD in Geneva" in m["text"]
assert m.get("html") and "<img" not in m["html"] and "<table" not in m["html"] and "https://example.test/post/" in m["html"] and "https://example.test/post/" in m["text"]  # plain mail
unsub = _re.search(r"https://example.test(/unsubscribe\?e=\S+)", m["text"]).group(1)
rich = A.mailer.build(dict(one("SELECT * FROM posts WHERE id=?", mail_id)), A.CATEGORIES, "https://example.test", "a@example.com", "s", "rich")
assert "/media/" not in rich[1] and "script" not in rich[1].lower()
# the same post is never emailed twice automatically, and the button only finishes what is missing
c.post(f"/admin/post/{mail_id}/email", data={"csrf": token()})
assert len(MAILS) == 1
# unsubscribe link: needs a valid token, GET only asks, POST removes (no CSRF, as mail apps do)
assert pc.get("/unsubscribe?e=a@example.com&t=bad").status_code == 404
assert "Yes, unsubscribe" in pc.get(unsub).get_data(as_text=True)
assert one("SELECT COUNT(*) n FROM subscribers WHERE email='a@example.com'")["n"] == 1
assert "unsubscribed" in pc.post(unsub).get_data(as_text=True)
assert one("SELECT COUNT(*) n FROM subscribers WHERE email='a@example.com'")["n"] == 0
# admin test email, and the switch to turn emailing off
c.post("/admin/settings", data={"csrf": token(), "what": "test_email", "to": "me@example.com"})
assert MAILS[-1][0] == "/emails" and MAILS[-1][2]["to"] == ["me@example.com"]
con = A.connect(); A.set_setting(con, "email_on_publish", "0"); con.commit(); con.close()
new_post("Quiet Post", "now")
assert len(MAILS) == 2
del os.environ["RESEND_API_KEY"]

# without Resend, subscriber mail falls back to the Admin > Email SMTP account
SMTP_SENT = []
class FakeSMTP:
    def send_message(self, msg): SMTP_SENT.append(msg)
    def quit(self): pass
_real_smtp_connect = A.emailcenter.smtp_connect
A.emailcenter.smtp_connect = lambda c: FakeSMTP()
con = A.connect()
for k, v in (("mail_smtp_host", "mail.example.test"), ("mail_username", "admin@example.test"),
             ("mail_password", "secret"), ("mail_from_email", "admin@example.test"),
             ("mail_from_name", "ScholarHunt"), ("email_on_publish", "1")):
    A.set_setting(con, k, v)
con.commit(); con.close()
assert A.mail_ready(A.connect())
new_post("SMTP Fallback Post", "now")
assert SMTP_SENT and all(m["Subject"] == "SMTP Fallback Post" for m in SMTP_SENT), [m["Subject"] for m in SMTP_SENT]
assert "b@example.com" in [m["To"] for m in SMTP_SENT]
A.emailcenter.smtp_connect = _real_smtp_connect

# invisible SEO: description, canonical, structured data, sitemap, robots, noindex for private pages
home = pc.get("/").get_data(as_text=True)
assert '<meta name="description"' in home and 'rel="canonical" href="https://example.test/"' in home
assert '"@type": "WebSite"' in home and '"SearchAction"' in home and "<title>Fully Funded Scholarships 2027 for International Students - ScholarHunt" in home
assert "https://" in _re.search(r'"sameAs": \[(.*?)\]', home).group(1)  # real social links go in schema
art = pc.get(f"/post/{slug}").get_data(as_text=True)
assert 'property="og:type" content="article"' in art and '"@type": "Article"' in art and 'og:description' in art
assert '"dateModified":' in art  # content updates signal freshness to Google
_faq = A.faq_schema("<h2>FAQs</h2><p><strong>Is it fully funded?</strong> Yes, tuition and stipend are covered fully. "
                    "<strong>Can I apply online?</strong> Yes, through the official portal before the deadline.</p>"
                    "<h2>Also Check</h2><p>Other links</p>")
assert _faq and _faq["@type"] == "FAQPage" and len(_faq["mainEntity"]) == 2
assert A.faq_schema("<p>No questions here at all.</p>") is None  # no invented FAQ schema
assert art.count('property="og:title"') == 1 and art.count('property="og:image"') == 1
rb = pc.get("/robots.txt")
assert rb.mimetype == "text/plain" and "Sitemap: https://example.test/sitemap.xml" in rb.get_data(as_text=True)
sm = pc.get("/sitemap.xml").get_data(as_text=True)
assert "https://example.test/post/" in sm and "/category/internships" in sm and "sample-" not in sm and "/admin" not in sm
assert "noindex" in pc.get("/subscribe").headers.get("X-Robots-Tag", "") and "noindex" in pc.get("/?q=abc").headers.get("X-Robots-Tag", "")
assert "X-Robots-Tag" not in pc.get("/").headers
# AdSense readiness: ad code only on content pages, never on forms/search/admin;
# category pages carry a real intro, guides label the fictional example applicant.
assert "adsbygoogle" in home and "adsbygoogle" in art
assert "adsbygoogle" not in pc.get("/subscribe").get_data(as_text=True)
assert "adsbygoogle" not in pc.get("/?q=abc").get_data(as_text=True)
assert "adsbygoogle" not in pc.get("/no-such-page-xyz").get_data(as_text=True)
# Google Analytics 4 (G-WL4WJGTWCW) rides the same content-only placement as
# AdSense, with Consent Mode defaults denied in the EEA/UK/CH.
assert "G-WL4WJGTWCW" in home and "G-WL4WJGTWCW" in art
assert "analytics_storage':'denied'" in home
assert "G-WL4WJGTWCW" not in pc.get("/subscribe").get_data(as_text=True)
assert "G-WL4WJGTWCW" not in pc.get("/?q=abc").get_data(as_text=True)
assert "G-WL4WJGTWCW" not in pc.get("/no-such-page-xyz").get_data(as_text=True)
assert "G-WL4WJGTWCW" not in pc.get("/admin/login").get_data(as_text=True)
assert "Google Analytics" in pc.get("/page/privacy-policy").get_data(as_text=True)

# Admin > Google dashboard: admin-only, noindex, honest setup-pending state
# (no service-account key in tests -> no invented Google numbers).
assert pc.get("/admin/google").status_code == 302
google_page = c.get("/admin/google")
assert google_page.status_code == 200
assert "noindex" in google_page.headers.get("X-Robots-Tag", "")
google_html = google_page.get_data(as_text=True)
assert "G-WL4WJGTWCW" in google_html and "Not connected yet" in google_html
assert "sc-domain:scholarhunt.site" in google_html
assert "Active users now" not in google_html  # nothing faked before setup
c.post("/admin/google/settings", data={"csrf": token(), "what": "save_key",
                                       "service_account_json": "{not a key"})
assert "Not connected yet" in c.get("/admin/google").get_data(as_text=True)
cat = pc.get("/category/internships").get_data(as_text=True)
assert "checked against the official source" in cat
assert "fictional example applicant" in pc.get("/guides/how-to-write-a-scholarship-cv").get_data(as_text=True)
assert "Engr. Umair Hassan" in pc.get("/page/about-us").get_data(as_text=True)
# GSC cleanup: utility endpoints must not surface as Other 4xx; truncated old
# post slugs redirect only to an unambiguous live post.
share_id = one("SELECT id FROM posts WHERE slug=?", slug)["id"]
share_get = pc.get(f"/share/{share_id}")
assert share_get.status_code == 301 and share_get.headers["Location"].endswith(f"/post/{slug}")
assert "noindex" in share_get.headers.get("X-Robots-Tag", "")
click_get = pc.get("/t/click")
assert click_get.status_code == 410 and "noindex" in click_get.headers.get("X-Robots-Tag", "")
assert pc.get(f"/post/{slug[:-4]}").status_code == 301

# smaller image copies for phones, image sizes and link names (no visible change)
thumb = one("SELECT thumb FROM posts WHERE status='published' AND slug NOT LIKE 'sample-%' LIMIT 1")["thumb"]
orig = pc.get(f"/media/{thumb}").data
small = pc.get(f"/media/{thumb}?w=480")
assert small.mimetype == "image/jpeg" and Image.open(io.BytesIO(small.data)).width == 480 and len(small.data) < len(orig)
assert pc.get(f"/media/{thumb}?w=960").data == orig and pc.get(f"/media/{thumb}?w=123").data == orig  # small or unknown sizes: original
assert "immutable" in small.headers["Cache-Control"]
home = pc.get("/").get_data(as_text=True)
card = home[home.index('class="card"'):]
assert 'srcset="' in card and 'width="318" height="170"' in card and "aria-label=" in card
first = card[card.index("<img"):card.index(">", card.index("<img"))]
assert 'fetchpriority="high"' in first and "lazy" not in first
assert "loading=\"lazy\"" in card[card.index("<img", card.index("<img") + 10):]

# too many wrong passwords locks the form, even with the right one (stored in the database, not in memory)
for _ in range(8):
    c.post("/admin/login", data={"csrf": token(), "username": "admin", "password": "bad"})
c.post("/admin/logout", data={"csrf": token()})
c.post("/admin/login", data={"csrf": token(), "username": "admin", "password": "admin999"})
assert c.get("/admin").status_code == 302
# visitor analytics: counted on the server, no cookies, no IP stored; own visits, bots and Do Not Track are skipped
_con = A.connect(); _con.execute("DELETE FROM login_attempts"); _con.commit(); _con.close()  # the lock-out test above
c.post("/admin/login", data={"csrf": token(), "username": "admin", "password": "admin999"})
assert c.get("/admin").status_code == 200
av = A.app.test_client()
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"
def visit(path, client=av, ua=UA, **headers):
    return client.get(path, headers={"User-Agent": ua, "X-Vercel-IP-Country": "PK", "X-Vercel-IP-City": "Lahore",
                                     "Accept-Language": "ur-PK,ur;q=0.9", **headers})
_con = A.connect(); _con.execute("DELETE FROM visits"); _con.commit(); _con.close()
PS = one("SELECT slug FROM posts WHERE status='published' AND apply_url<>'' ORDER BY id LIMIT 1") or one("SELECT slug FROM posts WHERE status='published' ORDER BY id LIMIT 1")
PS = PS["slug"]
before = one("SELECT COUNT(*) n FROM visits")["n"]
visit("/", Referer="https://l.facebook.com/")
visit("/post/" + PS, Referer="https://www.google.com/search?q=x")
visit("/category/internships")
visit("/", Referer="http://localhost/post/" + PS)  # click inside the site: not a new source
visit("/", ua="Mozilla/5.0 (compatible; Googlebot/2.1)")
visit("/", DNT="1")
visit("/?partial=1")
visit("/admin/login")
assert c.get("/post/" + PS).status_code == 200  # the logged-in admin is not counted
assert one("SELECT COUNT(*) n FROM visits")["n"] == before + 4
row = one("SELECT * FROM visits WHERE path=? AND source='Google'", "/post/" + PS)
assert row["country"] == "PK" and row["city"] == "Lahore" and row["device"] == "Mobile" and row["os"] == "iOS" \
    and row["browser"] == "Safari" and row["lang"] == "ur" and len(row["vid"]) == 20 and "127.0.0.1" not in str(dict(row))
assert one("SELECT source FROM visits WHERE path='/' ORDER BY id LIMIT 1")["source"] == "Facebook"
assert one("SELECT COUNT(*) n FROM visits WHERE path='/' AND source=''")["n"] == 1
slug = PS
assert av.post("/t/click", data={"k": "apply", "p": "/post/" + slug}, headers={"User-Agent": UA}).status_code == 204
av.post("/t/click", data={"k": "evil", "p": "/post/" + slug}, headers={"User-Agent": UA})
av.post("/t/click", data={"k": "apply", "p": "/post/no-such-post"}, headers={"User-Agent": UA})
assert one("SELECT COUNT(*) n FROM visits WHERE kind='apply'")["n"] == 1
assert av.get("/admin/analytics").status_code == 302  # admin only
for rng in ("1", "7", "30", "90", "bogus"):
    page_ = c.get("/admin/analytics?range=" + rng)
    assert page_.status_code == 200, rng
html_ = c.get("/admin/analytics?range=7").get_data(as_text=True)
assert "Pakistan" in html_ and "Facebook" in html_ and "Google" in html_ and "Mobile" in html_ and "iOS" in html_ \
    and "Clicked Apply Now" in html_ and "Urdu" in html_ and "Internships" in html_
rep = A.analytics.report(A.connect(), 7)
assert rep["visitors"] == 1 and rep["views"] == 4 and rep["apply"] == 1 and rep["returning"] == 0
con_ = A.connect()  # a visitor seen on an earlier day counts as returning; rows past the keep limit are deleted
con_.execute("INSERT INTO visits(ts, day, vid, kind, path) VALUES('2020-01-01T00:00:00+00:00','2020-01-01','old','view','/')")
con_.execute("INSERT INTO visits(ts, day, vid, kind, path) VALUES(?,?,?,'view','/')", (A.now_utc().isoformat(), A.datetime.now(A.BERLIN).date().isoformat(), row["vid"]))
con_.commit()
assert A.analytics.report(con_, 7)["returning"] == 0
A.analytics.purge(con_)
assert con_.execute("SELECT COUNT(*) n FROM visits WHERE vid='old'").fetchone()["n"] == 0
con_.close()
c.post("/admin/analytics/clear", data={"csrf": token()})
assert one("SELECT COUNT(*) n FROM visits")["n"] == 0
assert "Do Not Track" in av.get("/page/privacy-policy").get_data(as_text=True)

# reel video: the post's picture + the active sound, sent to the ticked platforms as a second post
import subprocess, video as VID
_snd = os.path.join(tempfile.mkdtemp(), "tone.mp3")
subprocess.run([VID.ffmpeg(), "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=6", _snd], check=True)
assert av.get("/admin/video").status_code == 302 and c.get("/admin/video").status_code == 200
n_before = len(CALLS)
new_post("No Sound Post", "now")
assert not [x for x in CALLS[n_before:] if x[0] == "create" and x[2]["mediaItems"][0]["type"] == "video"
            and not any(p.get("platformSpecificData", {}).get("contentType") == "story" for p in x[2]["platforms"])]  # no sound: no reel video (story video has its own music)
bad = c.post("/admin/video/sound", data={"csrf": token(), "sound": (io.BytesIO(b"not audio"), "x.mp3")}, content_type="multipart/form-data")
assert one("SELECT COUNT(*) n FROM sounds")["n"] == 0
c.post("/admin/video/sound", data={"csrf": token(), "sound": (open(_snd, "rb"), "tone.mp3")}, content_type="multipart/form-data")
snd = one("SELECT id, seconds FROM sounds")
assert snd and 5 < snd["seconds"] < 7 and A.get_setting(A.connect(), "video_sound") == str(snd["id"])
c.post("/admin/video/platforms", data={"csrf": token(), "p_facebook": "1", "p_youtube": "1"})
assert A.video.platforms(A.connect()) == {"facebook", "youtube"}
n_before = len(CALLS)
new_post("Video Post", "now")
vids = [x for x in CALLS[n_before:] if x[0] == "create" and x[2]["mediaItems"][0]["type"] == "video"
        and not any(p.get("platformSpecificData", {}).get("contentType") == "story" for p in x[2]["platforms"])]
assert sorted(x[1] for x in vids) == ["k1", "k2"], CALLS[n_before:]
pl = {p["platform"]: p for p in vids[0][2]["platforms"]}
assert set(pl) == {"facebook", "youtube"} and pl["facebook"]["platformSpecificData"] == {"contentType": "reel"} \
    and pl["youtube"]["platformSpecificData"]["title"] == "Video Post"
imgs = [x for x in CALLS[n_before:] if x[0] == "create" and x[2]["mediaItems"][0]["type"] == "image"
        and not any(p.get("platformSpecificData", {}).get("contentType") == "story" for p in x[2]["platforms"])]
assert {p["platform"] for p in imgs[0][2]["platforms"]} == {"facebook", "twitter"}  # the picture still goes everywhere
vid = one("SELECT id FROM posts WHERE title='Video Post'")["id"]
assert one("SELECT COUNT(*) n FROM video_deliveries WHERE post_id=?", vid)["n"] == 2
assert "(video)" in c.get("/admin").get_data(as_text=True)
mp4 = c.get(f"/admin/video/preview/{vid}.mp4")
assert mp4.status_code == 200 and mp4.mimetype == "video/mp4" and mp4.data[4:8] == b"ftyp"
probe = subprocess.run([VID.ffmpeg(), "-i", "-", "-f", "null", "-"], input=mp4.data, capture_output=True).stderr.decode()
img_size = Image.open(io.BytesIO(bytes(one("SELECT data FROM media WHERE name=(SELECT social_image FROM posts WHERE id=?)", vid)["data"]))).size
assert "Video: h264" in probe and f"{img_size[0]}x{img_size[1]}" in probe, probe[-600:]  # same size as the picture
assert "Audio: aac" in probe
assert av.get(f"/admin/video/preview/{vid}.mp4").status_code == 302
c.post("/admin/video/platforms", data={"csrf": token()})  # everything unticked = videos off
assert A.video.platforms(A.connect()) == set()
c.post(f"/admin/video/sound/{snd['id']}/delete", data={"csrf": token()})
assert one("SELECT COUNT(*) n FROM sounds")["n"] == 0

# jobs: own category, NOW HIRING design, Apply Now button at the top of the post
import designer as DZJ
assert "jobs" in A.CATEGORIES and list(A.CATEGORIES)[-1] == "jobs" and "Jobs" in c.get("/").get_data(as_text=True)
r = c.post("/admin/connector", data={"csrf": token(), "what": "new_key"})
KEY2 = _re.search(r"shc_[A-Za-z0-9_\-]+", r.get_data(as_text=True)).group(0)
H2 = {"Authorization": "Bearer " + KEY2}
_con = A.connect()  # flags are downloaded from flagcdn.com: keep this test offline by storing one up front
_con.execute("INSERT INTO media(name, data) VALUES(?,?)", ("flag-us.jpg", A.designer.to_jpeg(Image.new("RGB", (90, 60), "green"))))
_con.commit(); _con.close()
job = c.post("/api/tools/create_post", headers=H2, json={
    "title": "AI / Machine Learning Engineer (Entry Level) at Saudi Recruitment Firm", "category": "jobs", "action": "queue",
    "social_text": "Acme is #hiring Analyst in Austin, Texas", "job_posted_date": A.now_utc().date().isoformat(),
    "content_html": "<h2>Overview</h2><p>Entry level AI role.</p>", "apply_url": "https://example.com/apply", "official_url": "https://example.com",
    "card": {"heading": "Artificial Intelligence / Machine Learning Engineer (Entry Level)", "company": "Saudi Recruitment Firm",
             "location": "Austin, Texas", "salary": "SAR 10,000 - 18,000 / month", "job_type": "Full-time", "country": "United States",
             "country_code": "us", "deadline": "31 December 2026"}})
assert job.status_code == 200 and job.get_json().get("created"), job.get_data(as_text=True)
jrow = one("SELECT * FROM posts WHERE category='jobs'")
jspec = DZJ.unpack(jrow["design"])[0]
assert jspec["kind"] == "job" and jspec["company"] == "Saudi Recruitment Firm" and jspec["country"] == "United States" and jspec["image"]
jpage = c.get("/post/" + jrow["slug"]).get_data(as_text=True)
assert "NOW HIRING" in jpage and jpage.index('class="cta cta-top"') < jpage.index('class="content"') and "Saudi Recruitment Firm" in jpage
assert "NOW HIRING" in DZJ.svg(DZJ.THUMB, jspec) and DZJ.render(DZJ.SOCIAL, jspec).size == (1080, 1350)
auto = c.post("/api/tools/create_post", headers=H2, json={"title": "Data Analyst at Acme", "category": "jobs", "content_html": "<p>x</p>",
    "action": "queue", "apply_url": "https://careers.acme.test/1", "social_text": "Acme is #hiring Analyst in Austin, Texas", "job_posted_date": A.now_utc().date().isoformat()}).get_json()
assert auto["created"] and DZJ.unpack(one("SELECT design FROM posts WHERE id=?", auto["id"])["design"])[0]["kind"] == "job"
assert "cta-top" not in c.get("/post/sample-0").get_data(as_text=True)
assert c.get("/admin/designer?post=%d" % jrow["id"]).status_code == 200 and c.get("/category/jobs").status_code == 200

# jobs stay out of Latest, storage page works
home_ = c.get("/").get_data(as_text=True)
latest_ = home_.split('id="latest"')[1].split("</section>")[0] if 'id="latest"' in home_ else ""
assert jrow["slug"] not in latest_
import app as _A
with _A.app.app_context():
    _A.db().execute("UPDATE posts SET status='published', published_at=COALESCE(published_at, '2026-12-12 10:00:00') WHERE category='jobs'")
    _A.db().commit()
    _p, _ = _A.published()
    assert all(r["category"] != "jobs" for r in _p) and any(r["category"] == "jobs" for r in _A.published("jobs")[0])
assert av.get("/admin/storage").status_code == 302
st_ = c.get("/admin/storage").get_data(as_text=True)
assert "Storage" in st_ and "used of 512 MB" in st_ and "Unused pictures" in st_
assert c.post("/admin/storage/limit", data={"csrf": token(), "limit_mb": "1024"}).status_code == 302
assert "used of 1024 MB" in c.get("/admin/storage").get_data(as_text=True)
assert c.post("/admin/storage/clean", data={"csrf": token()}).status_code == 302

# AI comment manager
COMMENT_SLUG = PS
import socialcomments as SC
assert av.get("/admin/social-insights").status_code == 302  # admin only
_si = c.get("/admin/social-insights?range=7&refresh=1").get_data(as_text=True)
assert "Social insights" in _si and "2,400" in _si and "Threads" in _si and "1,500" in _si and "si-chart" in _si, "social insights page"
assert c.get("/admin/social-insights?range=bogus").status_code == 200
assert av.get("/admin/social-comments").status_code == 302
assert c.get("/admin/social-comments").status_code == 200
with A.app.app_context():
    con_ = A.db()
    con_.execute("DELETE FROM api_keys"); con_.execute("INSERT INTO api_keys(label, api_key, accounts) VALUES('Zernio key','k1',?)",
        (json.dumps([{"id": "k1-facebook", "platform": "facebook", "name": "u"}]),)); con_.commit()
r_ = c.post("/admin/social-comments/settings", data={"csrf": token(), "gemini_api_key": "bad key!", "comment_mode": "approve"})
assert "Gemini API key" in c.get("/admin/social-comments").get_data(as_text=True) and one("SELECT value FROM settings WHERE key='gemini_api_key'") is None
GK = "AIzaSyTESTTESTTESTTESTTESTTESTTEST12345"
c.post("/admin/social-comments/settings", data={"csrf": token(), "gemini_api_key": GK, "comment_mode": "approve", "gemini_model": "gemini-flash-latest", "comment_daily_limit": "5"})
page_ = c.get("/admin/social-comments").get_data(as_text=True)
assert GK not in page_ and "ends in 2345" in page_
c.post("/admin/social-comments/sync", data={"csrf": token()})
assert one("SELECT COUNT(*) n FROM social_comments")["n"] == 2  # the owner's own comment is ignored
q_ = one("SELECT * FROM social_comments WHERE comment_id='cm1'")
assert q_["status"] == "pending" and "IELTS" in q_["reply"] and q_["post_id"], dict(q_)
assert one("SELECT status FROM social_comments WHERE comment_id='cm2'")["status"] == "skipped"
sent_prompt = GEMINI_CALLS[0]["contents"][0]["parts"][0]["text"]
assert "ali" not in sent_prompt and "Title:" in sent_prompt  # the commenter's name is not sent, the listing is
assert not any(x[0] == "comment-reply" for x in CALLS)  # approve mode: nothing is posted yet
c.post("/admin/social-comments/%d/send" % q_["id"], data={"csrf": token(), "reply": "Please check the official link."})
rep_ = [x for x in CALLS if x[0] == "comment-reply"]
assert rep_ and rep_[0][1]["commentId"] == "cm1" and rep_[0][1]["accountId"] == "k1-facebook" and one("SELECT status FROM social_comments WHERE id=?", q_["id"])["status"] == "replied"
c.post("/admin/social-comments/sync", data={"csrf": token()})  # nothing new: no duplicates
assert one("SELECT COUNT(*) n FROM social_comments")["n"] == 2
# automatic mode answers a confident question by itself
c.post("/admin/social-comments/settings", data={"csrf": token(), "comment_mode": "auto", "comment_daily_limit": "5"})
_c = A.connect(); _c.execute("DELETE FROM social_comments WHERE comment_id='cm1'"); _c.commit(); _c.close()
c.post("/admin/social-comments/sync", data={"csrf": token()})
assert one("SELECT status FROM social_comments WHERE comment_id='cm1'")["status"] == "replied"
# not sure -> a safe standard answer is sent by itself (never a guess)
_c = A.connect(); _c.execute("DELETE FROM social_comments WHERE comment_id='cm1'"); _c.execute("UPDATE social_comments SET message='x'"); _c.commit(); _c.close()
# the daily limit stops Gemini
with A.app.app_context():
    con_ = A.db(); A.set_setting(con_, "comment_daily_limit", "1"); con_.commit()
    assert SC.day_budget_left(con_) <= 0
# an unsure Gemini answer becomes the standard pointer, sent automatically; a slow first model falls back to the next
with A.app.app_context():
    con_ = A.db()
    con_.execute("INSERT INTO social_comments(key_id, account_id, platform, zpost_id, comment_id, message, status, post_id, caption, updated_at) VALUES("
                 "(SELECT id FROM api_keys LIMIT 1), 'k1-facebook', 'facebook', 'zp1', 'cm9', 'Will I get a visa?', 'new', 0, 'x', '')"); con_.commit()
    row_ = con_.execute("SELECT * FROM social_comments WHERE comment_id='cm9'").fetchone()
    assert SC.draft(con_, row_) == "replied"
    r9 = con_.execute("SELECT * FROM social_comments WHERE comment_id='cm9'").fetchone()
    assert r9["status"] == "replied" and "guaranteed" not in r9["reply"] and r9["reply"].startswith("Thanks for your comment!")
    con_.execute("DELETE FROM social_comments WHERE comment_id='cm9'"); con_.commit()
    import requests as _rq
    _real = _rq.post; _seen = []
    def _flaky(url, **kw):
        _seen.append(url)
        if len(_seen) == 1:
            raise _rq.exceptions.ReadTimeout("slow")
        return _real(url, **kw)
    SC.requests.post = _flaky
    try:
        assert SC.ask_gemini(con_, "Is IELTS required?", "listing", [])[0] == "question" and len(_seen) == 2 and _seen[0] != _seen[1]
    finally:
        SC.requests.post = _real
# new-style Gemini keys contain dots
c.post("/admin/social-comments/settings", data={"csrf": token(), "gemini_api_key": "AQ.FakeKeyForTestsOnly-0123456789abcdefghij", "comment_mode": "auto", "comment_daily_limit": "50"})
assert one("SELECT value FROM settings WHERE key='gemini_api_key'")["value"].startswith("AQ.")
# instant replies: register the webhook, then a signed event answers within the request
import hmac as _h, hashlib as _hl
with A.app.app_context():
    con_ = A.db(); A.set_setting(con_, "public_url", "https://scholarhunt.test"); con_.commit()
c.post("/admin/social-comments/instant", data={"csrf": token()})
wh_ = [x for x in CALLS if x[0] == "webhook"]
assert wh_ and wh_[0][1]["events"] == ["comment.received"] and wh_[0][1]["url"] == "https://scholarhunt.test/api/zernio/webhook"
secret_ = one("SELECT value FROM settings WHERE key='zernio_webhook_secret'")["value"]
_c = A.connect(); _c.execute("DELETE FROM social_comments"); _c.commit(); _c.close()
evt = json.dumps({"id": "e1", "event": "comment.received", "account": {"accountId": "k1-facebook"}, "post": {"id": "zp1", "content": "x /post/" + PS}}).encode()
assert c.post("/api/zernio/webhook", data=evt, headers={"X-Zernio-Signature": "0" * 64}).status_code == 401
n_rep = len([x for x in CALLS if x[0] == "comment-reply"])
assert c.post("/api/zernio/webhook", data=evt, headers={"X-Zernio-Signature": _h.new(secret_.encode(), evt, _hl.sha256).hexdigest()}).status_code == 204
assert one("SELECT status FROM social_comments WHERE comment_id='cm1'")["status"] == "replied" and len([x for x in CALLS if x[0] == "comment-reply"]) == n_rep + 1
# the delayed delivery call: draft, wait, reply with the @name, on Facebook too
SC.REPLY_DELAY = 0
_c = A.connect()
for cid_, plat_ in (("dl1", "instagram"), ("dl2", "facebook")):
    _c.execute("INSERT INTO social_comments(key_id, account_id, platform, zpost_id, comment_id, author, handle, message, status, post_id, caption, updated_at) VALUES("
               "(SELECT id FROM api_keys LIMIT 1), 'k1-facebook', ?, 'zp1', ?, 'Ali K', 'ali_k', 'Is IELTS required?', 'new', 0, 'x', '')", (plat_, cid_))
_c.commit()
ids_ = {r["comment_id"]: r["id"] for r in _c.execute("SELECT id, comment_id FROM social_comments WHERE comment_id IN ('dl1','dl2')")}
_c.close()
assert c.post("/api/zernio/deliver", data=json.dumps({"id": ids_["dl1"]}), headers={"X-Signature": "0" * 64}).status_code == 401
before_ = len([x for x in CALLS if x[0] == "comment-reply"])
for cid_ in ("dl1", "dl2", "dl1"):  # the third call is a duplicate and must do nothing
    body_ = json.dumps({"id": ids_[cid_]}).encode()
    assert c.post("/api/zernio/deliver", data=body_, headers={"X-Signature": _h.new(secret_.encode(), body_, _hl.sha256).hexdigest()}).status_code == 204
sent_ = [x for x in CALLS if x[0] == "comment-reply"][before_:]
assert len(sent_) == 2 and sent_[0][1]["message"].startswith("@ali_k ") and sent_[1][1]["message"].startswith("@ali_k ")
assert one("SELECT status FROM social_comments WHERE comment_id='dl1'")["status"] == "replied"
# cron runs it too, and Off means nothing happens
c.post("/admin/social-comments/settings", data={"csrf": token(), "comment_mode": "off"})
n_ = len(GEMINI_CALLS); _c = A.connect(); _c.execute("DELETE FROM social_comments"); _c.commit(); _c.close()
assert c.get("/api/cron/queue", headers={"Authorization": "Bearer cron-test-secret"}).status_code == 200 and len(GEMINI_CALLS) == n_

# ---------------------------------------------------------------- Admin > Email
import re
import smtplib as _smtplib
from email import message_from_bytes as _mfb
import emailcenter as EC

assert 'href="/admin/email"' in c.get("/admin").get_data(as_text=True) and "Backlink" not in c.get("/admin").get_data(as_text=True)
assert c.get("/admin/backlinks").status_code == 404 and not os.path.exists(os.path.join(os.path.dirname(A.__file__), "backlinks.py"))
assert c.get("/admin/email").status_code == 200
assert c.get("/admin/email/inbox").status_code == 302  # not connected yet: sent to Settings

# fake mail servers (the real ones need a mailbox): SMTP records what is sent, IMAP serves two mails
SENT, FAIL, APPENDED = [], {}, []


class FakeSMTP:
    def send_message(self, msg):
        if msg["To"] in FAIL:
            raise FAIL[msg["To"]]
        SENT.append(msg)

    def quit(self):
        pass


EC.smtp_connect = lambda cfg_: FakeSMTP()
HEAD1 = b"From: Ali Khan <ali@students.au.edu.pk>\r\nTo: umair@scholarhunt.site\r\nSubject: Re: Your degree is almost over\r\nDate: Mon, 21 Dec 2026 10:00:00 +0000\r\n\r\n"
HEAD2 = b"From: Sara <sara@x.org>\r\nTo: umair@scholarhunt.site\r\nSubject: Question about DAAD\r\nDate: Mon, 21 Dec 2026 09:00:00 +0000\r\n\r\n"
FULL1 = HEAD1.replace(b"\r\n\r\n", b"\r\nMessage-ID: <abc@mail>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n") + "Thanks! How do I apply for DAAD? 🎓".encode()


DSN = (b"From: MAILER-DAEMON@scholarhunt.site\r\nTo: umair@scholarhunt.site\r\nSubject: Undelivered Mail Returned to Sender\r\n"
       b"Content-Type: multipart/report; report-type=delivery-status; boundary=\"B\"\r\n\r\n--B\r\nContent-Type: text/plain\r\n\r\nCould not deliver.\r\n"
       b"--B\r\nContent-Type: message/delivery-status\r\n\r\nReporting-MTA: dns; scholarhunt.site\r\n\r\n"
       b"Final-Recipient: rfc822; 232216@students.au.edu.pk\r\nAction: failed\r\nStatus: 5.1.1\r\n\r\n--B--\r\n")


class FakeIMAP:
    def list(self):
        return "OK", [b'(\\HasNoChildren) "." "INBOX"', b'(\\HasNoChildren \\Sent) "." "INBOX.Sent"', b'(\\Noselect \\HasChildren) "/" "Parent"']

    def select(self, folder, readonly=False):
        return "OK", [b"2"]

    def fetch(self, seq, what):
        return "OK", [(b"1 (UID 11 FLAGS (\\Seen) BODY[HEADER.FIELDS (FROM TO SUBJECT DATE)] {9}", HEAD2), b")",
                      (b"2 (UID 12 FLAGS () BODY[HEADER.FIELDS (FROM TO SUBJECT DATE)] {9}", HEAD1), b")"]

    def uid(self, cmd, *a):
        if cmd == "SEARCH":
            return "OK", [b"5"]
        if cmd == "FETCH":
            return "OK", [(b"%s (UID %s BODY[] {9}" % (a[0].encode(), a[0].encode()), DSN if a[0] == "5" else FULL1), b")"]
        return "OK", [None]

    def append(self, folder, flags, date, data):
        APPENDED.append((folder, data))
        return "OK", [b"done"]

    def logout(self):
        pass


EC.imap_connect = lambda cfg_: FakeIMAP()

_c = A.connect(); A.set_setting(_c, "public_url", "https://scholarhunt.test"); _c.commit(); _c.close()
# settings: saved, password never shown again, "test" reports both connections
r = c.post("/admin/email/settings", data={"csrf": token(), "what": "test", "username": "umair@scholarhunt.site", "password": "s3cret-pw",
                                           "smtp_host": "scholarhunt.site", "smtp_port": "465", "smtp_security": "ssl", "imap_host": "scholarhunt.site",
                                           "imap_port": "993", "imap_security": "ssl", "from_name": "Umair from ScholarHunt", "footer": "Reply unsubscribe to stop.",
                                           "blocklist": "Blocked@x.org", "strict_tls": "1", "postal_address": "Umair Hassan\nExample Street 1\n12345 City, Germany"}, follow_redirects=True)
page_ = r.get_data(as_text=True)
assert "Sending (SMTP): connected" in page_ and "Receiving (IMAP): connected" in page_, page_[:2000]
assert "s3cret-pw" not in page_ and "s3cret-pw" not in c.get("/admin/email/settings").get_data(as_text=True)
r = c.post("/admin/email/settings", data={"csrf": token(), "what": "save", "username": "umair@scholarhunt.site", "password": "", "smtp_host": "scholarhunt.site",
                                           "smtp_port": "465", "smtp_security": "ssl", "imap_host": "scholarhunt.site", "imap_port": "993", "imap_security": "ssl",
                                           "from_name": "Umair from ScholarHunt", "footer": "Reply unsubscribe to stop.", "blocklist": "Blocked@x.org", "strict_tls": "1", "postal_address": "Umair Hassan\nExample Street 1\n12345 City, Germany"})
_c = A.connect(); assert A.get_setting(_c, "mail_password") == "s3cret-pw"; _c.close()  # empty password keeps the saved one

# inbox, message, reply
inbox_ = c.get("/admin/email/inbox").get_data(as_text=True)
assert "Re: Your degree is almost over" in inbox_ and "Question about DAAD" in inbox_ and "INBOX.Sent" in inbox_ and "Parent" not in inbox_
assert inbox_.index("Re: Your degree") < inbox_.index("Question about DAAD")  # newest first
msg_ = c.get("/admin/email/message?folder=INBOX&uid=12").get_data(as_text=True)
assert "How do I apply for DAAD? 🎓" in msg_ and "Re: Your degree is almost over" in msg_ and "in_reply_to=" in msg_
assert c.get("/admin/email/message?folder=INBOX&uid=abc").status_code == 404

# compose: sent, copy saved in Sent, reply headers kept
del SENT[:]
r = c.post("/admin/email/compose", data={"csrf": token(), "to": "ali@students.au.edu.pk", "subject": "Re: Your degree", "body": "Hi Ali, apply here...",
                                           "in_reply_to": "<abc@mail>", "references": ""})
assert r.status_code == 302 and len(SENT) == 1 and SENT[0]["In-Reply-To"] == "<abc@mail>" and SENT[0]["Reply-To"] is None
assert SENT[0]["From"] == "Umair from ScholarHunt <umair@scholarhunt.site>" and APPENDED and APPENDED[-1][0] == "\"INBOX.Sent\""
assert c.post("/admin/email/compose", data={"csrf": token(), "to": "not-an-address", "subject": "x", "body": "y"}).status_code == 200 and len(SENT) == 1

# reading the uploaded lists: CSV with header, Excel with other header names, headerless semicolon file
people_ = EC.extract_people(EC.read_rows("a.csv", b"Sr,Name,Email\n1,Ann,ann@x.org\n2,[Name hidden],bob@x.org\n"))
assert people_ == [("ann@x.org", "Ann"), ("bob@x.org", "[Name hidden]")] and EC.clean_name("[Name hidden]") == ""
import openpyxl as _xl
_wb = _xl.Workbook(); _ws = _wb.active; _ws.append(["No", "Full Name", "E-mail Address"]); _ws.append([1, "Cem", "cem@x.org"]); _ws.append([2, None, "dan@x.org"])
_b = io.BytesIO(); _wb.save(_b)
assert EC.extract_people(EC.read_rows("a.xlsx", _b.getvalue())) == [("cem@x.org", "Cem"), ("dan@x.org", "")]
assert EC.extract_people(EC.read_rows("a.csv", b"a@x.org;Ann\nb@x.org;Bob\n")) == [("a@x.org", ""), ("b@x.org", "")]
try:
    EC.extract_people(EC.read_rows("a.csv", b"Name\nAnn\n")); assert False
except ValueError as e:
    assert "No email addresses" in str(e)
try:
    EC.read_rows("a.xls", b"x"); assert False
except ValueError as e:
    assert ".xlsx" in str(e)

# campaign 1: chunks of 2, wait 60-70 minutes
LIST1 = ("Sr,Name,Email\n1,Abdul Waleed,232357@students.au.edu.pk\n2,[Name hidden],232216@students.au.edu.pk\n3,Aiza Shahid,232282@students.au.edu.pk\n"
         "4,Dup,232357@STUDENTS.au.edu.pk\n5,Bad,not-an-email\n6,Asra Batool,232255@students.au.edu.pk\n7,Ayesha Khalil,232333@students.au.edu.pk\n"
         "8,Blocked Person,blocked@x.org\n").encode()


def new_campaign(data, **kw):
    form = {"csrf": token(), "name": "Test list", "subject": "Hi {first_name}", "body": "Hello {first_name}, this is the long message body.\nBye 🌍",
            "chunk_size": "2", "wait_min": "60", "wait_max": "70", "send_delay": "0", "list": (io.BytesIO(data), "list.csv")}
    form.update(kw)
    r = c.post("/admin/email/campaign/new", data=form, follow_redirects=False)
    assert r.status_code == 302, r.get_data(as_text=True)[:1500]
    return int(r.headers["Location"].rsplit("/", 1)[1])


def act(cid, what, **kw):
    return c.post(f"/admin/email/campaign/{cid}/action", data={"csrf": token(), "what": what, **kw}, follow_redirects=True).get_data(as_text=True)


def camp(cid):
    return one("SELECT * FROM email_campaigns WHERE id=?", cid)


def counts(cid):
    con = A.connect()
    try:
        return {r["status"]: r["n"] for r in con.execute("SELECT status, COUNT(*) AS n FROM email_recipients WHERE campaign_id=? GROUP BY status", (cid,)).fetchall()}
    finally:
        con.close()


def due(cid):
    con = A.connect(); con.execute("UPDATE email_campaigns SET next_run_at=? WHERE id=?", ("2000-01-01T00:00:00+00:00", cid)); con.commit(); con.close()


def tick_now(cid):
    con = A.connect()
    try:
        return EC.tick(con, cid)
    finally:
        con.close()


cid = new_campaign(LIST1)
assert counts(cid) == {"pending": 5, "skipped": 1}, counts(cid)  # 1 duplicate and 1 invalid address were dropped, the blocked one is skipped
page_ = c.get(f"/admin/email/campaign/{cid}").get_data(as_text=True)
assert "Run automation" in page_ and "Chunk size" in page_ and "Sent today" in page_ and "Check message" in page_ and "Bullet list" in page_ and "Sending hours" in page_
del SENT[:]
assert "Test mail sent to" in act(cid, "test", to="me@gmail.com") and SENT[0]["Subject"] == "[TEST] Hi Sample" and len(SENT) == 1
del SENT[:]
assert tick_now(cid) == "busy or not running" and not SENT  # a draft does not send
assert "Automation is running" in act(cid, "start") and camp(cid)["status"] == "running"
tick_now(cid)
assert [m["To"] for m in SENT] == ["232357@students.au.edu.pk", "232216@students.au.edu.pk"], [m["To"] for m in SENT]
assert SENT[0]["Subject"] == "Hi Abdul" and SENT[1]["Subject"] == "Hi there"  # hidden name -> "there"
body_ = SENT[0].get_body(("plain",)).get_content()
assert body_.startswith("Hello Abdul,") and "🌍" in body_ and "Reply unsubscribe to stop." in body_
assert SENT[0].get_body(("html",)) is not None and "unsubscribe" in SENT[0]["List-Unsubscribe"] and SENT[0]["Message-ID"].endswith("scholarhunt.site>")
k = camp(cid)
from datetime import datetime as _dt, timezone as _tz
_wait = (_dt.fromisoformat(k["next_run_at"]) - _dt.now(_tz.utc)).total_seconds() / 60
assert 59.5 <= _wait <= 70.5 and k["chunk_sent"] == 0 and k["chunks_done"] == 1, (_wait, dict(k))  # one chunk done, random wait 60-70 min
assert tick_now(cid) == "waiting for the next batch" and len(SENT) == 2
st_ = c.get(f"/admin/email/campaign/{cid}/status").get_json()
assert st_["counts"]["sent"] == 2 and st_["counts"]["pending"] == 3 and st_["waiting"] is True and st_["status"] == "running" and st_["eta_ts"] > st_["next_run_ts"]
due(cid); tick_now(cid)
assert len(SENT) == 4 and camp(cid)["status"] == "running"
due(cid)
j_ = c.post(f"/admin/email/campaign/{cid}/tick", headers={"X-CSRF": token()}).get_json()  # what the open page calls
assert len(SENT) == 5 and j_["status"] == "done" and j_["counts"]["sent"] == 5 and camp(cid)["finished_at"]
assert c.post(f"/admin/email/campaign/{cid}/tick").status_code == 400  # needs the CSRF header

# a second list: everybody already mailed is skipped, new people are sent
cid2 = new_campaign(b"Email\n232357@students.au.edu.pk\nf1@a.org\nf2@a.org\nf3@a.org\n")
assert counts(cid2) == {"skipped": 1, "pending": 3}
act(cid2, "start")
del SENT[:]
FAIL["f1@a.org"] = _smtplib.SMTPRecipientsRefused({"f1@a.org": (550, b"5.1.1 no such user")})
FAIL["f3@a.org"] = _smtplib.SMTPRecipientsRefused({"f3@a.org": (550, b"Domain scholarhunt.site has exceeded the max emails per hour")})
act(cid2, "save", chunk_size="5", wait_min="1", wait_max="2", send_delay="0")
tick_now(cid2)
assert [m["To"] for m in SENT] == ["f2@a.org"] and counts(cid2) == {"skipped": 1, "failed": 1, "sent": 1, "pending": 1}, counts(cid2)
k = camp(cid2)
assert "slow down" in k["last_error"] and (_dt.fromisoformat(k["next_run_at"]) - _dt.now(_tz.utc)).total_seconds() > 14 * 60 and k["status"] == "running"
assert "no such user" in one("SELECT error FROM email_recipients WHERE campaign_id=? AND email='f1@a.org'", cid2)["error"]
FAIL.clear(); due(cid2); act(cid2, "retry"); tick_now(cid2)
assert counts(cid2) == {"skipped": 1, "sent": 3} and camp(cid2)["status"] == "done"
assert "f1@a.org" in c.get(f"/admin/email/campaign/{cid2}/export?status=sent").get_data(as_text=True)

# many refusals in a row pause the campaign; a wrong password backs off and then pauses
cid3 = new_campaign(("Email\n" + "\n".join(f"r{i}@b.org" for i in range(8)) + "\n").encode(), chunk_size="20")
for i in range(8):
    FAIL[f"r{i}@b.org"] = _smtplib.SMTPRecipientsRefused({f"r{i}@b.org": (550, b"nope")})
act(cid3, "start"); tick_now(cid3)
k = camp(cid3)
assert k["status"] == "paused" and "Paused" in k["last_error"] and counts(cid3) == {"failed": 6, "pending": 2}, (dict(k), counts(cid3))
FAIL.clear()
cid4 = new_campaign(b"Email\nz1@c.org\nz2@c.org\n")
act(cid4, "start")


def _bad_login(cfg_):
    raise _smtplib.SMTPAuthenticationError(535, b"Authentication failed")


_good = EC.smtp_connect
EC.smtp_connect = _bad_login
for _ in range(3):
    due(cid4); tick_now(cid4)
k = camp(cid4)
assert k["status"] == "paused" and "log in" in k["last_error"] and counts(cid4) == {"pending": 2}
EC.smtp_connect = _good

# two ticks at the same time cannot both send; pause / stop / delete / cron
cid5 = new_campaign(b"Email\ny1@d.org\ny2@d.org\n")
act(cid5, "start")
_con = A.connect(); _con.execute("UPDATE email_campaigns SET lock_until='2999-01-01T00:00:00+00:00' WHERE id=?", (cid5,)); _con.commit(); _con.close()
del SENT[:]
assert tick_now(cid5) == "busy or not running" and not SENT
_con = A.connect(); _con.execute("UPDATE email_campaigns SET lock_until=NULL WHERE id=?", (cid5,)); _con.commit(); _con.close()
act(cid5, "pause"); assert tick_now(cid5) == "busy or not running" and not SENT and camp(cid5)["status"] == "paused"
act(cid5, "resume"); assert camp(cid5)["status"] == "running"
assert c.get("/api/cron/email").status_code == 401 and c.get("/api/cron/email", headers={"Authorization": "Bearer wrong"}).status_code == 401
assert c.get("/api/cron/email", headers={"Authorization": "Bearer cron-test-secret"}).get_json()[str(cid5)] == "sent 2, campaign finished" and len(SENT) == 2
cid6 = new_campaign(b"Email\nq@e.org\n"); act(cid6, "start")
assert "Pause the campaign first" in act(cid6, "delete") and camp(cid6) is not None  # a running campaign cannot be deleted
act(cid5, "delete"); assert camp(cid5) is None and counts(cid5) == {}
assert "Email" in c.get("/admin/email").get_data(as_text=True) and "Test list" in c.get("/admin/email").get_data(as_text=True)
# ---- responsive HTML, rich text, footer, unsubscribe
_c = A.connect(); _cfg = EC.cfg(_c); _c.close()
cid7 = new_campaign(b"Name,Email\nZoe Lane,zoe@u.org\nYan,yan@u.org\n", body_html='<p>Hi {first_name},</p><ul><li>One</li><li><b>Two</b></li></ul><p style="font-family: Georgia, \'Times New Roman\', serif;color:#b42318">Styled</p><script>bad()</script>',
                    subject="Hi {first_name}", chunk_size="1")
camp7 = camp(cid7)
assert "<script" not in camp7["body_html"] and "<li>" in camp7["body_html"] and "Georgia" in camp7["body_html"] and "Hi {first_name}," in camp7["body"] and "• One" in camp7["body"]
del SENT[:]
act(cid7, "start"); tick_now(cid7)
mail_ = SENT[0]; html_ = mail_.get_body(("html",)).get_content(); text_ = mail_.get_body(("plain",)).get_content()
assert "Hi Zoe," in html_ and "viewport" in html_ and "max-width:100%" in html_  # responsive
assert '<li style="margin:0 0 6px 0;">' in html_ and "Georgia" in html_ and "<script" not in html_ and "logo-header.png" not in html_ and "<table" not in html_  # bullets and fonts survive
assert "Umair Hassan" in html_ and "Example Street 1" in html_ and "Unsubscribe</a>" in html_ and "Example Street 1" in text_ and "Unsubscribe: https://scholarhunt.test/email/unsubscribe?e=zoe%40u.org" in text_
assert mail_["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click" and mail_["List-Unsubscribe"].startswith("<https://scholarhunt.test/email/unsubscribe?e=zoe%40u.org&t=")
# one click unsubscribe: public page, token checked, person never mailed again
url_ = EC.unsubscribe_url(_cfg | {"base_url": ""} if False else EC.cfg(A.connect()), "yan@u.org").replace("https://scholarhunt.test", "")
anon = A.app.test_client()
assert anon.get(url_).status_code == 200 and "Yes, unsubscribe me" in anon.get(url_).get_data(as_text=True)
assert anon.get(url_.replace("&t=", "&t=0")).status_code == 400 and anon.post("/email/unsubscribe?e=yan%40u.org&t=bad").status_code == 400
assert "You are unsubscribed" in anon.post(url_).get_data(as_text=True)  # no CSRF token needed: mail programs post it
assert one("SELECT status FROM email_recipients WHERE campaign_id=? AND email='yan@u.org'", cid7)["status"] == "skipped"
assert one("SELECT source FROM email_unsubscribed WHERE email='yan@u.org'")["source"] == "unsubscribed"
cid8 = new_campaign(b"Email\nyan@u.org\nnew@u.org\n"); assert counts(cid8) == {"skipped": 1, "pending": 1}
# the campaign cannot start without a postal address
_c = A.connect(); A.set_setting(_c, "mail_postal_address", ""); _c.commit(); _c.close()
assert "postal address" in act(cid8, "start") and camp(cid8)["status"] == "draft"
_c = A.connect(); A.set_setting(_c, "mail_postal_address", "Umair Hassan\nExample Street 1\n12345 City, Germany"); _c.commit(); _c.close()

# preview, message check
pv_ = c.post("/admin/email/preview", data={"body_html": "<p>Hi {first_name}</p>", "campaign": "1"}, headers={"X-CSRF": token()}).get_data(as_text=True)
assert "Hi Sample" in pv_ and "Example Street 1" in pv_ and "viewport" in pv_
sc_ = c.post("/admin/email/spamcheck", data={"subject": "FREE MONEY!!!", "body_html": clean_ if (clean_ := EC.clean_html(EC.text_to_html(EC.SAMPLE_BODY))) else ""}, headers={"X-CSRF": token()}).get_json()
assert sc_["level"] == "risky" and any("ALL CAPS" in t[1] for t in sc_["tips"]) and any("Stretched" in t[1] for t in sc_["tips"]) and any("emojis" in t[1] for t in sc_["tips"])
good_ = c.post("/admin/email/spamcheck", data={"subject": "Hi {first_name}, a scholarship for you", "body_html": "<p>Hi {first_name},</p><p>" + "I wrote this short note to share a scholarship that fits your studies. " * 3 + "</p>"}, headers={"X-CSRF": token()}).get_json()
assert good_["level"] == "good", good_

# sending hours and warm-up: pure rules, then a real campaign
from datetime import datetime as _d2, timezone as _z2, timedelta as _t2
W = {"tz": "UTC", "win_on": 1, "win_start": 10, "win_end": 18, "warm_on": 1, "warm_start": 5, "warm_step": 3, "started_at": "2026-12-01T09:00:00+00:00"}
at = lambda h, day=2: _d2(2026, 12, day, h, 0, tzinfo=_z2.utc)
assert EC.gate(W, at(12), 0, jitter=False) is None
assert EC.gate(W, at(7), 0, jitter=False)[0] == at(10) and EC.gate(W, at(19), 0, jitter=False)[0] == at(10, 3)
assert EC.day_cap(W, at(12, 1)) == 5 and EC.day_cap(W, at(12, 2)) == 8 and EC.day_cap({**W, "warm_on": 0}, at(12)) is None
g_ = EC.gate(W, at(12, 2), 8, jitter=False)
assert g_[0] == at(10, 3) and "limit of 8" in g_[1]
cid9 = new_campaign(("Email\n" + "\n".join(f"w{i}@w.org" for i in range(6)) + "\n").encode(), chunk_size="10", warm_on="1", warm_start="2", warm_step="2")
del SENT[:]
act(cid9, "start"); tick_now(cid9)
k = camp(cid9)
assert len(SENT) == 2 and "limit of 2" in k["note"] and (_d2.fromisoformat(k["next_run_at"]) - _d2.now(_z2.utc)).total_seconds() > 60, (len(SENT), dict(k))
assert tick_now(cid9) == "waiting for the next batch" and len(SENT) == 2
st9 = c.get(f"/admin/email/campaign/{cid9}/status").get_json()
assert st9["sent_today"] == 2 and st9["cap_today"] == 2 and st9["note"] and st9["eta_ts"] >= st9["next_run_ts"] > st9["now_ts"]
cid10 = new_campaign(b"Email\nh1@w.org\n", win_on="1", win_start="0", win_end="1", tz="UTC")  # window 00:00-01:00 UTC
_hour = _d2.now(_z2.utc).hour
act(cid10, "start"); del SENT[:]; tick_now(cid10)
assert (len(SENT) == 1) == (_hour < 1) and (_hour < 1 or "Outside sending hours" in camp(cid10)["note"])

# bounce detection: the dead address is marked, blocked and counted
assert counts(cid) == {"sent": 4, "bounced": 1, "skipped": 1}  # the cron run that sent campaign 5 already read the bounce mail by itself
_c = A.connect(); _c.execute("UPDATE email_recipients SET status='sent', error='' WHERE campaign_id=? AND status='bounced'", (cid,)); _c.execute("DELETE FROM email_unsubscribed WHERE source='bounce'")
A.set_setting(_c, "mail_bounce_uid", "0"); _c.commit(); _c.close()
assert "1 dead address" in act(cid, "bounces")
assert counts(cid) == {"sent": 4, "bounced": 1, "skipped": 1} and one("SELECT source FROM email_unsubscribed WHERE email='232216@students.au.edu.pk'")["source"] == "bounce"
assert "0 dead address" in act(cid, "bounces")  # the same bounce mail is not counted twice
assert EC.bounced_addresses(DSN.replace(b"Status: 5.1.1", b"Status: 4.2.2")) == []  # a full mailbox is only temporary
for _u, _needle in (("/admin/email/campaign/new", "Check message"), ("/admin/email/compose", "Bullet list"), ("/admin/email/settings", "postal address"),
                    ("/admin/email", "Unsubscribed or blocked"), ("/admin/email/inbox", "Mailbox")):
    _r = c.get(_u); assert _r.status_code == 200 and _needle in _r.get_data(as_text=True), _u


# list cleaning
import listcare as LC
cid20 = new_campaign(b"Name,Email\nALI KHAN,ali@gmial.com\nx,info@uni.org\ny,z@mailinator.com\nSara,sara@uni.org\nBo,bo@uni.org\n")
assert counts(cid20) == {"pending": 3, "skipped": 2}
row_ = one("SELECT name FROM email_recipients WHERE campaign_id=? AND email='ali@gmail.com'", cid20)
assert row_["name"] == "Ali Khan"
assert LC.spread(["a@x", "b@x", "c@y"], lambda e: e) == ["a@x", "c@y", "b@x"]
# click tracking: only our own links are marked, and only a valid mark is counted
tok_ = LC.click_token(A.app.secret_key, 5)
h_ = LC.tag_html('<a href="https://scholarhunt.test/post/a?x=1">a</a><a href="https://other.org/">b</a>', "https://scholarhunt.test", tok_)
assert f"x=1&amp;em={tok_}" in h_ and 'href="https://other.org/"' in h_
assert LC.tag_text("See https://www.scholarhunt.test/jobs.", "https://scholarhunt.test", tok_).endswith(f"/jobs?em={tok_}.")
assert LC.read_token(A.app.secret_key, tok_) == 5 and LC.read_token(A.app.secret_key, "5.bad") is None
rid_ = one("SELECT id FROM email_recipients WHERE campaign_id=? AND email='sara@uni.org'", cid20)["id"]
visitor = A.app.test_client()
agent_ = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/130 Safari/537.36"}
assert visitor.post("/email/seen", data={"em": LC.click_token(A.app.secret_key, rid_)}, headers=agent_).status_code == 204
assert visitor.post("/email/seen", data={"em": f"{rid_}.wrong"}, headers=agent_).status_code == 204
assert one("SELECT clicks FROM email_recipients WHERE id=?", rid_)["clicks"] == 1
assert "Clicked" in c.get(f"/admin/email/campaign/{cid20}").get_data(as_text=True)
# too many bounces pauses a campaign once
act(cid20, "start")
_c = A.connect(); _c.execute("UPDATE email_recipients SET status='bounced' WHERE campaign_id=? AND status='pending'", (cid20,)); _c.commit(); _c.close()
assert tick_now(cid20) == "paused: too many bounces" and camp(cid20)["status"] == "paused"
act(cid20, "resume")
assert tick_now(cid20) != "paused: too many bounces"  # Resume carries on
# serial numbers, subscribe link, opens, hourly ceiling, automatic pace
import autopace as AP
_c = A.connect(); _c.execute("UPDATE email_recipients SET sent_at=NULL"); _c.commit(); _c.close()
cid30 = new_campaign(b"Sr,Name,Email\n7,[Name hidden],s1@p.org\n8,Ann,s2@p.org\n", invite="1", track_opens="1", auto_pace="1", hour_cap="1", seed_to="me@gmail.com", win_on="", warm_on="")
del SENT[:]
act(cid30, "start"); tick_now(cid30)
assert [m["To"] for m in SENT] == ["me@gmail.com", "s1@p.org"], [m["To"] for m in SENT]
assert "Hourly limit" in camp(cid30)["note"] and camp(cid30)["daily_limit"] == 30
h_ = SENT[1].get_body(("html",)).get_content()
assert "Yes, subscribe me" in h_ and "/email/o/" in h_ and one("SELECT sr FROM email_recipients WHERE campaign_id=? AND email='s1@p.org'", cid30)["sr"] == "7"
join_ = EC.subscribe_url(EC.cfg(A.connect()), "s1@p.org").replace("https://scholarhunt.test", "")
assert anon.get(join_).status_code == 200 and one("SELECT * FROM subscribers WHERE email='s1@p.org'") is None
assert "You are subscribed" in anon.post(join_).get_data(as_text=True) and one("SELECT confirmed_at FROM subscribers WHERE email='s1@p.org'")["confirmed_at"]
assert anon.post(join_.replace("&t=", "&t=0")).status_code == 400
rid_ = one("SELECT id FROM email_recipients WHERE campaign_id=? AND email='s1@p.org'", cid30)["id"]
assert anon.get(f"/email/o/{LC.click_token(A.app.secret_key, rid_)}.gif").mimetype == "image/gif"
page_ = c.get(f"/admin/email/campaign/{cid30}?q=7").get_data(as_text=True)
assert "Day by day" in page_ and "s1@p.org" in page_ and "Pace decisions" in page_
assert "7,s1@p.org" in c.get(f"/admin/email/campaign/{cid30}/export?status=all").get_data(as_text=True)
act(cid30, "seed_spam")
assert camp(cid30)["status"] == "paused" and camp(cid30)["daily_limit"] == 15
assert AP.decide(30, 30, 0, 0, 0)[0] == 45 and AP.decide(100, 100, 3, 0, 0)[0] == 100 and AP.decide(100, 100, 8, 0, 0)[0] == 50 and AP.decide(100, 10, 0, 0, 0)[0] == 100
# validation: missing file / subject
assert c.post("/admin/email/campaign/new", data={"csrf": token(), "subject": "", "body": ""}).status_code == 200
assert "Excel or CSV" in c.post("/admin/email/campaign/new", data={"csrf": token(), "subject": "s", "body": "b"}, follow_redirects=True).get_data(as_text=True)

# jobs go only to the 'jobs only' LinkedIn page, can be removed again, and must come from a career page
_con = A.connect()
for _t in ("api_keys", "deliveries", "video_deliveries", "story_deliveries", "sounds"):
    _con.execute(f"DELETE FROM {_t}")
_accts = [{"id": "li-sh", "platform": "linkedin", "name": "ScholarHunt"}, {"id": "li-job", "platform": "linkedin", "name": "Jobs America"},
          {"id": "fb", "platform": "facebook", "name": "u"}]
_con.execute("INSERT INTO api_keys(label, api_key, accounts) VALUES(?,?,?)", ("main", "k9", json.dumps(_accts)))
_kid = _con.execute("SELECT id FROM api_keys").fetchone()["id"]
_con.commit()


def _send(category):
    del CALLS[:]
    pid = one("SELECT id FROM posts WHERE category" + ("=" if category == "jobs" else "<>") + "'jobs' AND slug NOT LIKE 'sample-%' ORDER BY id LIMIT 1")["id"]
    _con.execute("DELETE FROM deliveries WHERE post_id=?", (pid,))
    _con.execute("DELETE FROM story_deliveries WHERE post_id=?", (pid,))
    _con.commit()
    with A.app.test_request_context():
        msg = A.post_to_social(_con, pid)
    return pid, msg, [p["accountId"] for x in CALLS if x[0] == "create" for p in x[2]["platforms"]]


_, msg, got = _send("jobs")
assert got == [] and "jobs only" in msg, (msg, got)  # nothing marked yet: jobs stay off social media
c.post("/admin/settings", data={"csrf": token(), "what": "save_accounts", "key_id": _kid, "enabled": ["li-sh", "li-job", "fb"], "jobs_only": ["li-job"]})
assert "for jobs only" in c.get("/admin/settings").get_data(as_text=True)
assert sorted(_send("scholarship")[2]) == ["fb", "fb", "li-sh"]  # fb picture + fb story; jobs get no story
jid, msg, got = _send("jobs")
assert got == ["li-job"] and "jobs LinkedIn page only" in msg, (msg, got)

_con.execute("UPDATE posts SET status='published', published_at=? WHERE id=?", (A.now_utc().isoformat(), jid))
_con.commit()
r = c.post("/admin/connector", data={"csrf": token(), "what": "new_key"})
H = {"Authorization": "Bearer " + _re.search(r"shc_[A-Za-z0-9_\-]+", r.get_data(as_text=True)).group(0)}
out, err = tool("remove_from_social", {})
assert err and "Jobs America" in out["error"] and f"id {jid} " in out["error"], out
for spelled in ("jobs-america", "America Jobs", "job page"):
    out, err = tool("remove_from_social", {"id": jid, "account": spelled})
    assert "Jobs America" in out["error"] and "Ask the user to confirm" in out["error"], (spelled, out)
for args in ({"id": jid, "account": "Globex"}, {"account": "Globex"}):
    out, err = tool("remove_from_social", args)
    assert err and "Jobs America" in out["error"], out  # says which pages do hold it
del CALLS[:]
out, err = tool("remove_from_social", {"id": jid, "confirm": True})
assert not err and out["removed_from"] == ["Jobs America"] and not out["failed"], out
assert one("SELECT status FROM deliveries WHERE post_id=?", jid)["status"] == "removed"
del CALLS[:]
with A.app.test_request_context():
    A.post_to_social(_con, jid)
assert not [x for x in CALLS if x[0] == "create"]  # a removed post is never sent again
assert tool("remove_from_social", {"id": jid, "confirm": True})[1]
assert tool("remove_from_social", {"id": jid, "platform": "instagram"})[1]

# Telegram only: wide thumbnail, no other platform, tracked separately, no duplicate on repeat
_con.execute("INSERT INTO api_keys(label, api_key, accounts) VALUES(?,?,?)",
             ("api5", "k5", json.dumps([{"id": "tg", "platform": "telegram", "name": "scholarhunt"},
                                        {"id": "li-job2", "platform": "linkedin", "name": "Jobs America"}])))
_con.commit()
_tpid = one("SELECT id FROM posts WHERE category<>'jobs' AND slug NOT LIKE 'sample-%' ORDER BY id LIMIT 1")["id"]
_con.execute("DELETE FROM telegram_deliveries WHERE post_id=?", (_tpid,))
_con.execute("DELETE FROM deliveries WHERE post_id=?", (_tpid,))
_con.commit()
del CALLS[:]
out, err = tool("send_telegram", {"id": _tpid})
assert not err and "telegram scholarhunt: sent" in out["result"], out
_creates = [x for x in CALLS if x[0] == "create"]
assert len(_creates) == 1 and [p["platform"] for p in _creates[0][2]["platforms"]] == ["telegram"], _creates
assert one("SELECT status FROM telegram_deliveries WHERE post_id=?", _tpid)["status"] == "sent"
del CALLS[:]
out, err = tool("send_telegram", {"id": _tpid})
assert not err and "already sent" in out["result"] and not [x for x in CALLS if x[0] == "create"], out
out, err = tool("send_telegram", {"id": jid})
assert not err and "Jobs do not go to Telegram" in out["result"], out
_con.execute("DELETE FROM telegram_deliveries WHERE post_id=?", (_tpid,))
_con.execute("DELETE FROM api_keys WHERE label='api5'")
_con.commit()

# TikTok: never a photo copy, video only through the pause/cadence gate (max 2/day)
_con.execute("DELETE FROM api_keys")
_con.execute("INSERT INTO api_keys(label, api_key, accounts) VALUES(?,?,?)",
             ("tt", "ktt", json.dumps([{"id": "tt1", "platform": "tiktok", "name": "scholar_hunt"},
                                        {"id": "fb1", "platform": "facebook", "name": "u"}])))
_con.commit()
A.set_setting(_con, "tiktok_privacy", "PUBLIC_TO_EVERYONE")
_con.commit()
_tt = one("SELECT * FROM posts WHERE category<>'jobs' AND slug NOT LIKE 'sample-%' ORDER BY id LIMIT 1")
_keys = _con.execute("SELECT * FROM api_keys").fetchall()
assert A.tiktok_gate(_con, {**dict(_tt), "deadline_date": "2027-01-10"}, _keys)[0] is False  # paused
_pause = A.TIKTOK_PAUSE_UNTIL
A.TIKTOK_PAUSE_UNTIL = "2020-01-01"
try:
    _soon = (A.now_utc().astimezone(A.BERLIN).date() + A.timedelta(days=5)).isoformat()
    assert A.tiktok_gate(_con, {**dict(_tt), "deadline_date": _soon}, _keys)[0] is True
    assert A.tiktok_gate(_con, {**dict(_tt), "deadline_date": ""}, _keys)[0] is False
    _far = (A.now_utc().astimezone(A.BERLIN).date() + A.timedelta(days=90)).isoformat()
    assert A.tiktok_gate(_con, {**dict(_tt), "deadline_date": _far}, _keys)[0] is False
finally:
    A.TIKTOK_PAUSE_UNTIL = _pause
for _t in ("deliveries", "video_deliveries", "story_deliveries"):
    _con.execute(f"DELETE FROM {_t} WHERE post_id=?", (_tt["id"],))
_con.commit()
del CALLS[:]
with A.app.test_request_context():
    A.post_to_social(_con, _tt["id"])
assert "tt1" not in [p["accountId"] for x in CALLS if x[0] == "create" for p in x[2]["platforms"]], CALLS
_con.execute("DELETE FROM api_keys")
_con.commit()

# extra audiences: exact key/platform/name targets only; main posts never hit them
for _t in ("deliveries", "video_deliveries", "story_deliveries"):
    _con.execute(f"DELETE FROM {_t}")
_con.execute("DELETE FROM api_keys")
_extra_keys = [
    ("main", "main-key", [{"id": "main-fb", "platform": "facebook", "name": "ScholarHunt"},
                          {"id": "main-ig", "platform": "instagram", "name": "scholar_hunt_achive"},
                          {"id": "wrong-key-extra", "platform": "facebook", "name": "FullyFundedScholarshipsDaily"}]),
    ("api6", "api6-key", [{"id": "extra-image-fb", "platform": "facebook", "name": "FullyFundedScholarshipsDaily"},
                          {"id": "extra-reel-fb", "platform": "facebook", "name": "StudyAbroadScholarshipsDaily"}]),
    ("api7", "api7-key", [{"id": "extra-image-ig", "platform": "instagram", "name": "fullyfundedscholarshipsdaily"}]),
]
for _label, _key, _accounts in _extra_keys:
    _con.execute("INSERT INTO api_keys(label, api_key, accounts) VALUES(?,?,?)", (_label, _key, json.dumps(_accounts)))
_con.commit()
_extra_card = {"heading": "Extra Audience Scholarship 2027", "intro": "A complete extra-account card.",
               "facts": [{"label": "Host Country", "value": "South Korea"}],
               "deadline": "5 February 2027", "country": "South Korea", "country_code": "kr",
               "key_details": [{"label": "Provider", "value": "Example University"}],
               "benefits": ["Full tuition"], "fields": ["Engineering"]}
del CALLS[:]
out, err = tool("create_post", {"title": "Extra Audience Scholarship 2027", "category": "bs-ms-scholarships",
                                "content_html": "<p>" + "word " * 420 + "</p>", "social_text": "Extra post {link}",
                                "official_url": "https://example.edu/extra", "apply_url": "https://example.edu/apply",
                                "card": _extra_card, "audience": "extra_image", "action": "now"})
assert not err and out["audience"] == "extra_image" and "extra image accounts only" in out["publishing"], out
_creates = [x for x in CALLS if x[0] == "create"]
assert sorted(p["accountId"] for x in _creates for p in x[2]["platforms"]) == ["extra-image-fb", "extra-image-ig"], _creates
assert all(x[2]["mediaItems"][0]["type"] == "image" for x in _creates)
assert not any(p.get("platformSpecificData", {}).get("contentType") == "story"
               for x in _creates for p in x[2]["platforms"])
assert one("SELECT audience FROM posts WHERE id=?", out["id"])["audience"] == "extra_image"
_extra_image_id = out["id"]
# a main post still goes to the main accounts (plus its Facebook story), never to extra/wrong-key accounts
del CALLS[:]
out, err = tool("create_post", {"title": "Oxford Main Audience Award 2027", "category": "bs-ms-scholarships",
                                "content_html": "<p>" + "word " * 420 + "</p>", "social_text": "Main post {link}",
                                "official_url": "https://example.edu/main", "apply_url": "https://example.edu/main-apply",
                                "card": {**_extra_card, "heading": "Oxford Main Audience Award 2027"}, "action": "now"})
assert not err and out["audience"] == "main", out
_creates = [x for x in CALLS if x[0] == "create"]
assert sorted(p["accountId"] for x in _creates for p in x[2]["platforms"]) == ["main-fb", "main-fb", "main-ig", "main-ig"], _creates
_main_id = out["id"]
# extra_reel with its Instagram absent sends nowhere else, but the website post is live
del CALLS[:]
out, err = tool("create_post", {"title": "Cambridge Reel Audience Award 2027", "category": "bs-ms-scholarships",
                                "content_html": "<p>" + "word " * 420 + "</p>", "social_text": "Extra reel {link}",
                                "official_url": "https://example.edu/reel", "apply_url": "https://example.edu/reel-apply",
                                "card": {**_extra_card, "heading": "Cambridge Reel Audience Award 2027"},
                                "audience": "extra_reel", "action": "now"})
assert not err and out["live"] and "not connected/enabled" in out["publishing"], out
assert not [x for x in CALLS if x[0] == "create"], CALLS

# send_extra_reel: same extra_image post on to the reel pair only, no new website post.
# Reel Instagram absent -> sends nowhere (not even the reel Facebook page).
del CALLS[:]
out, err = tool("send_extra_reel", {"id": _extra_image_id})
assert not err and "studyabroadscholarshipsdaily" in out["result"] and "Nothing was sent" in out["result"], out
assert not [x for x in CALLS if x[0] == "create"], CALLS
out, err = tool("send_extra_reel", {"id": _main_id})
assert not err and "Only an extra_image post" in out["result"], out
assert not [x for x in CALLS if x[0] == "create"], CALLS
# connect the reel Instagram under api7 and give the reel a sound
_con.execute("UPDATE api_keys SET accounts=? WHERE label='api7'", (json.dumps([
    {"id": "extra-image-ig", "platform": "instagram", "name": "fullyfundedscholarshipsdaily"},
    {"id": "extra-reel-ig", "platform": "instagram", "name": "studyabroadscholarshipsdaily"}]),))
_con.execute("INSERT INTO sounds(name, data, seconds, created_at) VALUES(?,?,?,?)",
             ("tone.mp3", open(_snd, "rb").read(), 6, A.now_utc().isoformat()))
_con.commit()
del CALLS[:]
out, err = tool("send_extra_reel", {"id": _extra_image_id})
assert not err and "StudyAbroadScholarshipsDaily: sent" in out["result"] \
    and "studyabroadscholarshipsdaily: sent" in out["result"], out
_creates = [x for x in CALLS if x[0] == "create"]
assert sorted(p["accountId"] for x in _creates for p in x[2]["platforms"]) == ["extra-reel-fb", "extra-reel-ig"], _creates
assert all(x[2]["mediaItems"][0]["type"] == "video" for x in _creates)
assert any(p.get("platformSpecificData", {}).get("contentType") == "reel"
           for x in _creates for p in x[2]["platforms"] if p["platform"] == "facebook")
assert one("SELECT COUNT(*) n FROM extra_reel_deliveries WHERE post_id=? AND status='sent'",
           _extra_image_id)["n"] == 2
out, err = tool("get_post", {"id": _extra_image_id})
assert not err and len(out["extra_reel_deliveries"]) == 2, out
# repeat: already sent on both reel accounts, nothing re-sent (no static duplicate either)
del CALLS[:]
out, err = tool("send_extra_reel", {"id": _extra_image_id})
assert not err and out["result"].count("already sent") == 2, out
assert not [x for x in CALLS if x[0] == "create"], CALLS

_today = A.now_utc().date()
base = {"category": "jobs", "social_text": "Globex is #hiring Forklift Operator in Reno, Nevada", "content_html": "<p>x</p>", "action": "queue", "job_posted_date": _today.isoformat(),
        "apply_url": "https://careers.globex.test/77"}
for bad, words in (({"apply_url": "https://www.linkedin.com/jobs/view/1"}, "career page"), ({"apply_url": "https://uk.indeed.com/x"}, "career page"),
                   ({"apply_url": ""}, "apply_url is required"), ({"job_posted_date": ""}, "job_posted_date"),
                   ({"job_posted_date": (_today - timedelta(days=5)).isoformat()}, "24 hours"), ({"card": {"country_code": "gb"}}, "United States")):
    out, err = tool("create_post", {**base, "title": "Forklift Operator at Globex", **bad})
    assert err and words in out["error"], (bad, out)
# job captions carry no link; an 'Interested' comment gets the career page link
import socialcomments as SC
cap = "Globex is #hiring Forklift Operator in Reno, Nevada\nMore Details\n{link}\n\n#RenoJobs #Forklift"
sent = A.job_caption(cap)
assert "{link}" not in sent and "More Details" not in sent and sent.index('Comment "Interested"') < sent.index("#RenoJobs"), sent
assert A.job_caption(sent) == sent
out, err = tool("create_post", {**base, "title": "Forklift Operator at Globex", "social_text": "Forklift job"})
assert err and "is #hiring" in out["error"], out
out, err = tool("create_post", {**base, "title": "Forklift Operator at Globex", "social_text": cap, "action": "now"})
assert not err, out
body = [x for x in CALLS if x[0] == "create"][-1][2]
assert "http" not in body["content"] and 'Comment "Interested"' in body["content"], body["content"]
job_ = SC.job_for(_con, "unknown", body["content"])
assert job_ and job_["id"] == out["id"]
assert SC.wants_link("Interested!") and not SC.wants_link("not interested") and not SC.wants_link("Is it remote?")
A.set_setting(_con, "comment_mode", "auto"); A.set_setting(_con, "gemini_api_key", "g" * 30); _con.commit()
_con.execute("INSERT INTO social_comments(key_id, account_id, platform, zpost_id, comment_id, author, handle, message, created, post_title,"
             " post_id, caption, status, detail, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (_kid, "li-job", "linkedin", "zpx", "c-int", "Sam", "sam", "Interested", "", "t", job_["id"], body["content"], "new", "", ""))
_con.commit()
del CALLS[:]
with A.app.test_request_context():
    assert SC.draft(_con, _con.execute("SELECT * FROM social_comments WHERE comment_id='c-int'").fetchone()) == "replied"
answer = [x for x in CALLS if x[0] == "comment-reply"][-1][1]["message"]
assert f"/post/{job_['slug']}" in answer and "careers.globex.test" not in answer, answer
_con.close()

server.shutdown()

print("ALL TESTS PASSED")
