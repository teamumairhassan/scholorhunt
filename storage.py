"""Admin > Storage: how full the database is, what takes the space, and what can be cleaned up.

Pictures (website thumbnails, social images, library, flags), sounds and visit statistics all live in the database,
so on a free Postgres plan (Neon: 0.5 GB) the database is the thing that runs out first.
"""
import json
import os

from flask import flash, redirect, render_template, request, url_for

A = None  # the app module, set by init()
DEFAULT_LIMIT_MB = 512  # Neon free plan: 0.5 GB per project


def human(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def table_sizes(con):
    """[(table, rows, bytes)] biggest first; bytes include indexes. SQLite reports bytes only when dbstat exists."""
    if A.PG:
        rows = con.execute("SELECT c.relname AS name, pg_total_relation_size(c.oid) AS bytes FROM pg_class c "
                           "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='r'").fetchall()
        sizes = {r["name"]: int(r["bytes"]) for r in rows}
    else:
        names = [r["name"] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        try:
            sizes = {r["name"]: int(r["bytes"] or 0) for r in con.execute("SELECT name, SUM(pgsize) AS bytes FROM dbstat GROUP BY name")}
            sizes = {n: sizes.get(n, 0) for n in names}
        except Exception:
            sizes = {n: 0 for n in names}
    out = []
    for name in sizes:
        try:
            count = con.execute(f'SELECT COUNT(*) AS n FROM "{name}"').fetchone()["n"]
        except Exception:
            con.rollback()
            count = 0
        out.append((name, count, sizes[name]))
    return sorted(out, key=lambda x: -x[2])


def database_bytes(con, tables):
    if A.PG:
        return int(con.execute("SELECT pg_database_size(current_database()) AS n").fetchone()["n"])
    try:
        return os.path.getsize(A.DB)
    except OSError:
        return sum(t[2] for t in tables)


def picture_report(con):
    """Pictures split by what they are used for, and the ones nothing uses any more."""
    import designer
    used_posts, used_design = set(), set()
    for p in con.execute("SELECT thumb, social_image, design FROM posts"):
        used_posts.update(x for x in (p["thumb"], p["social_image"]) if x)
        used_design.update(designer.design_image_names(p["design"]))
    used_lib = set()
    for r in con.execute("SELECT media, preview FROM library"):
        used_lib.update((r["media"], r["preview"]))
    used_settings = {r["value"] for r in con.execute("SELECT value FROM settings")}
    groups = {"posts": [0, 0], "library": [0, 0], "flags": [0, 0], "unused": [0, 0]}
    unused = []
    for r in con.execute("SELECT name, LENGTH(data) AS n FROM media"):
        name, size = r["name"], int(r["n"] or 0)
        if name in used_posts or name in used_design:
            g = "posts"
        elif name in used_lib:
            g = "library"
        elif name.startswith("flag-"):
            g = "flags"
        elif name in used_settings:
            g = "posts"
        else:
            g, _ = "unused", unused.append(name)
        groups[g][0] += 1
        groups[g][1] += size
    return groups, unused


def report(con):
    tables = table_sizes(con)
    total = database_bytes(con, tables)
    try:
        limit_mb = max(10, int(A.get_setting(con, "storage_limit_mb") or DEFAULT_LIMIT_MB))
    except ValueError:
        limit_mb = DEFAULT_LIMIT_MB
    limit = limit_mb * 1024 * 1024
    groups, unused = picture_report(con)
    sounds = con.execute("SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(data)), 0) AS b FROM sounds").fetchone()
    published = con.execute("SELECT COUNT(*) AS n FROM posts").fetchone()["n"]
    post_pics = groups["posts"][1]
    per_post = post_pics / published if published and post_pics else 0
    free = max(limit - total, 0)
    return {
        "backend": "Postgres (Neon)" if A.PG else "SQLite (local file)", "total": total, "limit": limit, "limit_mb": limit_mb,
        "pct": min(100.0, round(100 * total / limit, 1)) if limit else 0, "free": free,
        "tables": [{"name": n, "rows": r, "bytes": b, "pct": round(100 * b / total) if total else 0} for n, r, b in tables],
        "groups": groups, "unused": unused, "unused_bytes": groups["unused"][1],
        "sounds": (sounds["n"], int(sounds["b"])), "posts": published, "per_post": per_post,
        "posts_left": int(free / per_post) if per_post else None,
    }


def init(app_module):
    global A
    A = app_module
    app = A.app

    @app.get("/admin/storage", endpoint="storage_page")
    @A.admin_required
    def storage_page():
        return render_template("storage.html", r=report(A.db()), human=human)

    @app.post("/admin/storage/limit", endpoint="storage_limit")
    @A.admin_required
    def storage_limit():
        try:
            mb = max(10, min(100000, int(request.form.get("limit_mb", ""))))
        except ValueError:
            flash("Type the size of your database plan in MB, for example 512.")
            return redirect(url_for("storage_page"))
        A.set_setting(A.db(), "storage_limit_mb", str(mb))
        A.db().commit()
        flash(f"Plan size saved: {mb} MB.")
        return redirect(url_for("storage_page"))

    @app.post("/admin/storage/clean", endpoint="storage_clean")
    @A.admin_required
    def storage_clean():
        """Delete pictures that no post, library entry or setting uses any more."""
        con = A.db()
        _, unused = picture_report(con)
        before = len(unused)
        A.drop_media(con, unused)
        con.commit()
        flash(f"Deleted {before} unused picture{'s' if before != 1 else ''}.")
        return redirect(url_for("storage_page"))
