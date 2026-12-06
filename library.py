"""Image library: upload many pictures once, let Gemini use them one by one.

Pictures are named after their scholarship (chevening-thumbnail.jpg + chevening-social.jpg). Each picture is a
"thumbnail" (website card, wide) or a "social" picture (square, sent to Zernio). Pictures with the same scholarship
name form a pair. A picture that went into a post gets a tick (used) and is not offered again.

Pictures live in the same Postgres `media` table as everything else and are public at /media/<name>, so Gemini
can read the address. A post always gets its own copy, so deleting a post never removes a library picture.
"""
import os
import re
import uuid
from datetime import datetime, timezone

from flask import abort, flash, jsonify, redirect, render_template, request, url_for

A = None  # the app module, set by init()
THUMB, SOCIAL = "thumb", "social"
KIND_NAMES = {THUMB: "Thumbnail", SOCIAL: "Social media"}
THUMB_WORDS = {"thumb", "thumbs", "thumbnail", "thumbnails", "website", "site", "wide", "landscape"}
SOCIAL_WORDS = {"social", "socialmedia", "square", "insta", "instagram", "sm", "sq"}
PREVIEW_SIDE = 360


class LibraryError(ValueError):
    """Something the admin or the AI should read and fix (picture missing, already used ...)."""


# ------------------------------------------------------------------ names

def label_key(label):
    return re.sub(r"[^a-z0-9]+", "", (label or "").lower())


def parse_filename(filename):
    """'Chevening_Thumbnail (1).jpg' -> ('Chevening', 'thumb'). The kind is None if the name does not say."""
    stem = os.path.splitext(os.path.basename(filename or ""))[0]
    stem = re.sub(r"\(\d+\)", " ", stem)
    words = [w for w in re.split(r"[\s_\-.+]+", stem) if w]
    lower = [w.lower() for w in words]
    kind = THUMB if THUMB_WORDS & set(lower) else SOCIAL if SOCIAL_WORDS & set(lower) else None
    if kind == THUMB and SOCIAL_WORDS & set(lower):
        kind = None  # names both: let the shape decide
    drop = THUMB_WORDS | SOCIAL_WORDS | ({"media"} if "social" in lower else set())
    label = " ".join(w for w in words if w.lower() not in drop) or " ".join(words) or "Untitled"
    return label[:120], kind


def guess_kind(width, height):
    """Wide pictures are website thumbnails, square or tall ones are social pictures."""
    return THUMB if height and width / height >= 1.25 else SOCIAL


# ------------------------------------------------------------------ queries

def all_rows(con):
    return con.execute("SELECT * FROM library ORDER BY id").fetchall()


def groups(rows):
    """Rows grouped by scholarship name, in upload order. Each group: key, label, images, ready (unused pair exists)."""
    out = {}
    for r in rows:
        g = out.setdefault(r["label_key"], {"key": r["label_key"], "label": r["label"], "images": []})
        g["images"].append(r)
    for g in out.values():
        g["images"].sort(key=lambda r: (r["kind"] != THUMB, r["id"]))  # thumbnail first, then social
        free = [r for r in g["images"] if not r["used_at"]]
        g["unused"] = len(free)
        g["ready"] = bool({r["kind"] for r in free} >= {THUMB, SOCIAL})
        g["done"] = not free
    return list(out.values())


def next_pairs(con, count=None):
    """(pairs, leftovers): unused (thumb_row, social_row) pairs in upload order, and unused pictures without a partner."""
    free = [r for r in all_rows(con) if not r["used_at"]]
    by_label = {}
    for r in free:
        by_label.setdefault(r["label_key"], {THUMB: [], SOCIAL: []})[r["kind"]].append(r)
    pairs, paired = [], set()
    for g in by_label.values():
        for t, s in zip(g[THUMB], g[SOCIAL]):
            pairs.append((t, s))
            paired.update((t["id"], s["id"]))
    pairs.sort(key=lambda p: min(p[0]["id"], p[1]["id"]))
    return (pairs[:count] if count else pairs), [r for r in free if r["id"] not in paired]


def counts(con):
    rows = all_rows(con)
    pairs, _ = next_pairs(con)
    return {"pairs_ready": len(pairs), "unused": sum(1 for r in rows if not r["used_at"]),
            "used": sum(1 for r in rows if r["used_at"]), "total": len(rows)}


# ------------------------------------------------------------------ using pictures in posts

def _one(con, image_id, kind):
    try:
        image_id = int(image_id)
    except (TypeError, ValueError):
        raise LibraryError(f"'{image_id}' is not a library picture id. Use the ids from next_library_pairs or list_library_images.")
    r = con.execute("SELECT * FROM library WHERE id=?", (image_id,)).fetchone()
    if not r:
        raise LibraryError(f"There is no library picture with id {image_id}.")
    if r["kind"] != kind:
        raise LibraryError(f"Picture {image_id} ({r['filename']}) is a {KIND_NAMES[r['kind']].lower()} picture, "
                           f"but a {KIND_NAMES[kind].lower()} picture is needed here.")
    return r


