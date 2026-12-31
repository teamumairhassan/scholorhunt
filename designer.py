"""Designer: branded website thumbnails (wide) and social media posts (portrait) made from templates.

One layout engine turns the scholarship details ("spec") and a look ("theme") into a list of simple shapes (a
"scene"). The same scene is drawn two ways, so the two always match:
  * svg()   crisp vector markup with real text. The website shows it inline, so thumbnails stay sharp at any size.
  * jpeg()  a picture drawn with Pillow. Social networks need a real picture file.
Fonts: Poppins (thumbnail) and Inter (social post), see assets/fonts/design.
"""
import functools
import io
import json
import math
import os
import re
import secrets
import uuid
from html import escape

from flask import request
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(ROOT, "assets", "fonts", "design")
# On Vercel only assets/** is bundled into the function (public/ is served by the CDN, not readable by Python),
# so the logo drawn into social images must live in assets/.
LOGO_FILE = next((f for f in (os.path.join(ROOT, "assets", "logo-full.png"),
                              os.path.join(ROOT, "public", "static", "logo-full.png")) if os.path.exists(f)),
                 os.path.join(ROOT, "assets", "logo-full.png"))
LOGO_URL = "/static/logo-full.png"

FONT_FILES = {("poppins", 400): "Poppins-Regular.ttf", ("poppins", 700): "Poppins-Bold.ttf",
              ("inter", 400): "Inter-Regular.otf", ("inter", 700): "Inter-Bold.otf"}
CSS_FAMILY = {"poppins": "'SH Poppins',Poppins,Arial,sans-serif", "inter": "'SH Inter',Inter,Arial,sans-serif"}

THUMB, SOCIAL = "thumb", "social"
LAYOUTS = {
    THUMB: {"name": "Website thumbnail", "size": (1280, 720), "note": "Wide 16:9. Shown on the website as sharp HTML/SVG."},
    SOCIAL: {"name": "Social media post", "size": (1080, 1350), "note": "Portrait 4:5. Sent to your social accounts as a picture."},
}

# ------------------------------------------------------------------ look (theme)

THEME_DEFAULTS = {
    THUMB: {"bg": "#FFFFFF", "bar": "#0C234D", "title": "#12125E", "text": "#111111", "accent": "#F5A623",
            "deadline": "#A8182A", "title_upper": True, "show_bar": True, "show_logo": True, "show_image": True,
            "show_url": True, "title_scale": 1.0, "text_scale": 1.0, "moves": {}},
    SOCIAL: {"bg": "#FFFFFF", "title": "#0A1C46", "text": "#111111", "accent": "#F5A623", "pill": "#0A1C46",
             "pill_text": "#FFFFFF", "divider": "#D5D8DE", "deadline": "#A8182A", "title_upper": False,
             "show_logo": True, "show_image": True, "show_url": False, "show_qr": True, "title_scale": 1.0, "text_scale": 1.0,
             "moves": {}},
}
# (key, label, kind) - the admin page builds its controls from this list
THEME_FIELDS = {
    THUMB: [("bg", "Background", "color"), ("bar", "Side bar", "color"), ("title", "Title colour", "color"),
            ("text", "Text colour", "color"), ("deadline", "Deadline colour", "color"),
            ("title_scale", "Title size", "range"), ("text_scale", "Text size", "range"),
            ("title_upper", "Title in CAPITAL letters", "check"), ("show_bar", "Show side bar", "check"),
            ("show_logo", "Show logo", "check"), ("show_image", "Show flag / picture", "check"),
            ("show_url", "Show website address", "check")],
    SOCIAL: [("bg", "Background", "color"), ("title", "Title colour", "color"), ("text", "Text colour", "color"),
             ("accent", "Bullet and icon colour", "color"), ("pill", "Heading bar colour", "color"),
             ("deadline", "Deadline colour", "color"),
             ("title_scale", "Title size", "range"), ("text_scale", "Text size", "range"),
             ("title_upper", "Title in CAPITAL letters", "check"), ("show_logo", "Show logo", "check"),
             ("show_image", "Show flag / picture", "check"), ("show_url", "Show website address", "check"),
             ("show_qr", "Show QR code (scan to open this post)", "check")],
}
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def clean_theme(layout, raw=None):
    """Theme with every key present and every value safe: colours are #rrggbb, sizes 0.6-1.4, switches true/false."""
    base = THEME_DEFAULTS[layout]
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for key, default in base.items():
        value = raw.get(key, default)
        if isinstance(default, dict):  # parts the admin dragged: {"title": [dx, dy], ...}
            moves = {}
            for part, off in (value.items() if isinstance(value, dict) else []):
                try:
                    dx, dy = (max(-MOVE_LIMIT, min(MOVE_LIMIT, float(v))) for v in off)
                except (TypeError, ValueError):
                    continue
                if re.fullmatch(r"[a-z_]{1,20}", str(part)) and (dx or dy) and len(moves) < 12:
                    moves[str(part)] = [round(dx, 1), round(dy, 1)]
            out[key] = moves
        elif isinstance(default, bool):
            out[key] = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "on", "yes")
        elif isinstance(default, float):
            try:
                out[key] = min(1.4, max(0.6, float(value)))
            except (TypeError, ValueError):
                out[key] = default
        else:
            out[key] = value.upper() if isinstance(value, str) and _COLOR.match(value) else default
    return out


# ------------------------------------------------------------------ content (spec)

def _text(value, limit):
    return " ".join(str(value or "").replace("\u0000", " ").split())[:limit]


def _pairs(value, count):
    out = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, dict):
            label, val = _text(item.get("label"), 60), _text(item.get("value"), 160)
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            label, val = _text(item[0], 60), _text(item[1], 160)
        else:
            label, val = "", _text(item, 160)
        if label or val:
            out.append({"label": label, "value": val})
    return out[:count]


def _lines(value, count, limit):
    if isinstance(value, str):
        value = value.splitlines()
    return [t for t in (_text(x, limit) for x in (value if isinstance(value, list) else [])) if t][:count]


SITE_ADDRESS = "www.scholarhunt.site"


def _site_address(url):
    """The website line on a picture: the bare brand name 'ScholarHunt' becomes the real address."""
    return SITE_ADDRESS if (url or "").strip().lower() == "scholarhunt" else url


def _clean_link(value):
    """The web address a QR code opens: http(s), no spaces, at most 300 characters (else '')."""
    value = str(value or "").strip()
    return value if re.fullmatch(r"https?://[^\s<>\"']{4,290}", value) else ""


def slug_from_link(link):
    """The post slug at the end of a post address ('.../post/my-slug'), or ''."""
    m = re.search(r"/post/([a-z0-9][a-z0-9-]{0,89})$", link or "")
    return m.group(1) if m else ""


def slug_in_design(design_json):
    """The post address a design's QR code was made for (its slug), or ''."""
    got = unpack(design_json) if design_json else None
    return slug_from_link(got[0]["qr_url"]) if got else ""


def make_slug(con, title):
    """A slug no post uses yet (the same rule the queue uses when it adds a post)."""
    base = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")[:70] or "post"
    slug = base
    while con.execute("SELECT 1 FROM posts WHERE slug=?", (slug,)).fetchone():
        slug = f"{base}-{secrets.token_hex(2)}"
    return slug


def site_base():
    """Public address of the website (PUBLIC_URL), else what this request was sent to; '' outside a request."""
    base = getattr(A, "PUBLIC_URL", "") or ""
    if base:
        return base.rstrip("/")
    try:
        return request.url_root.rstrip("/")
    except RuntimeError:
        return ""


def clean_spec(raw):
    """The scholarship details every design is made from. Accepts the Gemini 'card' too (heading, facts, deadline ...)."""
    raw = raw if isinstance(raw, dict) else {}
    try:
        ratio = min(4.0, max(0.25, float(raw.get("image_ar") or 1.5)))
    except (TypeError, ValueError):
        ratio = 1.5
    image = str(raw.get("image") or "")
    return {
        "kind": "job" if str(raw.get("kind") or raw.get("type") or "").strip().lower() in ("job", "jobs") else "",
        "company": _text(raw.get("company") or raw.get("employer"), 80),
        "location": _text(raw.get("location"), 80),
        "salary": _text(raw.get("salary"), 80),
        "job_type": _text(raw.get("job_type"), 60),
        "country": _text(raw.get("country"), 60),
        "title": _text(raw.get("title") or raw.get("heading"), 200),
        "intro": _text(raw.get("intro") or raw.get("description"), 600),
        "facts": _pairs(raw.get("facts"), 6),
        "key_details": _pairs(raw.get("key_details"), 7),
        "benefits": _lines(raw.get("benefits"), 6, 120),
        "fields": _lines(raw.get("fields"), 12, 60),
        "deadline": _text(raw.get("deadline"), 80),
        "url": _site_address(_text(raw.get("url"), 80)),
        "qr_url": _clean_link(raw.get("qr_url")),
        "key_details_title": _text(raw.get("key_details_title"), 30) or "Key Details:",
        "benefits_title": _text(raw.get("benefits_title"), 30) or "Benefits:",
        "fields_title": _text(raw.get("fields_title"), 30) or "Fields:",
        "image": image if re.match(r"^[A-Za-z0-9._-]{1,80}$", image) else "",
        "image_ar": round(ratio, 4),
    }


