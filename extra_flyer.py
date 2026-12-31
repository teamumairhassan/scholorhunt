"""Extra-accounts flyer: the v10 design Umair approved on 2026-12-29 for the NEW
extra Facebook/Instagram accounts (Fully Funded Scholarships Daily / Study
Abroad Scholarships). This is a SEPARATE template alongside designer.py: it
does not change the existing website thumbnail or social-post designs, and
nothing in the existing posting flow calls it yet.

Design (1240x1620, white): bigger ScholarHunt logo (tagline cropped) and the
host-country flag as a pair close to the centre, breathing space, centred bold
headline, intro, black underlined Key Details/Benefits/Fields headings with
black bullets, deadline value in red text (no pill/border), plain QR code to
the post URL with "Scan to apply", faint logo watermark, famous-building
landmark of the host country bottom-right. No corner strips, no share tab,
no country map.

Usage:
    from extra_flyer import extra_accounts_flyer
    img = extra_accounts_flyer(spec)            # PIL Image, 1240x1620
    jpeg_bytes = extra_accounts_flyer_jpeg(spec)

`spec` accepts either the designer.py spec shape (title, intro, country,
key_details=[{label, value}], benefits, fields, deadline, qr_url) or the
flat flyer shape used while designing it (host_country, degree_level,
funding_type, nationality, application_fee, flag). An optional real flag
picture (PIL image or bytes, e.g. the flagcdn flag designer.flag_picture
stores) can be passed as flag_image; otherwise a simple drawn flag is used.
"""
import io
import math
import os

from PIL import Image, ImageDraw, ImageFont

import designer

W, H = 1240, 1620
M = 48
INK = (17, 24, 39)
NAVY = (10, 28, 70)
BLACK = (0, 0, 0)
RED = (190, 18, 42)
GREY = (55, 65, 81)

_FONT_FILES = {"body": "Inter-Regular.otf", "bold": "Inter-Bold.otf",
               "head": "Poppins-Bold.ttf"}


def _font(name, size):
    return ImageFont.truetype(os.path.join(designer.FONT_DIR, _FONT_FILES[name]),
                              max(8, int(round(size))))


def _wrap(draw, text, fnt, max_w):
    words, lines, cur = str(text or "").split(), [], ""
    for wd in words:
        t = (cur + " " + wd).strip()
        if draw.textlength(t, font=fnt) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = wd
    if cur:
        lines.append(cur)
    return lines


# ------------------------------------------------------------------ logo

def _logo_image():
    logo = Image.open(designer.LOGO_FILE).convert("RGBA")
    bg = Image.new("RGBA", logo.size, "white")
    bg.alpha_composite(logo)
    logo = bg.convert("RGB")
    bbox = logo.convert("L").point(lambda p: 255 if p < 245 else 0).getbbox()
    return logo.crop(bbox) if bbox else logo


def _cropped_logo(drop_tagline=False):
    logo = _logo_image()
    if drop_tagline:
        # Remove the "Discover. Apply. Achieve." tagline so the mark itself can
        # be bigger: it is the last separated band of ink, and only present
        # when there are 3+ bands (cap / wordmark / tagline). The repo logo
        # has no tagline band, so it is left whole.
        mask = logo.convert("L").point(lambda p: 255 if p < 245 else 0)
        px = mask.load()
        runs, start = [], None
        for y in range(logo.height):
            ink = any(px[x, y] for x in range(logo.width))
            if ink and start is None:
                start = y
            if not ink and start is not None:
                if y - start > 2:
                    runs.append((start, y))
                start = None
        if start is not None and logo.height - start > 2:
            runs.append((start, logo.height))
        if len(runs) >= 3:
            logo = logo.crop((0, 0, logo.width, runs[-2][1]))
    return logo


