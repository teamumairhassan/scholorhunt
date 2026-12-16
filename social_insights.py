"""Social insights: how the posts perform on every connected platform (Admin > Social insights).

The numbers come from the Zernio analytics API (one call per saved key, plus one for the previous period so the
page can show growth). The charts are drawn on the server as plain SVG, so nothing is loaded from other sites.
Results are kept in memory for a few minutes so that opening the page again does not call Zernio again.
"""
import json
import math
import time
from datetime import timedelta

from flask import render_template, request

import zernio

A = None  # the app module, set by init()
RANGES = {"7": "7 days", "30": "30 days", "90": "90 days"}
TTL = 600
_cache = {}

METRICS = ("impressions", "reach", "likes", "comments", "shares", "saves", "clicks", "views")
COLORS = {"facebook": "#1877f2", "instagram": "#e1306c", "tiktok": "#111111", "youtube": "#ff0000", "linkedin": "#0a66c2",
          "twitter": "#4b5563", "threads": "#7c3aed", "pinterest": "#e60023", "bluesky": "#0085ff", "snapchat": "#e6c800",
          "telegram": "#26a5e4", "googlebusiness": "#34a853", "reddit": "#ff4500"}
NAMES = {"twitter": "X", "googlebusiness": "Google Business", "linkedin": "LinkedIn", "youtube": "YouTube", "tiktok": "TikTok"}


def pname(p):
    return NAMES.get(p, (p or "?").capitalize())


def num(v):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return 0


def first_num(d, *names):
    for n in names:
        if isinstance(d, dict) and d.get(n) is not None:
            try:
                return float(d[n])
            except (TypeError, ValueError):
                pass
    return None


def engagement(m):
    return num(m.get("likes")) + num(m.get("comments")) + num(m.get("shares")) + num(m.get("saves"))


def pull(keys, start, end):
    """Merge the daily metrics of all saved keys: {days, platforms, totals, errors}."""
    days, plats, totals, errors = {}, {}, dict.fromkeys(METRICS, 0), []
    totals["posts"] = 0
    for k in keys:
        try:
            data = zernio.daily_metrics(k["api_key"], start.isoformat(), end.isoformat())
        except Exception as e:  # one bad key must not hide the others
            errors.append(f"{k['label']}: {e}")
            continue
        for d in data.get("dailyData") or []:
            row = days.setdefault(str(d.get("date", ""))[:10], {**dict.fromkeys(METRICS, 0), "posts": 0})
            row["posts"] += num(d.get("postCount"))
            for m in METRICS:
                row[m] += num((d.get("metrics") or {}).get(m))
        for p in data.get("platformBreakdown") or []:
            row = plats.setdefault(p.get("platform", "?"), {**dict.fromkeys(METRICS, 0), "posts": 0})
            row["posts"] += num(p.get("postCount"))
            for m in METRICS:
                row[m] += num(p.get(m))
        t = data.get("totals") or {}
        totals["posts"] += num(t.get("postCount"))
        for m in METRICS:
            totals[m] += num(t.get(m))
    if not any(totals[m] for m in METRICS) and days:  # no totals sent: add up the days
        for row in days.values():
            totals["posts"] += row["posts"]
            for m in METRICS:
                totals[m] += row[m]
    totals["engagement"] = engagement(totals)
    return {"days": days, "platforms": plats, "totals": totals, "errors": errors}


def change(now, before):
    """Percent change as (text, direction) for the KPI cards; None when there is nothing to compare."""
    if not before:
        return None
    pct = round(100 * (now - before) / before)
    return (f"{'+' if pct > 0 else ''}{pct}%", "up" if pct > 0 else "down" if pct < 0 else "flat")