def deadline_line(spec):
    d = spec["deadline"]
    return ("" if not d else d if d.lower().startswith("application deadline") else "Application Deadline: " + d)


# ------------------------------------------------------------------ text measuring

@functools.lru_cache(maxsize=256)
def _font(family, weight, size):
    return ImageFont.truetype(os.path.join(FONT_DIR, FONT_FILES[(family, weight)]), size)


def _q(size):
    return max(4.0, round(size * 2) / 2)  # sizes in half pixels keep the font cache small


def width(text, family, weight, size):
    return _font(family, weight, _q(size)).getlength(text)


def _metrics(family, weight, size):
    return _font(family, weight, _q(size)).getmetrics()


def wrap(text, family, weight, size, limit):
    lines, cur = [], ""
    for word in text.split():
        trial = (cur + " " + word).strip()
        if cur and width(trial, family, weight, size) > limit:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    return lines + ([cur] if cur else [])


def wrap_balanced(text, family, weight, size, limit):
    """Like wrap(), but when the text needs several lines they get about the same length (no lonely last word)."""
    lines = wrap(text, family, weight, size, limit)
    if len(lines) < 2:
        return lines
    lo, hi = max(width(w, family, weight, size) for w in text.split()), limit
    for _ in range(14):
        mid = (lo + hi) / 2
        if len(wrap(text, family, weight, size, mid)) <= len(lines):
            hi = mid
        else:
            lo = mid
    return wrap(text, family, weight, size, hi + 0.5)


def wrap_row(label, value, family, size, limit, indent=0.0):
    """Row 'Label: value' (label bold). Returns lines; each line is a list of (text, weight, is_value)."""
    label = label + " " if label and label.endswith(":") else (label + ": " if label else "")
    lead = width(label, family, 700, size) if label else 0.0
    words, lines, cur, first = value.split(), [], "", True
    avail = limit - lead
    for word in words:
        trial = (cur + " " + word).strip()
        if cur and width(trial, family, 400, size) > avail:
            lines.append((label if first else "", cur))
            first, avail, cur = False, limit, word
        else:
            cur = trial
    lines.append((label if first else "", cur))
    return [([(lab, 700, False)] if lab else []) + ([(txt, 400, True)] if txt else []) for lab, txt in lines]


def too_wide(lines, family, weight, size, limit):
    return any(width(l, family, weight, size) > limit + 0.5 for l in lines)


# ------------------------------------------------------------------ scene pieces

def _rect(x, y, w, h, fill, rx=0, stroke=None, sw=0):
    return {"t": "rect", "x": x, "y": y, "w": w, "h": h, "fill": fill, "rx": rx, "stroke": stroke, "sw": sw}


def _circle(cx, cy, r, fill):
    return {"t": "circle", "cx": cx, "cy": cy, "r": r, "fill": fill}


def _poly(pts, fill):
    return {"t": "poly", "pts": pts, "fill": fill}


def _line(x1, y1, x2, y2, stroke, sw):
    return {"t": "line", "x1": x1, "y1": y1, "x2": x2, "y2": y2, "stroke": stroke, "sw": sw}


def _txt(x, y, s, family, weight, size, fill, anchor="start"):
    return {"t": "text", "x": x, "y": y, "s": s, "family": family, "weight": weight, "size": _q(size), "fill": fill,
            "anchor": anchor}


def _rtxt(x, y, s, family, weight, size, fill):
    """Text turned a quarter turn (reads from bottom to top). (x, y) is where the baseline starts."""
    return {"t": "rtext", "x": x, "y": y, "s": s, "family": family, "weight": weight, "size": _q(size), "fill": fill}


def _img(src, x, y, w, h, border=None):
    return {"t": "img", "src": src, "x": x, "y": y, "w": w, "h": h, "border": border}


@functools.lru_cache(maxsize=1)
def logo_ratio():
    try:
        with Image.open(LOGO_FILE) as im:
            return im.width / im.height
    except OSError:
        return 700 / 570


def _contain(ratio, box_w, box_h):
    w = min(box_w, box_h * ratio)
    return w, w / ratio


def _baseline(top, line_h, family, weight, size):
    asc, desc = _metrics(family, weight, size)
    return top + (line_h - (asc + desc)) / 2 + asc


def _star(cx, cy, r):
    pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        rad = r if i % 2 == 0 else r * 0.42
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    return pts


def _icon(kind, cx, cy, fill, ink):
    """Small white symbol inside the round icon of a heading: document, star or book."""
    if kind == "star":
        return [_poly(_star(cx, cy + 0.5, 12.5), fill)]
    if kind == "book":
        return [_rect(cx - 13, cy - 8, 12, 17, fill, 2), _rect(cx + 1, cy - 8, 12, 17, fill, 2),
                _line(cx - 9, cy - 3, cx - 5, cy - 3, ink, 1.6), _line(cx + 5, cy - 3, cx + 9, cy - 3, ink, 1.6)]
    return [_rect(cx - 8.5, cy - 11, 17, 22, fill, 2.5), _line(cx - 4.5, cy - 4, cx + 4.5, cy - 4, ink, 1.8),
            _line(cx - 4.5, cy + 1, cx + 4.5, cy + 1, ink, 1.8), _line(cx - 4.5, cy + 6, cx + 1, cy + 6, ink, 1.8)]


def _tag(items, start, name):
    """Mark the shapes added since `start` as one movable part of the design (the admin can drag it)."""
    for it in items[start:]:
        it.setdefault("g", name)


MOVE_LIMIT = 700


def apply_moves(scene, moves):
    """Shift the parts the admin dragged. moves = {part: [dx, dy]} in design units."""
    for it in scene["items"]:
        dx, dy = moves.get(it.get("g"), (0, 0))
        if not (dx or dy):
            continue
        for k in ("x", "cx", "x1", "x2"):
            if k in it:
                it[k] += dx
        for k in ("y", "cy", "y1", "y2"):
            if k in it:
                it[k] += dy
        if "pts" in it:
            it["pts"] = [(x + dx, y + dy) for x, y in it["pts"]]
    return scene


def _spread(rest, gaps, cap):
    """Share spare height out over the gaps, at most `cap` extra for each; returns (extra_per_gap, left_over)."""
    if rest <= 0 or not gaps:
        return 0.0, max(rest, 0.0)
    each = min(cap, rest / gaps)
    return each, rest - each * gaps


# ------------------------------------------------------------------ layout: website thumbnail (wide)

def scene_thumb(spec, th):
    W, H = LAYOUTS[THUMB]["size"]
    F = "poppins"
    items = [_rect(0, 0, W, H, th["bg"])]
    left = 58 if th["show_bar"] else 0
    if left:
        items.append(_rect(0, 0, left, H, th["bar"]))
    cx = (left + W) / 2

    parts, band = [], 0.0   # header: logo and flag side by side, centred
    has_image = bool(th["show_image"] and spec["image"])
    if th["show_logo"]:
        lh = 172.0
        parts.append((("logo",), lh * logo_ratio(), lh))
    if has_image:
        iw, ih = _contain(spec["image_ar"], 196, 118)
        parts.append((("media", spec["image"]), iw, ih))
    head_top, head_bottom = 22.0, 22.0
    if parts:
        band = max(p[2] for p in parts)
        gap = 70.0
        x = cx - (sum(p[1] for p in parts) + gap * (len(parts) - 1)) / 2
        for src, w, h in parts:
            items.append(_img(src, x, head_top + (band - h) / 2, w, h, border=None if src[0] == "logo" else "#B8BEC9"))
            items[-1]["g"] = "logo" if src[0] == "logo" else "image"
            x += w + gap
        head_bottom = head_top + band
    top = head_bottom + (20 if parts else 40)

    title = spec["title"].upper() if th["title_upper"] else spec["title"]
    facts = spec["facts"] or spec["key_details"][:5]
    dl = deadline_line(spec)
    url = spec["url"] or ""
    show_url = bool(th["show_url"] and url)
    text_w = W - left - 80
    row_x, row_w = 171.0, W - 171.0 - 50.0
    url_base = H - 30.0 if show_url else H - 26.0

    chosen = None
    for step in range(0, 60):
        sc = 1.0 - step * 0.01
        ts, bs, ds, us = 54 * sc * th["title_scale"], 31.5 * sc * th["text_scale"], 29 * sc * th["text_scale"], 25 * sc * th["text_scale"]
        t_lines = wrap_balanced(title, F, 700, ts, text_w)
        d_lines = wrap(dl, F, 700, ds, text_w) if dl else []
        rows = [wrap_row(f["label"], f["value"], F, bs, row_w) for f in facts]
        d_base_last = url_base - 0.7 * us - 12 * sc - 0.25 * ds if show_url else url_base - 4
        d_top = d_base_last - (len(d_lines) - 1) * ds * 1.3 - 0.75 * ds if d_lines else d_base_last + 0.25 * ds
        mid_bottom = d_top - 14
        h_title = len(t_lines) * ts * 1.19
        h_rows = sum(bs * 1.86 + (len(r) - 1) * bs * 1.34 for r in rows)
        need = h_title + (34 * sc if rows else 0) + h_rows
        ok = (len(t_lines) <= 3 and not too_wide(t_lines, F, 700, ts, text_w)
              and not too_wide(d_lines, F, 700, ds, text_w))
        chosen = (sc, ts, bs, ds, us, t_lines, d_lines, rows, d_base_last, mid_bottom, h_title, h_rows)
        if ok and need <= mid_bottom - top:
            break
    sc, ts, bs, ds, us, t_lines, d_lines, rows, d_base_last, mid_bottom, h_title, h_rows = chosen
    gap1 = 34 * sc if rows else 0
    free = (mid_bottom - top) - (h_title + gap1 + h_rows)
    extra, left_over = _spread(free, 1 if rows else 0, 22)
    y = top + min(left_over / 2, 26)
    mark = len(items)
    for i, line in enumerate(t_lines):
        lh = ts * 1.19
        items.append(_txt(cx, _baseline(y + i * lh, lh, F, 700, ts), line, F, 700, ts, th["title"], "middle"))
    _tag(items, mark, "title")
    y += h_title + gap1 + extra
    mark = len(items)
    for row in rows:
        pitch = bs * 1.86
        base0 = y + pitch / 2 + 0.35 * bs
        items.append(_circle(left + 83, base0 - 0.35 * bs, bs * 0.15, th["text"]))
        for n, line in enumerate(row):
            base = base0 + n * bs * 1.34
            x = row_x
            for text, weight, _is_value in line:
                items.append(_txt(x, base, text, F, weight, bs, th["text"]))
                x += width(text, F, weight, bs)
        y += pitch + (len(row) - 1) * bs * 1.34
    _tag(items, mark, "facts")
    for i, line in enumerate(d_lines):
        items.append(_txt(cx, d_base_last - (len(d_lines) - 1 - i) * ds * 1.3, line, F, 700, ds, th["deadline"], "middle"))
        items[-1]["g"] = "deadline"
    if show_url:
        items.append(_txt(cx, url_base, url, F, 400, us, th["text"], "middle"))
        items[-1]["g"] = "url"
    return {"w": W, "h": H, "items": items}


