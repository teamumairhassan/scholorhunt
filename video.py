"""Reel-style video for social media: the post's social image with a sound behind it.

Every published post can also be sent as a video (same picture, same size, a sound playing) to the platforms the
admin ticks on the "Reels video" page. Videos get more reach than pictures on Facebook, Instagram, TikTok and YouTube.
The sounds are uploaded by the admin, kept in the database, and one of them is the active sound.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from datetime import datetime, timezone

from flask import Response, abort, flash, redirect, render_template, request, url_for

import zernio

A = None  # the app module, set by init()
MAX_SECONDS = 60          # longest video (Reels / Shorts friendly)
DEFAULT_PLATFORMS = ["facebook", "instagram", "tiktok", "youtube"]
AUDIO_EXT = (".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus")
LABELS = {"facebook": "Facebook (Reel)", "instagram": "Instagram (Reel)", "tiktok": "TikTok", "youtube": "YouTube (Short)",
          "linkedin": "LinkedIn", "twitter": "X (Twitter)", "threads": "Threads", "bluesky": "Bluesky",
          "snapchat": "Snapchat", "telegram": "Telegram"}


class VideoError(Exception):
    pass


# ------------------------------------------------------------------ ffmpeg

_exe = None


def ffmpeg():
    """Path of an ffmpeg program: the one on the machine, otherwise the one shipped by imageio-ffmpeg (Vercel)."""
    global _exe
    if _exe:
        return _exe
    found = shutil.which("ffmpeg")
    if not found:
        try:
            import imageio_ffmpeg
            src = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception as e:
            raise VideoError(f"ffmpeg is not available ({e})")
        found = os.path.join(tempfile.gettempdir(), "scholarhunt-ffmpeg")  # the app folder is read-only on Vercel
        if not os.path.exists(found):
            shutil.copy(src, found)
            os.chmod(found, os.stat(found).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    _exe = found
    return _exe


def _run(args, timeout=50):
    return subprocess.run([ffmpeg(), "-hide_banner", "-y", *args], capture_output=True, text=True, timeout=timeout)


def sound_seconds(path):
    """Length of an audio file in seconds; raises VideoError when it is not playable audio."""
    out = _run(["-i", path, "-f", "null", "-"], 30)
    m = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", out.stderr)
    if out.returncode != 0 or not m or "Audio:" not in out.stderr:
        raise VideoError("That file is not a playable sound. Use an MP3, M4A, WAV or OGG file.")
    h, mi, s = m[-1]
    return int(h) * 3600 + int(mi) * 60 + float(s)


def make_video(image, audio, ext=".mp3"):
    """MP4 bytes: `image` (JPEG/PNG bytes) shown for the whole length of `audio` (at most MAX_SECONDS, then it fades out)."""
    with tempfile.TemporaryDirectory() as tmp:
        img, snd, out = (os.path.join(tmp, n) for n in ("pic.jpg", "sound" + ext, "out.mp4"))
        open(img, "wb").write(image)
        open(snd, "wb").write(audio)
        secs = min(sound_seconds(snd), MAX_SECONDS)
        fade = max(secs - 1, 0)
        res = _run(["-loop", "1", "-framerate", "30", "-i", img, "-i", snd, "-t", f"{secs:.2f}",
                    "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p",
                    "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "22", "-r", "30",
                    "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", "-af", f"afade=t=out:st={fade:.2f}:d=1",
                    "-movflags", "+faststart", "-shortest", out])
        if res.returncode != 0 or not os.path.exists(out):
            tail = res.stderr.strip().splitlines()[-1][:200] if res.stderr.strip() else "ffmpeg failed"
            raise VideoError("Could not make the video: " + tail)
        return open(out, "rb").read()


# ------------------------------------------------------------------ settings and sounds

def platforms(con):
    """Platforms that also get the video (ticked on the Reels video page)."""
    raw = A.get_setting(con, "video_platforms")
    try:
        chosen = json.loads(raw) if raw else DEFAULT_PLATFORMS
    except ValueError:
        chosen = DEFAULT_PLATFORMS
    return {p for p in chosen if p in zernio.VIDEO_PLATFORMS}


def active_sound(con):
    """The sound row in use (the one the admin picked, otherwise the newest) or None."""
    try:
        want = int(A.get_setting(con, "video_sound") or 0)
    except ValueError:
        want = 0
    row = con.execute("SELECT * FROM sounds WHERE id=?", (want,)).fetchone() if want else None
    return row or con.execute("SELECT * FROM sounds ORDER BY id DESC LIMIT 1").fetchone()


def connected_platforms(con):
    seen = []
    for k in con.execute("SELECT accounts FROM api_keys ORDER BY id"):
        for a in json.loads(k["accounts"]):
            if a["platform"] in zernio.VIDEO_PLATFORMS and a["platform"] not in seen:
                seen.append(a["platform"])
    return seen


def init(app_module):
    global A
    A = app_module
    app = A.app

    @app.get("/admin/video", endpoint="video_admin")
    @A.admin_required
    def video_admin():
        con = A.db()
        ticked = platforms(con)
        connected = connected_platforms(con)
        shown = connected + [p for p in sorted(ticked) if p not in connected]
        active = active_sound(con)
        latest = con.execute("SELECT id, title FROM posts WHERE status='published' ORDER BY published_at DESC, id DESC LIMIT 1").fetchone()
        return render_template("video.html", sounds=con.execute("SELECT id, name, seconds, created_at FROM sounds ORDER BY id DESC").fetchall(),
                               active_id=active["id"] if active else 0, ticked=ticked, labels=LABELS,
                               platforms=shown, connected=set(connected), latest=latest, max_seconds=MAX_SECONDS)

    @app.post("/admin/video/platforms", endpoint="video_platforms_save")
    @A.admin_required
    def video_platforms_save():
        chosen = [p for p in zernio.VIDEO_PLATFORMS if request.form.get("p_" + p)]
        A.set_setting(A.db(), "video_platforms", json.dumps(chosen))
        A.db().commit()
        flash("Saved. Videos go to: " + (", ".join(LABELS[p] for p in chosen) if chosen else "no platform (videos are off)") + ".")
        return redirect(url_for("video_admin"))

    @app.post("/admin/video/sound", endpoint="video_sound_upload")
    @A.admin_required
    def video_sound_upload():
        f = request.files.get("sound")
        name = os.path.basename(f.filename or "") if f else ""
        if not f or not name.lower().endswith(AUDIO_EXT):
            flash("Choose a sound file (MP3, M4A, WAV or OGG, up to 4 MB).")
            return redirect(url_for("video_admin"))
        data = f.read()
        ext = os.path.splitext(name)[1].lower()
        try:
            with tempfile.NamedTemporaryFile(suffix=ext) as tmp:
                tmp.write(data)
                tmp.flush()
                secs = sound_seconds(tmp.name)
        except VideoError as e:
            flash(str(e))
            return redirect(url_for("video_admin"))
        except Exception:
            app.logger.exception("Sound check failed")
            flash("The sound could not be checked. Try an MP3 file.")
            return redirect(url_for("video_admin"))
        if secs < 3:
            flash("The sound is too short (at least 3 seconds).")
            return redirect(url_for("video_admin"))
        con = A.db()
        sid = con.execute("INSERT INTO sounds(name, data, seconds, created_at) VALUES(?,?,?,?) RETURNING id",
                          (name[:100], data, round(secs, 1), A.now_utc().isoformat())).fetchone()["id"]
        A.set_setting(con, "video_sound", str(sid))  # the new sound is the one in use
        con.commit()
        flash(f"Sound added and selected ({secs:.0f} seconds{'; only the first %d seconds are used' % MAX_SECONDS if secs > MAX_SECONDS else ''}).")
        return redirect(url_for("video_admin"))

    @app.post("/admin/video/sound/<int:sid>/<action>", endpoint="video_sound_action")
    @A.admin_required
    def video_sound_action(sid, action):
        con = A.db()
        if not con.execute("SELECT 1 FROM sounds WHERE id=?", (sid,)).fetchone():
            abort(404)
        if action == "use":
            A.set_setting(con, "video_sound", str(sid))
            flash("This sound is now used for new videos.")
        elif action == "delete":
            con.execute("DELETE FROM sounds WHERE id=?", (sid,))
            flash("Sound deleted.")
        else:
            abort(400)
        con.commit()
        return redirect(url_for("video_admin"))

    @app.get("/admin/video/sound/<int:sid>/play", endpoint="video_sound_play")
    @A.admin_required
    def video_sound_play(sid):
        row = A.db().execute("SELECT name, data FROM sounds WHERE id=?", (sid,)).fetchone() or abort(404)
        ext = os.path.splitext(row["name"])[1].lower()
        mime = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".wav": "audio/wav"}.get(ext, "audio/ogg")
        return Response(bytes(row["data"]), mimetype=mime)

    @app.get("/admin/video/preview/<int:post_id>.mp4", endpoint="video_preview")
    @A.admin_required
    def video_preview(post_id):
        """The video exactly as it would be posted for this post (admin only)."""
        con = A.db()
        post = con.execute("SELECT social_image FROM posts WHERE id=?", (post_id,)).fetchone() or abort(404)
        snd = active_sound(con)
        img = con.execute("SELECT data FROM media WHERE name=?", (post["social_image"],)).fetchone()
        if not snd or not img:
            abort(404)
        try:
            data = make_video(bytes(img["data"]), bytes(snd["data"]), os.path.splitext(snd["name"])[1].lower() or ".mp3")
        except VideoError as e:
            return str(e), 500
        return Response(data, mimetype="video/mp4", headers={"Cache-Control": "no-store"})


def _light_music_wav(seconds=12):
    """Original gentle piano-like arpeggio generated in code (no copyrighted track)."""
    import io, math, struct, wave
    rate = 44100
    chords = [(261.63, 329.63, 392.00), (196.00, 246.94, 293.66),
              (220.00, 261.63, 329.63), (174.61, 220.00, 261.63)]  # C G Am F
    frames = [0.0] * int(rate * seconds)
    note_len = 0.75
    for i in range(int(seconds / note_len)):
        chord = chords[(i // 4) % len(chords)]
        freq = chord[i % 3] * (2 if i % 4 == 3 else 1)
        start = int(i * note_len * rate)
        for j in range(int(rate * 1.4)):
            if start + j >= len(frames):
                break
            t = j / rate
            env = math.exp(-3.2 * t)
            frames[start + j] += 0.16 * env * (math.sin(2 * math.pi * freq * t)
                                               + 0.35 * math.sin(4 * math.pi * freq * t))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", max(-32767, min(32767, int(f * 32767)))) for f in frames))
    return out.getvalue()


def make_story_video(image):
    """9:16 story picture as a short MP4 with light generated background music."""
    return make_video(image, _light_music_wav(12), ".wav")