def line_chart(values, labels, w=720, h=190, left=44, top=12, bottom=24):
    """A smooth-looking SVG line + area chart as plain numbers for the template."""
    n = len(values)
    peak = max(values) if values and max(values) > 0 else 1
    mag = 10 ** int(math.floor(math.log10(peak)))
    top_v = math.ceil(peak / mag * 2) / 2 * mag if peak > 1 else 1  # round up to 1, 1.5, 2, 2.5 ... times a power of 10
    top_v = max(top_v, peak)
    inner_w, inner_h = w - left - 8, h - top - bottom
    pts = []
    for i, v in enumerate(values):
        x = left + (inner_w * i / (n - 1) if n > 1 else inner_w / 2)
        y = top + inner_h * (1 - v / top_v)
        pts.append((round(x, 1), round(y, 1)))
    line = " ".join(f"{'M' if i == 0 else 'L'}{x},{y}" for i, (x, y) in enumerate(pts))
    area = f"{line} L{pts[-1][0]},{top + inner_h} L{pts[0][0]},{top + inner_h} Z" if pts else ""
    grid = [{"y": round(top + inner_h * (1 - g / 4), 1), "label": f"{int(round(top_v * g / 4)):,}"} for g in range(5)]
    dots = [{"x": x, "y": y, "tip": f"{labels[i]}: {values[i]:,}"} for i, (x, y) in enumerate(pts)] if n <= 45 else []
    ticks = [{"x": pts[i][0], "label": labels[i]} for i in sorted({0, n // 2, n - 1})] if n else []
    return {"w": w, "h": h, "line": line, "area": area, "grid": grid, "dots": dots, "ticks": ticks, "left": left, "right": w - 8,
            "base": top + inner_h + 16}


def donut(rows):
    """rows: [(label, value, colour)] -> segments for an SVG ring (circumference 100)."""
    total = sum(v for _, v, _ in rows) or 1
    out, used = [], 0.0
    for label, v, colour in rows:
        pct = 100 * v / total
        out.append({"label": label, "colour": colour, "pct": round(pct, 1), "dash": f"{pct:.2f} {100 - pct:.2f}",
                    "offset": f"{25 - used:.2f}", "n": v})
        used += pct
    return out


def follower_info(keys, start, end):
    """Follower counts per connected account (best effort: needs the Zernio analytics access)."""
    rows, errors = [], []
    for k in keys:
        try:
            data = zernio.follower_stats(k["api_key"], start.isoformat(), end.isoformat())
        except Exception as e:
            errors.append(f"{k['label']}: {e}")
            continue
        for a in data.get("accounts") or []:
            hist = next((a[n] for n in ("history", "followerHistory", "stats", "data") if isinstance(a.get(n), list)), [])
            series = [first_num(x, "followers", "count", "followerCount", "followersCount") for x in hist if isinstance(x, dict)]
            series = [s for s in series if s is not None]
            cur = first_num(a, "currentFollowers", "followersCount", "followerCount", "followers", "current")
            if cur is None and series:
                cur = series[-1]
            growth = first_num(a, "growth", "followersGrowth", "change", "netGrowth")
            if growth is None and len(series) > 1:
                growth = series[-1] - series[0]
            spark = ""
            if len(series) > 1:
                lo, hi = min(series), max(series)
                spark = " ".join(f"{round(100 * i / (len(series) - 1), 1)},{round(22 - 20 * ((s - lo) / (hi - lo) if hi > lo else .5), 1)}"
                                 for i, s in enumerate(series))
            rows.append({"platform": a.get("platform", ""), "label": pname(a.get("platform", "")), "colour": COLORS.get(a.get("platform"), "#0b2457"),
                         "name": a.get("username") or a.get("displayName") or a.get("name") or "",
                         "followers": None if cur is None else int(cur), "growth": None if growth is None else int(growth), "spark": spark})
    rows.sort(key=lambda r: -(r["followers"] or 0))
    return rows, errors


def connected(keys):
    """Platforms of the saved accounts that are switched on (fallback when no analytics come back)."""
    seen = []
    for k in keys:
        off = set(json.loads(k["disabled"] or "[]")) if "disabled" in k.keys() else set()
        for a in json.loads(k["accounts"] or "[]"):
            if a["id"] not in off and a["platform"] not in seen:
                seen.append(a["platform"])
    return seen


def build(con, days_n):
    keys = con.execute("SELECT * FROM api_keys ORDER BY id").fetchall()
    today = A.datetime.now(A.BERLIN).date()
    start = today - timedelta(days=days_n - 1)
    prev_end, prev_start = start - timedelta(days=1), start - timedelta(days=days_n)
    cur, prev = pull(keys, start, today), pull(keys, prev_start, prev_end)
    day_list = [start + timedelta(days=i) for i in range(days_n)]
    series = [cur["days"].get(d.isoformat(), {}) for d in day_list]
    labels = [d.strftime("%d %b") for d in day_list]
    t, pt = cur["totals"], prev["totals"]
    kpis = [("Impressions", t["impressions"], change(t["impressions"], pt["impressions"])),
            ("Reach", t["reach"], change(t["reach"], pt["reach"])),
            ("Engagements", t["engagement"], change(t["engagement"], pt["engagement"])),
            ("Video views", t["views"], change(t["views"], pt["views"])),
            ("Link clicks", t["clicks"], change(t["clicks"], pt["clicks"])),
            ("Posts sent", t["posts"], change(t["posts"], pt["posts"]))]
    rate = round(100 * t["engagement"] / t["impressions"], 1) if t["impressions"] else None
    plats = []
    for p, m in cur["platforms"].items():
        e = engagement(m)
        plats.append({"key": p, "label": pname(p), "colour": COLORS.get(p, "#0b2457"), "posts": m["posts"], "impressions": m["impressions"],
                      "reach": m["reach"], "views": m["views"], "engagement": e, "clicks": m["clicks"],
                      "rate": round(100 * e / m["impressions"], 1) if m["impressions"] else None})
    plats.sort(key=lambda r: -(r["impressions"] + r["engagement"]))
    top = max([p["impressions"] for p in plats] + [1])
    for p in plats:
        p["w"] = max(round(100 * p["impressions"] / top), 1) if p["impressions"] else 0
    mix = [("Likes", t["likes"], "#0b2457"), ("Comments", t["comments"], "#1e73be"), ("Shares", t["shares"], "#fca50a"),
           ("Saves", t["saves"], "#7aa7d9")]
    followers, f_err = follower_info(keys, start, today)
    return {"kpis": kpis, "rate": rate, "platforms": plats, "errors": cur["errors"] + prev["errors"],
            "impr_chart": line_chart([s.get("impressions", 0) for s in series], labels),
            "reach_chart": line_chart([s.get("reach", 0) for s in series], labels),
            "eng_chart": line_chart([engagement(s) if s else 0 for s in series], labels),
            "share": donut([(p["label"], p["engagement"], p["colour"]) for p in plats if p["engagement"]]),
            "mix": donut([m for m in mix if m[1]]), "followers": followers, "f_errors": f_err,
            "connected": [(p, pname(p), COLORS.get(p, "#0b2457")) for p in connected(keys)], "has_keys": bool(keys),
            "any_data": bool(t["impressions"] or t["engagement"] or t["views"] or t["reach"] or t["posts"]),
            "range_text": f"{start.strftime('%d %b')} - {today.strftime('%d %b %Y')}", "total_followers": sum(f["followers"] or 0 for f in followers)}


def init(app_module):
    global A
    A = app_module
    app = A.app

    @app.get("/admin/social-insights", endpoint="social_insights_page")
    @A.admin_required
    def social_insights_page():
        rng = request.args.get("range", "30")
        rng = rng if rng in RANGES else "30"
        hit = _cache.get(rng)
        if request.args.get("refresh") or not hit or time.time() - hit[0] > TTL:
            hit = (time.time(), build(A.db(), int(rng)))
            _cache[rng] = hit
        return render_template("social_insights.html", rng=rng, ranges=RANGES, age=int((time.time() - hit[0]) // 60), **hit[1])