# ------------------------------------------------------------------ layout: social media post (portrait)

QR_BOX = 184.0  # the white square the QR code sits on (design units, 1080 wide)


def qr_modules(link):
    """The QR code for `link` as rows of True/False, or None when it cannot be made."""
    if not link:
        return None
    try:
        import segno
        return [[bool(m) for m in row] for row in segno.make(link, error="m", boost_error=False).matrix]
    except Exception:
        return None


def qr_items(rows, right, top, ink, paper, line):
    """Shapes that draw a QR code on a white tile whose top-right corner is (right, top)."""
    n = len(rows)
    cell = QR_BOX / (n + 8)  # 4 empty modules all round, as the QR standard asks
    left = right - QR_BOX
    items = [_rect(left, top, QR_BOX, QR_BOX, paper, 10, line, 2)]
    for r, row in enumerate(rows):
        c = 0
        while c < n:
            if not row[c]:
                c += 1
                continue
            start = c
            while c < n and row[c]:
                c += 1
            it = _rect(left + (start + 4) * cell, top + (r + 4) * cell, (c - start) * cell, cell, ink)
            it["crisp"] = True
            items.append(it)
    return items


def scene_social(spec, th):
    W, H = LAYOUTS[SOCIAL]["size"]
    F = "inter"
    items = [_rect(0, 0, W, H, th["bg"])]
    title = spec["title"].upper() if th["title_upper"] else spec["title"]
    kd = list(spec["key_details"] or spec["facts"])
    dl = deadline_line(spec)
    if dl and not any("deadline" in k["label"].lower() for k in kd):
        kd.append({"label": "Application Deadline:", "value": dl.split(":", 1)[-1].strip() if ":" in dl else dl, "red": True})
    has_image = bool(th["show_image"] and spec["image"])
    img_x, img_w, img_h = 684.0, 351.0, 200.0
    sections = [s for s in (("doc", spec["key_details_title"], "rows", kd),
                            ("star", spec["benefits_title"], "list", spec["benefits"]),
                            ("book", spec["fields_title"], "cols", spec["fields"])) if s[3]]
    url = spec["url"]
    show_url = bool(th["show_url"] and url)
    bottom = H - (62 if show_url else 28)
    qr_rows = qr_top = None
    if th.get("show_qr"):  # a QR code in the bottom-right corner that opens this post's page
        qr_rows = qr_modules(spec["qr_url"] or f"https://{SITE_ADDRESS}/post/preview")
        if qr_rows:
            qr_top = H - 40 - QR_BOX
            if sections and sections[-1][2] != "cols":  # a full-width last block would run under the code: leave room
                bottom = min(bottom, qr_top - 12)
    tx, text_w = 66.0, 948.0
    bx, tx_row = 79.0, 97.0
    col2_b, col2_t, col_w = 459.0, 477.0, 350.0
    ratio_w, ratio_h = _contain(spec["image_ar"], img_w, img_h) if has_image else (0, 0)

    chosen = None
    for step in range(0, 60):
        sc = 1.0 - step * 0.01
        logo_h = 232 * (0.6 + 0.4 * sc) if th["show_logo"] else 0
        ts = 61 * sc * th["title_scale"]
        t_lines = wrap_balanced(title, F, 700, ts, 890)
        intro_size = 26 * sc * th["text_scale"]
        i_lines = wrap(spec["intro"], F, 400, intro_size, text_w) if spec["intro"] else []
        fs = 24 * sc * th["text_scale"]
        pill_h, pill_gap = 52 * max(0.8, sc), 14 * sc
        blocks, ok = [], len(t_lines) <= 3 and not too_wide(t_lines, F, 700, ts, 890.5) and len(i_lines) <= 5
        for n, (icon, name, kind, data) in enumerate(sections):
            if kind == "rows":
                lim = (img_x - tx_row - 18) if has_image else (W - tx_row - 45)
                rows = [wrap_row(r["label"], r["value"], F, fs, lim) for r in data]
                body = sum(fs * 1.46 + (len(r) - 1) * fs * 1.3 for r in rows)
                if has_image and n == 0:
                    body = max(body, ratio_h + 6)
                blocks.append({"icon": icon, "name": name, "kind": kind, "rows": rows, "src": data, "body": body})
            elif kind == "list":
                rows = [wrap(t, F, 400, fs, W - tx_row - 45) for t in data]
                body = sum(fs * 1.46 * 1.12 + (len(r) - 1) * fs * 1.3 for r in rows)
                blocks.append({"icon": icon, "name": name, "kind": kind, "rows": rows, "body": body})
            else:
                half = math.ceil(len(data) / 2)
                cols = [data[:half], data[half:]]
                grid = [[wrap(t, F, 400, fs, col_w) for t in c] for c in cols]
                heights = [max((len(grid[c][r]) if r < len(grid[c]) else 0) for c in (0, 1)) for r in range(half)]
                body = sum(fs * 1.46 * 1.08 + (n_ - 1) * fs * 1.3 for n_ in heights)
                blocks.append({"icon": icon, "name": name, "kind": kind, "grid": grid, "heights": heights, "body": body})
        gaps = 30 * sc
        top_stack = 26 + logo_h + (16 if logo_h else 0)
        h_title = len(t_lines) * ts * 1.1
        h_intro = len(i_lines) * intro_size * 1.5 + (14 if i_lines else 0)
        h_sections = sum(pill_h + pill_gap + b["body"] for b in blocks) + gaps * max(0, len(blocks) - 1) * 2 + (gaps if blocks else 0)
        need = top_stack + h_title + h_intro + h_sections
        chosen = (sc, logo_h, ts, t_lines, intro_size, i_lines, fs, pill_h, pill_gap, blocks, gaps, top_stack, h_title, h_intro, h_sections)
        if ok and need <= bottom:
            break
    sc, logo_h, ts, t_lines, intro_size, i_lines, fs, pill_h, pill_gap, blocks, gaps, top_stack, h_title, h_intro, h_sections = chosen
    spare = bottom - (top_stack + h_title + h_intro + h_sections)
    extra, _ = _spread(spare, 2 * len(blocks) - 1 if blocks else 0, 22)

    if logo_h:
        items.append(_img(("logo",), 540 - logo_h * logo_ratio() / 2, 26, logo_h * logo_ratio(), logo_h))
        items[-1]["g"] = "logo"
    y = top_stack
    mark = len(items)
    for i, line in enumerate(t_lines):
        lh = ts * 1.1
        items.append(_txt(540, _baseline(y + i * lh, lh, F, 700, ts), line, F, 700, ts, th["title"], "middle"))
    _tag(items, mark, "title")
    y += h_title
    mark = len(items)
    if i_lines:
        y += 14
        for line in i_lines:
            lh = intro_size * 1.5
            items.append(_txt(tx, _baseline(y, lh, F, 400, intro_size), line, F, 400, intro_size, th["text"]))
            y += lh
    _tag(items, mark, "intro")
    y += gaps + extra if blocks else 0
    for n, b in enumerate(blocks):
        mark = len(items)
        label_size = 27 * max(0.85, sc)
        lw = width(b["name"], F, 700, label_size)
        label_x = 45 + pill_h + 10 * sc
        items.append(_rect(45 + pill_h / 2, y, label_x - 45 - pill_h / 2 + lw + 32, pill_h, th["pill"], pill_h / 2))
        cxi, cyi = 45 + pill_h / 2, y + pill_h / 2
        items.append(_circle(cxi, cyi, pill_h / 2, "#FFFFFF"))
        items.append(_circle(cxi, cyi, pill_h / 2 - 3, th["accent"]))
        items.extend(_icon(b["icon"], cxi, cyi, "#FFFFFF", th["accent"]))
        items.append(_txt(label_x, _baseline(y, pill_h, F, 700, label_size), b["name"], F, 700, label_size, th["pill_text"]))
        y += pill_h + pill_gap
        body_top = y
        if b["kind"] == "rows":
            for row, src in zip(b["rows"], b["src"]):
                pitch = fs * 1.46
                base0 = y + pitch / 2 + 0.35 * fs
                items.append(_circle(bx, base0 - 0.35 * fs, fs * 0.19, th["accent"]))
                for k, line in enumerate(row):
                    x = tx_row
                    for text, weight, is_value in line:
                        color = th["deadline"] if src.get("red") and is_value else th["text"]
                        items.append(_txt(x, base0 + k * fs * 1.3, text, F, weight, fs, color))
                        x += width(text, F, weight, fs)
                y += pitch + (len(row) - 1) * fs * 1.3
            if has_image and n == 0:
                iw, ih = ratio_w, ratio_h
                items.append(_img(("media", spec["image"]), img_x + (img_w - iw) / 2, body_top + 6, iw, ih, border=th["pill"]))
                items[-1]["g"] = "image"
                y = max(y, body_top + ih + 6)
        elif b["kind"] == "list":
            for row in b["rows"]:
                pitch = fs * 1.46 * 1.12
                base0 = y + pitch / 2 + 0.35 * fs
                items.append(_circle(bx, base0 - 0.35 * fs, fs * 0.19, th["accent"]))
                for k, line in enumerate(row):
                    items.append(_txt(tx_row, base0 + k * fs * 1.3, line, F, 400, fs, th["text"]))
                y += pitch + (len(row) - 1) * fs * 1.3
        else:
            for r, nlines in enumerate(b["heights"]):
                pitch = fs * 1.46 * 1.08
                base0 = y + pitch / 2 + 0.35 * fs
                for c, (bxx, txx) in enumerate(((bx, tx_row), (col2_b, col2_t))):
                    if r < len(b["grid"][c]):
                        items.append(_circle(bxx, base0 - 0.35 * fs, fs * 0.19, th["accent"]))
                        for k, line in enumerate(b["grid"][c][r]):
                            items.append(_txt(txx, base0 + k * fs * 1.3, line, F, 400, fs, th["text"]))
                y += pitch + (nlines - 1) * fs * 1.3
        _tag(items, mark, {"doc": "key_details", "star": "benefits", "book": "fields"}[b["icon"]])
        if n < len(blocks) - 1:
            ly = y + gaps + extra
            lx = 1035 if not has_image else 700
            if qr_rows and ly + 2 > qr_top:  # do not run the divider line under the QR code
                lx = min(lx, W - 45 - QR_BOX - 16)
            items.append(_line(45, ly, lx, ly, th["divider"], 2))
            y += 2 * gaps + 2 * extra
    if show_url:
        items.append(_txt(540, H - 28, url, F, 400, 22 * th["text_scale"], th["text"], "middle"))
        items[-1]["g"] = "url"
    if qr_rows:
        mark = len(items)
        items.extend(qr_items(qr_rows, W - 45, qr_top, "#0A1C46", "#FFFFFF", th["divider"]))
        items.append(_txt(W - 45 - QR_BOX / 2, H - 16, "Scan to open this post", F, 700, 15, th["text"], "middle"))
        _tag(items, mark, "qr")
    return {"w": W, "h": H, "items": items}