def take(con, thumb_id, social_id):
    """Reserve one thumbnail and one social picture and give the post its own copies.

    Returns (thumb_media_name, social_media_name, [library ids]). Nothing is final until the caller commits.
    Afterwards call attach() with the new post id."""
    t, s = _one(con, thumb_id, THUMB), _one(con, social_id, SOCIAL)
    stamp = datetime.now(timezone.utc).isoformat()
    for r in (t, s):
        if r["used_at"]:
            raise LibraryError(f"Picture {r['id']} ({r['filename']}) was already used for a post. Choose another one.")
    for r in (t, s):  # the WHERE clause makes sure two requests cannot take the same picture
        if con.execute("UPDATE library SET used_at=? WHERE id=? AND used_at IS NULL", (stamp, r["id"])).rowcount != 1:
            raise LibraryError(f"Picture {r['id']} ({r['filename']}) was just used by another post. Choose another one.")
    names = []
    for r in (t, s):
        data = con.execute("SELECT data FROM media WHERE name=?", (r["media"],)).fetchone()
        if not data:
            raise LibraryError(f"The file of picture {r['id']} is missing. Delete it in Admin > Image library and upload it again.")
        copy = uuid.uuid4().hex + ".jpg"
        con.execute("INSERT INTO media(name, data) VALUES(?,?)", (copy, bytes(data["data"])))
        names.append(copy)
    return names[0], names[1], [t["id"], s["id"]]


def attach(con, ids, post_id):
    for i in ids:
        con.execute("UPDATE library SET used_post_id=? WHERE id=?", (post_id, i))


def delete_rows(con, rows):
    for r in rows:
        con.execute("DELETE FROM library WHERE id=?", (r["id"],))
        A.drop_media(con, (r["media"], r["preview"]))


# ------------------------------------------------------------------ admin pages

def init(app_module):
    global A
    A = app_module
    app = A.app

    def back(show=None):
        return redirect(url_for("library_page", show=show) if show and show != "all" else url_for("library_page"))

    @app.get("/admin/library", endpoint="library_page")
    @A.admin_required
    def library_page():
        con = A.db()
        show = request.args.get("show", "all")
        if show not in ("all", "unused", "used"):
            show = "all"
        rows = all_rows(con)
        posts = {p["id"]: p for p in con.execute("SELECT id, slug, title, status FROM posts").fetchall()}
        gs = groups(rows)
        pair_order = {}  # "Next #1, #2 ..." = the order Gemini is offered the pairs in
        for n, (t, _) in enumerate(next_pairs(con)[0], 1):
            pair_order.setdefault(t["label_key"], n)
        for g in gs:
            g["next"] = pair_order.get(g["key"])
        if show == "unused":
            gs = [g for g in gs if not g["done"]]
        elif show == "used":
            gs = [g for g in gs if any(r["used_at"] for r in g["images"])]
        return render_template("library.html", groups=gs, show=show, stats=counts(con), posts=posts,
                               media_base=request.url_root.rstrip("/") + "/media/", kind_names=KIND_NAMES)

    @app.post("/admin/library/upload", endpoint="library_upload")
    @A.admin_required
    def library_upload():
        """One picture per request (the page sends them one after another; Vercel limits a request to 4.5 MB)."""
        f = request.files.get("file")
        filename = os.path.basename(request.form.get("filename") or (f.filename if f else "") or "")[:200]
        if not f or not filename:
            return jsonify(ok=False, error="No file received."), 400
        con = A.db()
        if con.execute("SELECT 1 FROM library WHERE LOWER(filename)=?", (filename.lower(),)).fetchone():
            return jsonify(ok=False, skipped=True, error="Already in the library (delete it there first to replace it).")
        try:
            flat = A.flatten_image(f.stream)
        except ValueError as e:
            return jsonify(ok=False, error=str(e)), 400
        label, named_kind = parse_filename(filename)
        choice = request.form.get("kind", "auto")
        kind = choice if choice in (THUMB, SOCIAL) else named_kind or guess_kind(*flat.size)
        small = flat.copy()
        small.thumbnail((PREVIEW_SIDE, PREVIEW_SIDE))
        media, preview = A.put_media(con, flat), A.put_media(con, small, 75)
        new_id = con.execute(
            "INSERT INTO library(filename,label,label_key,kind,media,preview,width,height,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) RETURNING id",
            (filename, label, label_key(label), kind, media, preview, flat.width, flat.height,
             A.now_utc().isoformat())).fetchone()["id"]
        con.commit()
        return jsonify(ok=True, id=new_id, label=label, kind=kind, kind_name=KIND_NAMES[kind],
                       guessed=named_kind is None and choice not in (THUMB, SOCIAL))

    @app.post("/admin/library/clear-used", endpoint="library_clear_used")
    @A.admin_required
    def library_clear_used():
        con = A.db()
        rows = con.execute("SELECT * FROM library WHERE used_at IS NOT NULL").fetchall()
        delete_rows(con, rows)
        con.commit()
        flash(f"Removed {len(rows)} used picture(s) from the library. The posts keep their own copies.")
        return back()

    @app.post("/admin/library/<int:image_id>/<action>", endpoint="library_action")
    @A.admin_required
    def library_action(image_id, action):
        con = A.db()
        r = con.execute("SELECT * FROM library WHERE id=?", (image_id,)).fetchone() or abort(404)
        show = request.form.get("show")
        if action == "delete":
            delete_rows(con, [r])
            flash("Picture removed.")
        elif action == "used":
            con.execute("UPDATE library SET used_at=? WHERE id=? AND used_at IS NULL", (A.now_utc().isoformat(), image_id))
        elif action == "unused":
            con.execute("UPDATE library SET used_at=NULL, used_post_id=NULL WHERE id=?", (image_id,))
        elif action == "kind":
            con.execute("UPDATE library SET kind=? WHERE id=?", (SOCIAL if r["kind"] == THUMB else THUMB, image_id))
        elif action == "rename":
            label = " ".join(request.form.get("label", "").split())[:120]
            if not label:
                flash("The scholarship name cannot be empty.")
            else:  # the whole group (same old name) moves to the new name together
                con.execute("UPDATE library SET label=?, label_key=? WHERE label_key=?", (label, label_key(label), r["label_key"]))
                flash("Name saved.")
        else:
            abort(400)
        con.commit()
        return back(show)