def _watermark(im):
    logo = _cropped_logo().convert("RGBA")
    px = logo.load()
    for yy in range(logo.height):
        for xx in range(logo.width):
            r, g, b, a = px[xx, yy]
            px[xx, yy] = (255, 255, 255, 0) if r > 242 and g > 242 and b > 242 else (r, g, b, 13)
    logo = logo.resize((560, int(640 * logo.height / logo.width)), Image.LANCZOS)
    im.paste(logo, ((W - logo.width) // 2, 520), logo)


# ------------------------------------------------------------------ flags (drawn fallback)

def _star(draw, cx, cy, r, points=7):
    pts = []
    for i in range(points * 2):
        ang = -math.pi / 2 + i * math.pi / points
        rad = r if i % 2 == 0 else r * 0.45
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    draw.polygon(pts, fill="white")


def _australia_flag(w=248, h=162):
    s = 4
    im = Image.new("RGB", (w * s, h * s), "#00008B")
    d = ImageDraw.Draw(im)
    cw, ch = w * s // 2, h * s // 2
    for a, b in [((0, 0), (cw, ch)), ((0, ch), (cw, 0))]:
        d.line([a, b], fill="white", width=15 * s)
    for a, b in [((0, 0), (cw, ch)), ((0, ch), (cw, 0))]:
        d.line([a, b], fill="#C8102E", width=6 * s)
    d.rectangle([cw * 0.35, 0, cw * 0.65, ch], fill="white")
    d.rectangle([0, ch * 0.31, cw, ch * 0.69], fill="white")
    d.rectangle([cw * 0.42, 0, cw * 0.58, ch], fill="#C8102E")
    d.rectangle([0, ch * 0.40, cw, ch * 0.60], fill="#C8102E")
    _star(d, cw // 2, int(h * s * 0.75), 19 * s)
    for x, y, r in [(0.75, 0.17, 10), (0.75, 0.80, 10), (0.63, 0.48, 10),
                    (0.86, 0.48, 10), (0.80, 0.61, 6)]:
        _star(d, int(w * s * x), int(h * s * y), r * s, points=5)
    return im.resize((w, h), Image.LANCZOS)


def _drawn_flag(code, w=210, h=137):
    """Simple drawn flag for common host countries; labelled tile otherwise.
    Pass flag_image to extra_accounts_flyer() for a real flag picture."""
    c = (code or "").lower()
    if c == "au":
        return _australia_flag(w, h)
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    stripes = {"de": ["#000000", "#DD0000", "#FFCE00"], "nl": ["#AE1C28", "#FFFFFF", "#21468B"],
               "at": ["#ED2939", "#FFFFFF", "#ED2939"], "es": ["#AA151B", "#F1BF00", "#AA151B"],
               "it": ["#009246", "#FFFFFF", "#CE2B37"], "fr": ["#0055A4", "#FFFFFF", "#EF4135"],
               "be": ["#000000", "#FDDA24", "#EF3340"], "ie": ["#169B62", "#FFFFFF", "#FF883E"],
               "pl": ["#FFFFFF", "#DC143C"], "sg": ["#EF3340", "#FFFFFF"], "id": ["#E70011", "#FFFFFF"]}
    if c in stripes:
        cols = stripes[c]
        vert = c in ("it", "fr", "be", "ie")
        for i, col in enumerate(cols):
            if vert:
                d.rectangle([w * i // len(cols), 0, w * (i + 1) // len(cols), h], fill=col)
            else:
                d.rectangle([0, h * i // len(cols), w, h * (i + 1) // len(cols)], fill=col)
    elif c in ("se", "no", "dk", "fi"):  # nordic cross
        bg, cross = {"se": ("#006AA7", "#FECC00"), "dk": ("#C8102E", "#FFFFFF"),
                     "fi": ("#FFFFFF", "#002F6C"), "no": ("#BA0C2F", "#FFFFFF")}[c]
        d.rectangle([0, 0, w, h], fill=bg)
        d.rectangle([w * 0.28, 0, w * 0.44, h], fill=cross)
        d.rectangle([0, h * 0.42, w, h * 0.58], fill=cross)
        if c == "no":
            d.rectangle([w * 0.32, 0, w * 0.40, h], fill="#00205B")
            d.rectangle([0, h * 0.46, w, h * 0.54], fill="#00205B")
    elif c == "ch":
        d.rectangle([0, 0, w, h], fill="#DA291C")
        d.rectangle([w * 0.42, h * 0.2, w * 0.58, h * 0.8], fill="#FFFFFF")
        d.rectangle([w * 0.3, h * 0.42, w * 0.7, h * 0.58], fill="#FFFFFF")
    elif c == "jp":
        d.ellipse([w * 0.38, h * 0.28, w * 0.62, h * 0.72], fill="#BC002D")
    elif c == "kr":
        d.ellipse([w * 0.38, h * 0.28, w * 0.62, h * 0.72], fill="#CD2E3A")
        d.pieslice([w * 0.38, h * 0.28, w * 0.62, h * 0.72], 0, 180, fill="#0047A0")
    elif c == "tr":
        d.rectangle([0, 0, w, h], fill="#E30A17")
        d.ellipse([w * 0.22, h * 0.22, w * 0.58, h * 0.78], fill="#FFFFFF")
        d.ellipse([w * 0.30, h * 0.30, w * 0.60, h * 0.70], fill="#E30A17")
    elif c == "cn":
        d.rectangle([0, 0, w, h], fill="#DE2910")
        d.ellipse([w * 0.08, h * 0.1, w * 0.24, h * 0.38], fill="#FFDE00")
    elif c in ("gb", "nz"):  # simplified union jack
        d.rectangle([0, 0, w, h], fill="#012169")
        jw, jh = (w, h) if c == "gb" else (w // 2, h // 2)
        d.line([0, 0, jw, jh], fill="#FFFFFF", width=12)
        d.line([0, jh, jw, 0], fill="#FFFFFF", width=12)
        d.rectangle([jw * 0.42, 0, jw * 0.58, jh], fill="#C8102E")
        d.rectangle([0, jh * 0.4, jw, jh * 0.6], fill="#C8102E")
        if c != "gb":
            for x, y in [(0.25, 0.75), (0.72, 0.3), (0.8, 0.55), (0.72, 0.8)]:
                d.ellipse([w * x - 6, h * y - 6, w * x + 6, h * y + 6], fill="#FFFFFF")
    elif c == "us":
        for i in range(13):
            d.rectangle([0, h * i // 13, w, h * (i + 1) // 13],
                        fill="#B22234" if i % 2 == 0 else "#FFFFFF")
        d.rectangle([0, 0, w * 0.42, h * 7 // 13], fill="#3C3B6E")
    elif c == "ca":
        d.rectangle([0, 0, w * 0.25, h], fill="#D80621")
        d.rectangle([w * 0.75, 0, w, h], fill="#D80621")
        d.polygon([(w * 0.5, h * 0.18), (w * 0.58, h * 0.45), (w * 0.66, h * 0.42),
                   (w * 0.56, h * 0.62), (w * 0.53, h * 0.82), (w * 0.47, h * 0.82),
                   (w * 0.44, h * 0.62), (w * 0.34, h * 0.42), (w * 0.42, h * 0.45)], fill="#D80621")
    else:
        d.rectangle([0, 0, w, h], fill="#E8EEF6")
        d.text((w // 2, h // 2), (code or "?").upper(), font=_font("head", 40),
               fill=BLACK, anchor="mm")
    return im


def _flag(code, flag_image=None, w=210, h=137):
    # designer.py social style: plain rectangle flag, thin navy border, square corners
    if flag_image is not None:
        im = flag_image if isinstance(flag_image, Image.Image) \
            else Image.open(io.BytesIO(flag_image))
        im = im.convert("RGB").resize((w, h), Image.LANCZOS)
    else:
        im = _drawn_flag(code, w, h).convert("RGB")
    out = im.convert("RGBA")
    ImageDraw.Draw(out).rectangle([0, 0, w - 1, h - 1], outline=NAVY + (255,), width=3)
    return out


# ------------------------------------------------------------------ landmarks (own drawings)

def _canvas(size=(460, 420)):
    s = 3
    layer = Image.new("RGBA", (size[0] * s, size[1] * s), (0, 0, 0, 0))
    return layer, ImageDraw.Draw(layer), s, size


def _opera_house():
    """Sydney Opera House (Australia)."""
    layer, d, s, size = _canvas()

    def P(pts, **kw):
        d.polygon([(x * s, y * s) for x, y in pts], **kw)

    def L(pts, **kw):
        d.line([(x * s, y * s) for x, y in pts], **kw)

    def R(box, **kw):
        d.rectangle([v * s for v in box], **kw)

    shell = (245, 247, 250, 255)
    shade = (203, 216, 232, 255)
    edge = (120, 140, 170, 255)
    podium = (176, 132, 96, 255)
    podium_d = (140, 102, 72, 255)
    base = 330
    for i, wy in enumerate(range(base + 34, base + 78, 14)):  # water
        L([(30 + (18 if i % 2 else 0), wy), (120, wy - 6), (210, wy),
           (300, wy - 6), (420, wy)], fill=(120, 180, 225, 200), width=5 * s)
    P([(36, base + 30), (424, base + 30), (400, base), (60, base)], fill=podium)
    R([60, base - 14, 400, base], fill=podium_d)

    def sail(cx, h, w, fill):
        pts = []
        for t in [i / 20 for i in range(21)]:
            pts.append((cx - w / 2 + (w / 2) * (t ** 1.6), base - 14 - h * (t ** 0.85)))
        for t in [i / 20 for i in range(20, -1, -1)]:
            pts.append((cx + (w / 2) * ((1 - t) ** 0.55), base - 14 - h * t))
        P(pts, fill=fill, outline=edge, width=3 * s)
        for f in (0.35, 0.6, 0.82):
            L([(cx - w / 2 + w * f * 0.55, base - 16),
               (cx - w * 0.06, base - 14 - h * (0.55 + 0.3 * f))],
              fill=(170, 188, 212, 255), width=2 * s)

    sail(356, 150, 92, shade)
    sail(322, 196, 104, shell)
    sail(268, 238, 112, shade)
    sail(206, 292, 128, shell)
    sail(140, 238, 104, shade)
    sail(96, 168, 84, shell)
    for gx in (96, 140, 206, 268, 322):  # glass fronts
        P([(gx - 26, base - 14), (gx, base - 64), (gx + 26, base - 14)],
          fill=(90, 140, 190, 220))
    return layer.resize(size, Image.LANCZOS)


def _stockholm():
    """Stockholm skyline (Sweden): City Hall tower with three crowns, church
    spire, dome and rooftops, bottom-aligned in the landmark canvas."""
    layer, d, s, size = _canvas()
    back = (110, 140, 168, 255)
    front = (30, 52, 82, 255)
    gold = (212, 160, 32, 255)
    base = 372
    ox = -5  # skyline drawn 470 wide, centred on the 460 canvas

    def R(box, fill):
        d.rectangle([(box[0] + ox) * s, box[1] * s, (box[2] + ox) * s, box[3] * s], fill=fill)

    def P(pts, fill):
        d.polygon([((x + ox) * s, y * s) for x, y in pts], fill=fill)

    def L(pts, fill, width):
        d.line([((x + ox) * s, y * s) for x, y in pts], fill=fill, width=width * s)

    for x, bw, bh in [(0, 70, 104), (60, 60, 136), (300, 66, 120), (356, 58, 148), (406, 64, 108)]:
        R([x, base - bh, x + bw, base], back)
        P([(x - 4, base - bh), (x + bw + 4, base - bh), (x + bw // 2, base - bh - 44)], back)
    d.pieslice([(318 + ox) * s, (base - 216) * s, (386 + ox) * s, (base - 80) * s],
               180, 360, fill=back)
    R([348, base - 244, 356, base - 208], back)
    R([92, base - 168, 122, base], front)  # church spire
    P([(88, base - 168), (126, base - 168), (107, base - 300)], front)
    L([(107, base - 300), (107, base - 324)], front, 3)
    R([150, base - 124, 300, base], front)  # City Hall block + tower
    P([(146, base - 124), (304, base - 124), (288, base - 164), (162, base - 164)], front)
    R([196, base - 300, 238, base], front)
    R([190, base - 316, 244, base - 296], front)
    L([(217, base - 316), (217, base - 352)], front, 4)
    for cx, cy in [(217, base - 360), (204, base - 336), (230, base - 336)]:
        P([(cx - 8, cy + 6), (cx - 8, cy - 4), (cx - 3, cy + 1), (cx, cy - 7),
           (cx + 3, cy + 1), (cx + 8, cy - 4), (cx + 8, cy + 6)], gold)
    for x, bw, bh in [(0, 86, 80), (118, 44, 60), (292, 80, 88), (366, 104, 72)]:
        R([x, base - bh, x + bw, base], front)
        P([(x - 3, base - bh), (x + bw + 3, base - bh), (x + bw // 2, base - bh - 32)], front)
    for wx in range(160, 292, 18):
        for wy in (base - 96, base - 60):
            R([wx, wy, wx + 7, wy + 20], (240, 220, 160, 255))
    R([0, base, 470, base + 10], front)
    layer = layer.resize(size, Image.LANCZOS)
    return layer.resize((400, int(size[1] * 400 / size[0])), Image.LANCZOS)


def _generic_landmark():
    """Fallback: simple university building with columns and a small tower."""
    layer, d, s, size = _canvas()

    def P(pts, **kw):
        d.polygon([(x * s, y * s) for x, y in pts], **kw)

    def R(box, **kw):
        d.rectangle([v * s for v in box], **kw)

    def E(box, **kw):
        d.ellipse([v * s for v in box], **kw)

    navy = (10, 28, 70, 255)
    stone = (232, 226, 214, 255)
    stone_d = (196, 186, 166, 255)
    base = 344
    R([46, base, 414, base + 22], fill=stone_d)
    R([66, base - 18, 394, base], fill=stone)
    for i in range(6):
        x = 92 + i * 50
        R([x, base - 150, x + 24, base - 18], fill=stone, outline=stone_d, width=2 * s)
    R([56, base - 176, 404, base - 150], fill=stone_d)
    P([(46, base - 176), (414, base - 176), (230, base - 248)], fill=navy)
    E([218, base - 226, 242, base - 202], fill=(245, 166, 35, 255))
    R([224, base - 292, 236, base - 248], fill=navy)
    P([(212, base - 292), (248, base - 292), (230, base - 326)], fill=(190, 18, 42, 255))
    R([206, base - 96, 254, base - 18], fill=navy)
    return layer.resize(size, Image.LANCZOS)


LANDMARKS = {"au": _opera_house, "se": _stockholm}  # extend per country; fallback generic


# ------------------------------------------------------------------ content

def _normalise(raw):
    """Accept the designer spec shape or the flat flyer shape; return flyer data."""
    raw = raw if isinstance(raw, dict) else {}
    spec = designer.clean_spec(raw)
    code = designer.flag_code(raw.get("flag") or raw.get("country_code")
                              or spec["country"] or raw.get("host_country"))
    kd = [(k["label"], k["value"]) for k in (spec["key_details"] or spec["facts"])
          if "deadline" not in k["label"].lower()]
    if not kd:  # flat shape
        kd = [("Host Country:", raw.get("host_country") or spec["country"]),
              ("Degree Level:", raw.get("degree_level")),
              ("Funding Type:", raw.get("funding_type")),
              ("Nationality:", raw.get("nationality"))]
        kd = [(label, str(v)) for label, v in kd if v]
    deadline = spec["deadline"] or str(raw.get("deadline") or "")
    if deadline.lower().startswith("application deadline"):
        deadline = deadline.split(":", 1)[-1].strip()
    fee = raw.get("application_fee")
    if fee and not any("fee" in label.lower() for label, _ in kd):
        kd = kd + [("__fee__", str(fee))]  # rendered after the deadline, as in v10
    return {
        "title": spec["title"],
        "intro": spec["intro"],
        "flag": code,
        "key_details": kd,
        "deadline": deadline,
        "benefits": spec["benefits"][:6],
        "fields": spec["fields"][:12],
        "qr_url": spec["qr_url"] or "https://scholarhunt.site",
    }


# ------------------------------------------------------------------ drawing

def _heading(draw, text, x, y, scale):
    f = _font("head", 34 * scale)
    draw.text((x, y), text, font=f, fill=BLACK)
    tw = draw.textlength(text, font=f)
    draw.line([x, y + 46 * scale, x + tw, y + 46 * scale], fill=BLACK,
              width=max(2, int(4 * scale)))
    return y + 64 * scale


def _bullet(draw, x, y, max_w, text, scale, bold_prefix=None,
            value_color=INK, value_bold=False):
    body, lh = 27 * scale, 36 * scale
    f, fb = _font("body", body), _font("bold", body)
    r = max(3, int(5 * scale))
    draw.ellipse([x, y + 16 * scale - r, x + 2 * r, y + 16 * scale + r], fill=BLACK)
    tx = x + 30
    if bold_prefix:
        draw.text((tx, y), bold_prefix, font=fb, fill=INK)
        tx += draw.textlength(bold_prefix + " ", font=fb)
    vf = fb if value_bold else f
    lines = _wrap(draw, text, vf, max_w - (tx - x))
    for i, ln in enumerate(lines):
        draw.text((tx if i == 0 else x + 30, y + i * lh), ln, font=vf, fill=value_color)
    return y + lh * len(lines)


def _render(data, flag_image, scale, gap=0):
    im = Image.new("RGB", (W, H), "white")
    _watermark(im)
    # Bigger header logo (tagline cropped) + flag pair close to the centre
    logo = _cropped_logo(drop_tagline=True)
    logo.thumbnail((340, 174))
    flag = _flag(data["flag"], flag_image, 210, 137)
    pair_gap = 190
    gx = (W - (logo.width + pair_gap + flag.width)) // 2
    header_y = 42  # safe top margin: logo/flag never touch or crop at the edge
    im.paste(logo, (gx, header_y))
    im.paste(flag, (gx + logo.width + pair_gap,
                    header_y + max(0, (logo.height - flag.height) // 2)), flag)
    d = ImageDraw.Draw(im)
    lh = 36 * scale
    y = header_y + logo.height + 34  # breathing space below the header
    for ln in _wrap(d, data["title"], _font("head", 50 * scale), W - 2 * M):
        d.text((W // 2, y), ln, font=_font("head", 50 * scale), fill=INK, anchor="ma")
        y += 62 * scale
    y += 8 * scale + gap * 0.5
    for ln in _wrap(d, data["intro"], _font("body", 27 * scale), W - 2 * M):
        d.text((M, y), ln, font=_font("body", 27 * scale), fill=GREY)
        y += lh
    y += 16 * scale + gap
    y = _heading(d, "Key Details:", M, y, scale)
    # Plain QR code right, no border/card (v10)
    rows = designer.qr_modules(data["qr_url"])
    qx, qy = W - M - 170, y
    if rows:
        n = len(rows)
        cell = 150 / (n + 2)
        for r, row in enumerate(rows):
            for c, on in enumerate(row):
                if on:
                    d.rectangle([qx + (c + 1) * cell, qy + (r + 1) * cell,
                                 qx + (c + 2) * cell, qy + (r + 2) * cell], fill=BLACK)
        d.text((qx + 75, qy + 158), "Scan to apply", font=_font("bold", 20),
               fill=NAVY, anchor="ma")
    fee = None
    for label, val in data["key_details"]:
        if label == "__fee__":
            fee = val
            continue
        y = _bullet(d, M + 36, y, (qx - 30) - (M + 36), val, scale, label) + 5 * scale
    if data["deadline"]:  # simple line like the others, value in red, no pill
        y = _bullet(d, M + 36, y, W - 2 * M - 36, data["deadline"], scale,
                    "Application Deadline:", value_color=RED, value_bold=True) + 5 * scale
    if fee:
        y = _bullet(d, M + 36, y, W - 2 * M - 36, fee, scale,
                    "Application Fee:") + 5 * scale
    if data["benefits"]:
        y += 14 * scale + gap
        y = _heading(d, "Benefits:", M, y, scale)
        for it in data["benefits"]:
            y = _bullet(d, M + 36, y, W - 2 * M - 36, it, scale) + 5 * scale
    fields_top = y
    if data["fields"]:
        y += 14 * scale + gap
        fields_top = y
        y = _heading(d, "Fields:", M, y, scale)
        for f in data["fields"]:
            y = _bullet(d, M + 36, y, 660, f, scale) + 3 * scale
    # Famous building of the host country, bottom-right
    layer = LANDMARKS.get(data["flag"], _generic_landmark)()
    # Anchor the landmark to the bottom margin so short cards do not leave a
    # large blank strip; fields text is width-limited to stay clear of it.
    ink = layer.getchannel("A").getbbox() or (0, 0, layer.width, layer.height)
    im.paste(layer, (W - M - ink[2], H - 40 - ink[3]), layer)
    return im, y


def extra_accounts_flyer(spec, flag_image=None):
    """PIL image (1240x1620) in the approved v10 extra-accounts design.
    Long content is scaled down slightly so everything stays on the flyer."""
    data = _normalise(spec)
    if not data["title"]:
        raise designer.DesignError("The extra-accounts flyer needs a title.")
    # Pick the largest type scale that fits, then distribute any remaining
    # slack as section spacing. Short cards therefore fill the canvas instead
    # of ending high with a blank bottom; long cards scale down smoothly.
    target = H - 52
    chosen = None
    for scale in (1.16, 1.12, 1.08, 1.04, 1.0, 0.96, 0.92, 0.88, 0.84,
                  0.80, 0.76, 0.72, 0.68):
        im, bottom = _render(data, flag_image, scale)
        chosen = (im, bottom, scale)
        if bottom <= H - 40:
            break
    im, bottom, scale = chosen
    # Estimate text slack by rendering with spacing and keeping the largest
    # gap whose text still fits above the bottom margin.
    for gap in (44, 36, 28, 20, 12, 0):
        trial, trial_bottom = _render(data, flag_image, scale, gap=gap)
        if trial_bottom <= H - 40:
            return trial
    return im


def extra_accounts_flyer_jpeg(spec, flag_image=None, quality=92):
    """JPEG bytes of extra_accounts_flyer(), ready to post/store."""
    return designer.to_jpeg(extra_accounts_flyer(spec, flag_image), quality)


def extra_reel_frame(flyer):
    """1080x1920 Reel frame: whole v10 flyer centred between balanced navy
    header/footer bands, so there are no awkward blank white strips and the
    logo/text are never cropped."""
    if isinstance(flyer, (bytes, bytearray)):
        flyer = Image.open(io.BytesIO(flyer))
    flyer = flyer.convert("RGB")
    frame = Image.new("RGB", (1080, 1920), NAVY)
    fitted = flyer.resize((1080, round(1080 * flyer.height / flyer.width)),
                           Image.LANCZOS)
    top = (1920 - fitted.height) // 2
    frame.paste(fitted, (0, top))
    d = ImageDraw.Draw(frame)
    d.text((540, top // 2), "SCHOLARSHIP OPPORTUNITY", font=_font("head", 54),
           fill=(245, 166, 35), anchor="mm")
    footer_y = top + fitted.height + (1920 - top - fitted.height) // 2
    d.text((540, footer_y), "scholarhunt.site  •  Link in bio",
           font=_font("head", 46), fill="white", anchor="mm")
    return frame


def extra_reel_frame_jpeg(flyer_jpeg, quality=92):
    return designer.to_jpeg(extra_reel_frame(flyer_jpeg), quality)