# ------------------------------------------------------------------ layouts: jobs ("NOW HIRING")

def _mix(a, b, t):
    """Colour a blended towards b by t (0..1); both #rrggbb."""
    pa, pb = _hex(a), _hex(b)
    return "#%02X%02X%02X" % tuple(round(x + (y - x) * t) for x, y in zip(pa, pb))


def _job_icon(kind, cx, cy, size, ink, bg):
    """Small symbol for a job row, drawn with plain shapes: pin, building, cash, briefcase, clock, dot."""
    u = size / 24.0
    if kind == "pin":
        return [_circle(cx, cy - 3 * u, 8 * u, ink), _poly([(cx - 6.6 * u, cy + 1.2 * u), (cx + 6.6 * u, cy + 1.2 * u), (cx, cy + 12 * u)], ink),
                _circle(cx, cy - 3 * u, 3.2 * u, bg)]
    if kind == "building":
        return [_rect(cx - 7 * u, cy - 11 * u, 14 * u, 22 * u, ink, 1.5 * u)] + \
               [_rect(cx + dx * u, cy + dy * u, 3 * u, 3 * u, bg) for dx in (-4.5, 1.5) for dy in (-7, -1, 5)]
    if kind == "cash":
        return [_rect(cx - 12 * u, cy - 7.5 * u, 24 * u, 15 * u, ink, 3 * u), _circle(cx, cy, 3.8 * u, bg),
                _circle(cx - 8 * u, cy, 1.3 * u, bg), _circle(cx + 8 * u, cy, 1.3 * u, bg)]
    if kind == "briefcase":
        return [_rect(cx - 4.5 * u, cy - 11 * u, 9 * u, 8 * u, ink, 2 * u), _rect(cx - 2.5 * u, cy - 9 * u, 5 * u, 5 * u, bg, 1 * u),
                _rect(cx - 11 * u, cy - 5 * u, 22 * u, 16 * u, ink, 2.5 * u), _line(cx - 11 * u, cy + 1.5 * u, cx + 11 * u, cy + 1.5 * u, bg, 1.6 * u)]
    if kind == "clock":
        return [_circle(cx, cy, 11.5 * u, ink), _circle(cx, cy, 9 * u, bg), _line(cx, cy, cx, cy - 6 * u, ink, 2 * u),
                _line(cx, cy, cx + 4.5 * u, cy + 2.5 * u, ink, 2 * u)]
    return [_circle(cx, cy, 5 * u, ink)]


def _job_rows(spec, limit):
    """[(icon, LABEL, value, tone)] for the facts of a job. tone: light tile, dark tile or deadline tile."""
    rows = []
    for icon, label, value, tone in (("building", "COMPANY", spec["company"], "light"), ("pin", "LOCATION", spec["location"], "light"),
                                      ("cash", "SALARY", spec["salary"], "dark"), ("briefcase", "JOB TYPE", spec["job_type"], "light"),
                                      ("clock", "APPLY BY", spec["deadline"], "red")):
        if value:
            rows.append((icon, label, value, tone))
    for kd in spec["key_details"]:
        if kd["value"] and not any(kd["label"].strip(" :").upper() == r[1] for r in rows):
            rows.append(("dot", (kd["label"].strip(" :") or "DETAIL").upper()[:24], kd["value"], "light"))
    return rows[:limit]


def _tile(items, x, y, t, icon, tone, th):
    fill = {"light": _mix(th["pill"], "#FFFFFF", 0.9), "dark": th["pill"], "red": th["deadline"]}[tone]
    ink = {"light": th["pill"], "dark": th["accent"], "red": "#FFFFFF"}[tone]
    items.append(_rect(x, y, t, t, fill, t * 0.24))
    items.extend(_job_icon(icon, x + t / 2, y + t / 2, t * 0.5, ink, fill))


def _skyline(items, x0, x1, base, h, color, bg):
    """A calm line-art city along the bottom: buildings with window lines and one tall tower."""
    widths = [.075, .07, .095, .06, .085, .1, .07, .09, .075, .1, .07, .09]
    heights = [.40, .58, .46, .32, 1.0, .5, .66, .38, .54, .44, .62, .36]
    total = sum(widths)
    x = x0
    mark = len(items)
    for w, hf in zip(widths, heights):
        bw = (x1 - x0) * w / total
        bh = h * hf
        if hf == 1.0:  # tower with a spire and a round deck
            cx = x + bw / 2
            items.append(_poly([(cx - bw * .34, base), (cx - bw * .12, base - bh * .62), (cx, base - bh), (cx + bw * .12, base - bh * .62), (cx + bw * .34, base)], color))
            items.append(_poly([(cx - bw * .27, base), (cx - bw * .08, base - bh * .62), (cx, base - bh * .9), (cx + bw * .08, base - bh * .62), (cx + bw * .27, base)], bg))
            items.append(_circle(cx, base - bh * .62, bw * .14, color))
            items.append(_circle(cx, base - bh * .62, bw * .09, bg))
        else:
            items.append(_rect(x + 3, base - bh, bw - 6, bh, bg, 0, color, 2.5))
            yy = base - bh + 18
            while yy < base - 12:
                items.append(_line(x + 15, yy, x + bw - 15, yy, color, 1.6))
                yy += 15
        x += bw
    items.append(_line(x0, base, x1, base, color, 3))
    _tag(items, mark, "skyline")


def _country_tag(items, th, spec, right, cy, size, F):
    """Flag (or a pin) and the country in capital letters, right aligned: the top-right label of a job design."""
    label = spec["country"].upper()
    if not label:
        return
    mark = len(items)
    w = width(label, F, 700, size)
    x = right - w
    items.append(_txt(x, _baseline(cy - size, size * 2, F, 700, size), label, F, 700, size, th["pill"]))
    if th["show_image"] and spec["image"]:
        iw, ih = _contain(spec["image_ar"], size * 2.0, size * 1.35)
        items.append(_img(("media", spec["image"]), x - 16 - iw, cy - ih / 2, iw, ih, border=th["divider"] if "divider" in th else None))
    else:
        items.extend(_job_icon("pin", x - 14 - size * 0.55, cy, size * 1.3, th["pill"], th["bg"]))
    _tag(items, mark, "country")


def scene_job_social(spec, th):
    W, H = LAYOUTS[SOCIAL]["size"]
    F = "inter"
    items = [_rect(0, 0, W, H, th["bg"])]
    bar_w = 232
    items += [_rect(0, 0, bar_w, H, th["pill"]), _rect(bar_w, 0, 8, H, th["accent"])]
    hs = 128.0
    while width("NOW HIRING", F, 700, hs) > H - 150:
        hs -= 4
    items.append(_rtxt(bar_w / 2 + hs * 0.73 / 2, H - 72, "NOW HIRING", F, 700, hs, th["pill_text"]))
    items[-1]["g"] = "bar"
    x0, tw = bar_w + 8 + 54, W - bar_w - 8 - 54 - 56
    top = 56.0
    if th["show_logo"]:
        lh = 150.0
        items.append(_img(("logo",), x0, top, lh * logo_ratio(), lh))
        items[-1]["g"] = "logo"
        head = top + lh
    else:
        lh, head = 0.0, top + 40
    _country_tag(items, th, spec, W - 56, top + (lh or 80) / 2, 30, F)
    show_url = bool(th["show_url"] and spec["url"])
    sky_base = H - (58 if show_url else 24)
    sky_h = 190.0
    body_top, body_bottom = head + 70, sky_base - sky_h - 36
    pos_color, lab_color = th["pill"], _mix(th["text"], "#FFFFFF", 0.4)
    chosen = None
    for step in range(60):
        sc = 1.0 - step * 0.01
        ts, vs, ls, tile = 76 * sc * th["title_scale"], 37 * sc * th["text_scale"], 21 * sc * th["text_scale"], 84 * sc
        t_lines = wrap_balanced(spec["title"], F, 700, ts, tw)
        rows = [(i, lab, wrap(v, F, 700, vs, tw - tile - 26), tone) for i, lab, v, tone in _job_rows(spec, 6)]
        heights = [max(tile, ls * 1.5 + len(v) * vs * 1.18) for _, _, v, _ in rows]
        gap = 24 * sc
        need = 38 * sc + len(t_lines) * ts * 1.12 + 40 * sc + sum(heights) + gap * max(0, len(rows) - 1)
        ok = len(t_lines) <= 4 and not too_wide(t_lines, F, 700, ts, tw + 0.5) and all(len(v) <= 2 for _, _, v, _ in rows)
        chosen = (sc, ts, vs, ls, tile, t_lines, rows, heights, gap, need)
        if ok and need <= body_bottom - body_top:
            break
    sc, ts, vs, ls, tile, t_lines, rows, heights, gap, need = chosen
    y = body_top + max(0.0, min((body_bottom - body_top - need) / 2, 40))
    mark = len(items)
    items.append(_txt(x0, _baseline(y, 38 * sc, F, 700, 26 * sc), "POSITION", F, 700, 26 * sc, pos_color))
    y += 38 * sc
    for line in t_lines:
        items.append(_txt(x0, _baseline(y, ts * 1.12, F, 700, ts), line, F, 700, ts, th["title"]))
        y += ts * 1.12
    _tag(items, mark, "title")
    y += 40 * sc
    mark = len(items)
    for (icon, lab, vlines, tone), h in zip(rows, heights):
        _tile(items, x0, y, tile, icon, tone, th)
        block = ls * 1.5 + len(vlines) * vs * 1.18
        by = y + (max(tile, block) - block) / 2
        items.append(_txt(x0 + tile + 26, _baseline(by, ls * 1.5, F, 700, ls), lab, F, 700, ls, lab_color))
        for k, line in enumerate(vlines):
            lh_ = vs * 1.18
            items.append(_txt(x0 + tile + 26, _baseline(by + ls * 1.5 + k * lh_, lh_, F, 700, vs), line, F, 700, vs,
                              th["deadline"] if tone == "red" else th["text"]))
        y += h + gap
    _tag(items, mark, "key_details")
    _skyline(items, bar_w + 8 + 40, W, sky_base, sky_h, _mix(th["pill"], th["bg"], 0.5), th["bg"])
    if show_url:
        items.append(_txt(x0, H - 24, spec["url"], F, 700, 22 * th["text_scale"], th["pill"]))
        items[-1]["g"] = "url"
    return {"w": W, "h": H, "items": items}


def scene_job_thumb(spec, th):
    W, H = LAYOUTS[THUMB]["size"]
    F = "poppins"
    items = [_rect(0, 0, W, H, th["bg"])]
    bar_w = 150 if th["show_bar"] else 0
    if bar_w:
        items += [_rect(0, 0, bar_w, H, th["bar"]), _rect(bar_w, 0, 7, H, th["accent"])]
        hs = 62.0
        while width("NOW HIRING", F, 700, hs) > H - 90:
            hs -= 3
        items.append(_rtxt(bar_w / 2 + hs * 0.72 / 2, H - 44, "NOW HIRING", F, 700, hs, "#FFFFFF"))
        items[-1]["g"] = "bar"
    x0 = bar_w + (7 if bar_w else 0) + 56
    right, tw = W - 56, W - 56 - x0
    top = 30.0
    pill = th["bar"] if th["show_bar"] else th["title"]
    if th["show_logo"]:
        lh = 120.0
        items.append(_img(("logo",), x0, top, lh * logo_ratio(), lh))
        items[-1]["g"] = "logo"
    else:
        lh = 70.0
    ctheme = dict(th, pill=pill, divider=th["bar"])
    _country_tag(items, ctheme, spec, right, top + lh / 2, 27, F)
    body_top = top + lh + 26
    sky_base, sky_h = H - 14, 96.0
    body_bottom = H - 36
    lab_color = _mix(th["text"], "#FFFFFF", 0.4)
    tile_th = dict(th, pill=pill, accent=th["accent"])
    chosen = None
    colw = (tw - 40) / 2
    for step in range(60):
        sc = 1.0 - step * 0.01
        ts, vs, ls, tile = 62 * sc * th["title_scale"], 28 * sc * th["text_scale"], 17 * sc * th["text_scale"], 62 * sc
        t_lines = wrap_balanced(spec["title"], F, 700, ts, tw)
        rows = [(i, lab, wrap(v, F, 700, vs, colw - tile - 18), tone) for i, lab, v, tone in _job_rows(spec, 4)]
        per = math.ceil(len(rows) / 2) if rows else 0
        rh = [max(tile, ls * 1.5 + len(v) * vs * 1.2) + 16 * sc for _, _, v, _ in rows]
        h_rows = max(sum(rh[:per]), sum(rh[per:])) if rows else 0
        need = 34 * sc + len(t_lines) * ts * 1.13 + 24 * sc + h_rows
        ok = len(t_lines) <= 3 and not too_wide(t_lines, F, 700, ts, tw + 0.5) and all(len(v) <= 2 for _, _, v, _ in rows)
        chosen = (sc, ts, vs, ls, tile, t_lines, rows, rh, per, need)
        if ok and need <= body_bottom - body_top:
            break
    sc, ts, vs, ls, tile, t_lines, rows, rh, per, need = chosen
    y = body_top + max(0.0, min((body_bottom - body_top - need) / 2, 18))
    mark = len(items)
    items.append(_txt(x0, _baseline(y, 34 * sc, F, 700, 23 * sc), "POSITION", F, 700, 23 * sc, pill))
    y += 34 * sc
    for line in t_lines:
        items.append(_txt(x0, _baseline(y, ts * 1.13, F, 700, ts), line, F, 700, ts, th["title"]))
        y += ts * 1.13
    _tag(items, mark, "title")
    y += 24 * sc
    mark = len(items)
    ys = [y, y]
    for n, ((icon, lab, vlines, tone), h) in enumerate(zip(rows, rh)):
        col = 0 if n < per else 1
        x = x0 + col * (colw + 40)
        _tile(items, x, ys[col], tile, icon, tone, tile_th)
        block = ls * 1.5 + len(vlines) * vs * 1.2
        by = ys[col] + (max(tile, block) - block) / 2
        items.append(_txt(x + tile + 18, _baseline(by, ls * 1.5, F, 700, ls), lab, F, 700, ls, lab_color))
        for k, line in enumerate(vlines):
            items.append(_txt(x + tile + 18, _baseline(by + ls * 1.5 + k * vs * 1.2, vs * 1.2, F, 700, vs), line, F, 700, vs,
                              th["deadline"] if tone == "red" else th["text"]))
        ys[col] += h
    _tag(items, mark, "facts")
    _skyline(items, x0 + 330, W, sky_base, sky_h, _mix(th["bar"], th["bg"], 0.78), th["bg"])
    return {"w": W, "h": H, "items": items}


def build(layout, spec, theme=None):
    spec, th = clean_spec(spec), clean_theme(layout, theme)
    if spec["kind"] == "job":
        fn = scene_job_thumb if layout == THUMB else scene_job_social
    else:
        fn = scene_thumb if layout == THUMB else scene_social
    return apply_moves(fn(spec, th), th["moves"])


# ------------------------------------------------------------------ drawing: SVG (website)

def _n(v):
    return f"{v:.2f}".rstrip("0").rstrip(".")


def svg(layout, spec, theme=None, label="", fit="meet", extra_class="", editable=False):
    """Inline <svg> with real text. fit='slice' fills a box and crops like object-fit: cover."""
    scene = build(layout, spec, theme)
    W, H = scene["w"], scene["h"]
    cls = ("dz " + extra_class).strip()
    out = [f'<svg class="{cls}" viewBox="0 0 {W} {H}" preserveAspectRatio="xMidYMid {fit}" role="img" '
           f'aria-label="{escape(label or clean_spec(spec)["title"], True)}" xmlns="http://www.w3.org/2000/svg">']
    for it in scene["items"]:
        t = it["t"]
        g = f' data-g="{it["g"]}"' if editable and it.get("g") else ""
        if t == "rect":
            extra = g + f' rx="{_n(it["rx"])}"' if it["rx"] else ""
            if it["stroke"]:
                extra += f' stroke="{it["stroke"]}" stroke-width="{_n(it["sw"] or 2)}"'
            if it.get("crisp"):
                extra += ' shape-rendering="crispEdges"'
            out.append(f'<rect x="{_n(it["x"])}" y="{_n(it["y"])}" width="{_n(it["w"])}" height="{_n(it["h"])}" fill="{it["fill"]}"{extra}/>')
        elif t == "circle":
            out.append(f'<circle cx="{_n(it["cx"])}" cy="{_n(it["cy"])}" r="{_n(it["r"])}" fill="{it["fill"]}"{g}/>')
        elif t == "poly":
            out.append('<polygon points="' + " ".join(f"{_n(x)},{_n(y)}" for x, y in it["pts"]) + f'" fill="{it["fill"]}"{g}/>')
        elif t == "line":
            out.append(f'<line x1="{_n(it["x1"])}" y1="{_n(it["y1"])}" x2="{_n(it["x2"])}" y2="{_n(it["y2"])}" '
                       f'stroke="{it["stroke"]}" stroke-width="{_n(it["sw"])}" stroke-linecap="round"{g}/>')
        elif t == "text":
            anchor = ' text-anchor="middle"' if it["anchor"] == "middle" else ""
            out.append(f'<text x="{_n(it["x"])}" y="{_n(it["y"])}" font-family="{CSS_FAMILY[it["family"]]}" '
                       f'font-weight="{it["weight"]}" font-size="{_n(it["size"])}" fill="{it["fill"]}"{anchor}{g}>{escape(it["s"])}</text>')
        elif t == "rtext":
            out.append(f'<text transform="translate({_n(it["x"])} {_n(it["y"])}) rotate(-90)" font-family="{CSS_FAMILY[it["family"]]}" '
                       f'font-weight="{it["weight"]}" font-size="{_n(it["size"])}" fill="{it["fill"]}"{g}>{escape(it["s"])}</text>')
        elif t == "img":
            href = LOGO_URL if it["src"][0] == "logo" else f"/media/{it['src'][1]}"
            out.append(f'<image href="{href}" x="{_n(it["x"])}" y="{_n(it["y"])}" width="{_n(it["w"])}" height="{_n(it["h"])}" '
                       f'preserveAspectRatio="none"{g}/>')
            if it.get("border"):
                out.append(f'<rect x="{_n(it["x"])}" y="{_n(it["y"])}" width="{_n(it["w"])}" height="{_n(it["h"])}" fill="none" '
                           f'stroke="{it["border"]}" stroke-width="2"/>')
    out.append("</svg>")
    return "".join(out)


# ------------------------------------------------------------------ drawing: picture (social media, downloads)

def _hex(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def render(layout, spec, theme=None, load=None, scale=1.0, supersample=2):
    """PIL image (RGB). `load(name)` returns the bytes of a picture kept in the database."""
    scene = build(layout, spec, theme)
    k = scale * supersample
    W, H = int(scene["w"] * k), int(scene["h"] * k)
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    for it in scene["items"]:
        t = it["t"]
        if t == "rect":
            box = [it["x"] * k, it["y"] * k, (it["x"] + it["w"]) * k - 1, (it["y"] + it["h"]) * k - 1]
            kw = {"fill": _hex(it["fill"])}
            if it["stroke"]:
                kw.update(outline=_hex(it["stroke"]), width=max(1, int(it["sw"] * k)))
            if it["rx"]:
                d.rounded_rectangle(box, radius=it["rx"] * k, **kw)
            else:
                d.rectangle(box, **kw)
        elif t == "circle":
            d.ellipse([(it["cx"] - it["r"]) * k, (it["cy"] - it["r"]) * k, (it["cx"] + it["r"]) * k, (it["cy"] + it["r"]) * k],
                      fill=_hex(it["fill"]))
        elif t == "poly":
            d.polygon([(x * k, y * k) for x, y in it["pts"]], fill=_hex(it["fill"]))
        elif t == "line":
            d.line([it["x1"] * k, it["y1"] * k, it["x2"] * k, it["y2"] * k], fill=_hex(it["stroke"]), width=max(1, int(it["sw"] * k)))
        elif t == "text":
            font = _font(it["family"], it["weight"], it["size"] * k)
            d.text((it["x"] * k, it["y"] * k), it["s"], font=font, fill=_hex(it["fill"]),
                   anchor="ms" if it["anchor"] == "middle" else "ls")
        elif t == "rtext":
            font = _font(it["family"], it["weight"], it["size"] * k)
            asc, desc = font.getmetrics()
            layer = Image.new("RGBA", (int(font.getlength(it["s"])) + 4, asc + desc + 4), (0, 0, 0, 0))
            ImageDraw.Draw(layer).text((0, asc), it["s"], font=font, fill=_hex(it["fill"]) + (255,), anchor="ls")
            layer = layer.rotate(90, expand=True)  # a quarter turn to the left: the text now reads upwards
            img.paste(layer, (round(it["x"] * k - asc), round(it["y"] * k - layer.height)), layer)
        elif t == "img":
            pic = _picture(it["src"], load)
            if pic is not None:
                w, h = max(1, round(it["w"] * k)), max(1, round(it["h"] * k))
                pic = pic.resize((w, h), Image.LANCZOS)
                img.paste(pic, (round(it["x"] * k), round(it["y"] * k)), pic)
            if it.get("border"):
                d.rectangle([it["x"] * k, it["y"] * k, (it["x"] + it["w"]) * k - 1, (it["y"] + it["h"]) * k - 1],
                            outline=_hex(it["border"]), width=max(1, int(2 * k)))
    if supersample > 1:
        img = img.resize((int(scene["w"] * scale), int(scene["h"] * scale)), Image.LANCZOS)
    return img


def _picture(src, load):
    try:
        if src[0] == "logo":
            return Image.open(LOGO_FILE).convert("RGBA")
        data = load(src[1]) if load else None
        return Image.open(io.BytesIO(data)).convert("RGBA") if data else None
    except Exception:
        return None


def to_jpeg(img, quality=92):
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality, subsampling=0, optimize=True)
    return out.getvalue()


def to_png(img):
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


# ------------------------------------------------------------------ what a post remembers

def pack(spec, thumb_theme=None, social_theme=None, thumb_tpl=0, social_tpl=0):
    """JSON kept with a post so the website can draw its thumbnail and the admin can edit the design later."""
    return json.dumps({"v": 1, "spec": clean_spec(spec),
                       "thumb": {"tpl": int(thumb_tpl or 0), "theme": clean_theme(THUMB, thumb_theme)},
                       "social": {"tpl": int(social_tpl or 0), "theme": clean_theme(SOCIAL, social_theme)}},
                      separators=(",", ":"), ensure_ascii=False)


def unpack(text):
    """(spec, thumb_theme, social_theme, thumb_tpl, social_tpl) from a post's design JSON, or None."""
    try:
        data = json.loads(text) if text else None
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("spec"), dict):
        return None
    t, s = data.get("thumb") or {}, data.get("social") or {}
    return (clean_spec(data["spec"]), clean_theme(THUMB, t.get("theme")), clean_theme(SOCIAL, s.get("theme")),
            int(t.get("tpl") or 0), int(s.get("tpl") or 0))


@functools.lru_cache(maxsize=512)
def post_svg(design_json, layout, label, fit):
    got = unpack(design_json)
    if not got:
        return ""
    spec, tt, st = got[0], got[1], got[2]
    return svg(layout, spec, tt if layout == THUMB else st, label, fit)


# ------------------------------------------------------------------ database helpers (used by the admin page and the Gemini connector)

A = None  # the app module, set by init()
COUNTRY_CODES = {  # for 'country': 'Australia' -> flag. Gemini can also send the two-letter 'country_code' directly.
    "australia": "au", "austria": "at", "belgium": "be", "brazil": "br", "brunei": "bn", "canada": "ca", "china": "cn",
    "czech republic": "cz", "czechia": "cz", "denmark": "dk", "egypt": "eg", "estonia": "ee", "finland": "fi",
    "france": "fr", "germany": "de", "greece": "gr", "hong kong": "hk", "hungary": "hu", "iceland": "is", "india": "in",
    "indonesia": "id", "ireland": "ie", "italy": "it", "japan": "jp", "jordan": "jo", "kazakhstan": "kz", "korea": "kr",
    "south korea": "kr", "latvia": "lv", "lithuania": "lt", "luxembourg": "lu", "malaysia": "my", "malta": "mt",
    "netherlands": "nl", "the netherlands": "nl", "new zealand": "nz", "norway": "no", "oman": "om", "pakistan": "pk",
    "poland": "pl", "portugal": "pt", "qatar": "qa", "romania": "ro", "russia": "ru", "saudi arabia": "sa",
    "singapore": "sg", "slovakia": "sk", "slovenia": "si", "south africa": "za", "spain": "es", "sweden": "se",
    "switzerland": "ch", "taiwan": "tw", "thailand": "th", "turkey": "tr", "turkiye": "tr", "united arab emirates": "ae",
    "uae": "ae", "united kingdom": "gb", "uk": "gb", "england": "gb-eng", "scotland": "gb-sct", "wales": "gb-wls",
    "united states": "us", "usa": "us", "us": "us", "vietnam": "vn", "european union": "eu", "europe": "eu",
}
MAX_TEMPLATES = 30


class DesignError(ValueError):
    """Something the admin or the AI should read and fix."""


def media_loader(con):
    def load(name):
        row = con.execute("SELECT data FROM media WHERE name=?", (name,)).fetchone()
        return bytes(row["data"]) if row else None
    return load


def image_ratio(con, name):
    data = media_loader(con)(name)
    if not data:
        raise DesignError("That picture is no longer stored. Upload it again.")
    with Image.open(io.BytesIO(data)) as im:
        return im.width / im.height


def store_picture(con, flat, name=None):
    """Keep a PIL image as JPEG in the media table; returns (name, width/height)."""
    return (A.put_media(con, flat, 92) if not name else _put_named(con, name, flat)), flat.width / flat.height


def _put_named(con, name, flat):
    out = io.BytesIO()
    flat.save(out, "JPEG", quality=92)
    con.execute("INSERT INTO media(name, data) VALUES(?,?) ON CONFLICT(name) DO UPDATE SET data=excluded.data", (name, out.getvalue()))
    return name


def flag_code(value):
    text = " ".join(str(value or "").lower().replace("_", " ").split())
    if re.fullmatch(r"[a-z]{2}(-[a-z]{2,3})?", text):
        return text
    return COUNTRY_CODES.get(text, "")


def flag_picture(con, country):
    """(media name, ratio) of a country flag from flagcdn.com (kept after the first download), or raises DesignError."""
    import requests
    code = flag_code(country)
    if not code:
        raise DesignError(f"I do not know the country '{country}'. Use the two-letter code, for example au, gb, de, us.")
    name = f"flag-{code}.jpg"
    if con.execute("SELECT 1 FROM media WHERE name=?", (name,)).fetchone():
        return name, image_ratio(con, name)
    try:
        r = requests.get(f"https://flagcdn.com/w640/{code}.png", timeout=10, headers={"User-Agent": "ScholarHuntBot/1.0"})
        r.raise_for_status()
        flat = A.flatten_image(io.BytesIO(r.content))
    except Exception as e:
        raise DesignError(f"Could not download the flag '{code}' ({e.__class__.__name__}). Upload a picture instead.")
    return store_picture(con, flat, name)


def default_template(con, layout):
    try:
        return int(A.get_setting(con, f"design_default_{layout}") or 0)
    except ValueError:
        return 0


def list_templates(con, layout=None):
    sql, args = "SELECT * FROM design_templates", ()
    if layout:
        sql, args = sql + " WHERE layout=?", (layout,)
    return con.execute(sql + " ORDER BY name", args).fetchall()


def find_template(con, layout, ref):
    """Template row from an id or a name (any case); None for 'default' / empty."""
    if ref in (None, "", 0, "0"):
        return None
    for r in list_templates(con, layout):
        if str(r["id"]) == str(ref) or r["name"].lower() == str(ref).strip().lower():
            return r
    raise DesignError(f"There is no saved {LAYOUTS[layout]['name'].lower()} template '{ref}'. See list_design_templates.")


def find_template_or_none(con, layout, ref):
    try:
        return find_template(con, layout, ref)
    except DesignError:
        return None


def template_theme(con, layout, ref=None):
    """(theme, template id) for a named template, or for the admin's default one, or the built-in look."""
    row = find_template(con, layout, ref) if ref not in (None, "", "default") else None
    if row is None and ref in (None, "", "default"):
        d = default_template(con, layout)
        row = next((r for r in list_templates(con, layout) if r["id"] == d), None) if d else None
    if row is None:
        return clean_theme(layout), 0
    try:
        return clean_theme(layout, json.loads(row["theme"])), row["id"]
    except ValueError:
        return clean_theme(layout), 0


def make_post_images(con, spec, thumb_theme=None, social_theme=None, thumb_tpl=0, social_tpl=0):
    """Draw both pictures and keep them. Returns (thumb_media, social_media, design_json). Nothing is committed here."""
    spec = clean_spec(spec)
    if not spec["title"]:
        raise DesignError("The design needs a title.")
    if not spec["qr_url"] and site_base():  # a new post: choose its address now so the QR code can point at it
        spec["qr_url"] = f"{site_base()}/post/{make_slug(con, spec['title'])}"
    load = media_loader(con)
    thumb = to_jpeg(render(THUMB, spec, thumb_theme, load, 1), 90)
    social = to_jpeg(render(SOCIAL, spec, social_theme, load, 1), 92)
    names = []
    for data in (thumb, social):
        name = uuid.uuid4().hex + ".jpg"
        con.execute("INSERT INTO media(name, data) VALUES(?,?)", (name, data))
        names.append(name)
    return names[0], names[1], pack(spec, thumb_theme, social_theme, thumb_tpl, social_tpl)


def design_image_names(design_json):
    """Media files a post's design holds on to besides the two pictures (shared flags are never listed)."""
    got = unpack(design_json)
    name = got[0]["image"] if got else ""
    return (name,) if name and not name.startswith("flag-") else ()


# ------------------------------------------------------------------ admin pages

def example_spec():
    return {"title": "University of Sydney RTP Scholarship 2027",
            "intro": "Applications are now open for the Australian Government Research Training Program (RTP) International "
                     "Scholarship 2027 at the University of Sydney, Australia, supporting international postgraduate research students.",
            "facts": [{"label": "Organisation", "value": "University of Sydney"},
                      {"label": "Degree Level Required", "value": "Master by Research and PhD"},
                      {"label": "Host Country", "value": "Australia"},
                      {"label": "Funding Type", "value": "Fully Funded with Living Stipend"}],
            "key_details": [{"label": "Provider", "value": "University of Sydney, Australia"},
                            {"label": "Funding", "value": "Fully Funded"},
                            {"label": "Open to All Nationalities", "value": "Yes"},
                            {"label": "Degree Level", "value": "Master by Research and PhD"}],
            "benefits": ["AUD $44,293 annual living stipend (2027 rate)", "100% tuition fee offset coverage",
                         "Overseas Student Health Cover (OSHC)", "Relocation and thesis allowances included"],
            "fields": ["Engineering", "Medicine and Health", "Science", "Arts and Social Sciences", "Business", "Law",
                       "Architecture and Planning", "Education", "Music", "Computer Science"],
            "deadline": "18 December 2026"}


def init(app_module):
    global A
    A = app_module
    app = A.app
    from flask import Response, abort, jsonify, render_template, request, session

    def body():
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else abort(400, "Send JSON.")

    def state(con, post):
        """Everything the page needs: spec, both looks, saved templates."""
        spec, tt, st, ttpl, stpl = None, None, None, 0, 0
        if post:
            got = unpack(post["design"])
            if got:
                spec, tt, st, ttpl, stpl = got
            else:
                spec = {"title": post["title"], "kind": "job" if post["category"] == "jobs" else ""}
        if spec is None:
            spec = example_spec()
        if tt is None:
            tt, ttpl = template_theme(con, THUMB)
        if st is None:
            st, stpl = template_theme(con, SOCIAL)
        spec = clean_spec(spec)
        if post and site_base():  # the QR code opens this very post
            spec["qr_url"] = f"{site_base()}/post/{post['slug']}"
        if not spec["url"]:
            import connector
            spec["url"] = connector.site_name(con)
        if spec["image"]:
            try:
                spec["image_ar"] = round(image_ratio(con, spec["image"]), 4)
            except DesignError:
                spec["image"] = ""
        return {"spec": spec, "themes": {THUMB: tt, SOCIAL: st}, "tpl": {THUMB: ttpl, SOCIAL: stpl},
                "defaults": {THUMB: default_template(con, THUMB), SOCIAL: default_template(con, SOCIAL)},
                "templates": [{"id": r["id"], "name": r["name"], "layout": r["layout"], "theme": clean_theme(r["layout"], json.loads(r["theme"] or "{}"))}
                              for r in list_templates(con)],
                "fields": {k: [list(f) for f in v] for k, v in THEME_FIELDS.items()},
                "builtin": {k: clean_theme(k) for k in LAYOUTS},
                "post": {"id": post["id"], "title": post["title"]} if post else None}

    def parse(data):
        spec = clean_spec(data.get("spec"))
        th = data.get("themes") if isinstance(data.get("themes"), dict) else {}
        return spec, clean_theme(THUMB, th.get(THUMB)), clean_theme(SOCIAL, th.get(SOCIAL))

    @app.get("/admin/designer", endpoint="designer_page")
    @A.admin_required
    def designer_page():
        con = A.db()
        post = None
        if request.args.get("post", type=int):
            post = con.execute("SELECT * FROM posts WHERE id=?", (request.args.get("post", type=int),)).fetchone() or abort(404)
        return render_template("designer.html", data=state(con, post), layouts=LAYOUTS)

    @app.post("/admin/designer/preview", endpoint="designer_preview")
    @A.admin_required
    def designer_preview():
        spec, tt, st = parse(body())
        spec_title = spec["title"] or "Your scholarship title"
        spec["title"] = spec_title
        return jsonify(thumb=svg(THUMB, spec, tt, editable=True), social=svg(SOCIAL, spec, st, editable=True))

    @app.post("/admin/designer/extra-preview", endpoint="designer_extra_preview")
    @A.admin_required
    def designer_extra_preview():
        """Preview the approved v10 flyer used only by the extra Facebook/Instagram accounts."""
        import extra_flyer

        data = body()
        raw_spec = data.get("spec") if isinstance(data.get("spec"), dict) else {}
        spec, _tt, _st = parse(data)
        if not spec["title"]:
            return jsonify(error="Write a title first."), 400
        if not spec["country"]:
            spec["country"] = _text(raw_spec.get("country_code") or raw_spec.get("flag")
                                    or raw_spec.get("host_country"), 60)
        if not spec["country"]:
            for row in [*spec["facts"], *spec["key_details"]]:
                if "country" in row["label"].lower() and row["value"]:
                    spec["country"] = row["value"]
                    break
        if data.get("post") and site_base():
            post = A.db().execute("SELECT slug FROM posts WHERE id=?",
                                  (int(data.get("post") or 0),)).fetchone()
            if post:
                spec["qr_url"] = f"{site_base()}/post/{post['slug']}"

        load = media_loader(A.db())
        flag_image = load(spec["image"]) if spec["image"].startswith("flag-") else None
        if not flag_image:
            code = flag_code(spec["country"])
            flag_image = load(f"flag-{code}.jpg") if code else None
        try:
            img = extra_flyer.extra_accounts_flyer(spec, flag_image=flag_image)
        except DesignError as e:
            return jsonify(error=str(e)), 400
        return Response(to_png(img), mimetype="image/png")

    @app.post("/admin/designer/render", endpoint="designer_render")
    @A.admin_required
    def designer_render():
        data = body()
        layout = data.get("layout") if data.get("layout") in LAYOUTS else THUMB
        spec, tt, st = parse(data)
        if not spec["title"]:
            return jsonify(error="Write a title first."), 400
        scale = 2.0 if data.get("scale") == 2 else 1.0
        img = render(layout, spec, tt if layout == THUMB else st, media_loader(A.db()), scale)
        raw = to_png(img)
        slug = re.sub(r"[^a-z0-9]+", "-", spec["title"].lower()).strip("-")[:50] or "design"
        name = f"{slug}-{'thumbnail' if layout == THUMB else 'social'}.png"
        return Response(raw, mimetype="image/png", headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/admin/designer/upload", endpoint="designer_upload")
    @A.admin_required
    def designer_upload():
        f = request.files.get("file")
        if not f:
            return jsonify(error="No file received."), 400
        try:
            flat = A.flatten_image(f.stream)
        except ValueError as e:
            return jsonify(error=str(e)), 400
        con = A.db()
        name, ratio = store_picture(con, flat)
        con.commit()
        return jsonify(image=name, image_ar=round(ratio, 4))

    @app.post("/admin/designer/flag", endpoint="designer_flag")
    @A.admin_required
    def designer_flag():
        con = A.db()
        try:
            name, ratio = flag_picture(con, body().get("country"))
        except DesignError as e:
            con.rollback()
            return jsonify(error=str(e)), 400
        con.commit()
        return jsonify(image=name, image_ar=round(ratio, 4))

    @app.post("/admin/designer/template", endpoint="designer_template")
    @A.admin_required
    def designer_template():
        data = body()
        layout = data.get("layout")
        name = " ".join(str(data.get("name") or "").split())[:60]
        if layout not in LAYOUTS or not name:
            return jsonify(error="Give the template a name."), 400
        con = A.db()
        theme = json.dumps(clean_theme(layout, data.get("theme")))
        old = next((r for r in list_templates(con, layout) if r["name"].lower() == name.lower()), None)
        if old:
            con.execute("UPDATE design_templates SET theme=? WHERE id=?", (theme, old["id"]))
            tid = old["id"]
        else:
            if len(list_templates(con, layout)) >= MAX_TEMPLATES:
                return jsonify(error=f"You can keep {MAX_TEMPLATES} templates per kind. Delete one first."), 400
            tid = con.execute("INSERT INTO design_templates(name, layout, theme, created_at) VALUES(?,?,?,?) RETURNING id",
                              (name, layout, theme, A.now_utc().isoformat())).fetchone()["id"]
        con.commit()
        return jsonify(templates=state(con, None)["templates"], id=tid)

    @app.post("/admin/designer/template/<int:tid>/delete", endpoint="designer_template_delete")
    @A.admin_required
    def designer_template_delete(tid):
        con = A.db()
        row = con.execute("SELECT * FROM design_templates WHERE id=?", (tid,)).fetchone() or abort(404)
        con.execute("DELETE FROM design_templates WHERE id=?", (tid,))
        if default_template(con, row["layout"]) == tid:
            A.set_setting(con, f"design_default_{row['layout']}", "")
        con.commit()
        return jsonify(ok=True)

    @app.post("/admin/designer/default", endpoint="designer_default")
    @A.admin_required
    def designer_default():
        data = body()
        layout = data.get("layout")
        if layout not in LAYOUTS:
            abort(400)
        tid = int(data.get("id") or 0)
        con = A.db()
        if tid and not con.execute("SELECT 1 FROM design_templates WHERE id=? AND layout=?", (tid, layout)).fetchone():
            abort(404)
        A.set_setting(con, f"design_default_{layout}", str(tid or ""))
        con.commit()
        return jsonify(ok=True)

    @app.post("/admin/designer/apply", endpoint="designer_apply")
    @A.admin_required
    def designer_apply():
        """Draw the design again and put it on an existing post (website thumbnail + social picture)."""
        data = body()
        con = A.db()
        post = con.execute("SELECT * FROM posts WHERE id=?", (int(data.get("post") or 0),)).fetchone() or abort(404)
        spec, tt, st = parse(data)
        if site_base():
            spec["qr_url"] = f"{site_base()}/post/{post['slug']}"
        tpl = data.get("tpl") if isinstance(data.get("tpl"), dict) else {}
        try:
            thumb, social, design = make_post_images(con, spec, tt, st, tpl.get(THUMB), tpl.get(SOCIAL))
        except DesignError as e:
            con.rollback()
            return jsonify(error=str(e)), 400
        con.execute("UPDATE posts SET thumb=?, social_image=?, design=? WHERE id=?", (thumb, social, design, post["id"]))
        A.drop_media(con, (post["thumb"], post["social_image"], *design_image_names(post["design"])),
                     keep=(thumb, social, *design_image_names(design)))
        con.commit()
        return jsonify(ok=True, message="Saved. The website shows the new thumbnail now. Posts already sent to social media are not changed.")

    app.jinja_env.globals["design_svg"] = design_svg_for


def design_svg_for(post, layout=THUMB, fit="meet"):
    """Markup for a post's own design (inline SVG), or '' when the post uses an uploaded picture."""
    from markupsafe import Markup
    try:
        text = post["design"]
    except (KeyError, IndexError):
        return ""
    if not text:
        return ""
    out = post_svg(text, layout, post["title"], fit)
    return Markup(out) if out else ""
