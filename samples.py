"""Placeholder posts so a new site is not empty. Remove them from the Admin page."""
import io
import os
from datetime import datetime, timedelta, timezone

from PIL import Image, ImageDraw, ImageFont

SAMPLES = [("Undergraduate Exchange Program", "bs-ms-scholarships", "#14452f"),
           ("Graduate Researcher Programme", "phd-scholarships", "#ffc400"),
           ("Fully Funded Master's Scholarship", "bs-ms-scholarships", "#c8102e"),
           ("Doctoral Studentship", "phd-scholarships", "#ff7900"),
           ("Postdoctoral Research Fellowship", "postdoc-fellowships", "#00732f"),
           ("Summer School", "summer-schools", "#0b2457"),
           ("Student Conference Travel Grant", "conferences", "#e8262d"),
           ("Summer Student Programme", "summer-schools", "#fca50a")]


def _thumb(root, title, colour):
    im = Image.new("RGB", (954, 510), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 40, 510], fill=colour)
    try:  # on some hosts the public folder is not inside the app bundle; the sample just has no logo then
        logo = Image.open(os.path.join(root, "public", "static", "logo-header.png")).convert("RGBA")
        logo.thumbnail((520, 120))
        im.paste(logo, (500 - logo.width // 2, 40), logo)
    except OSError:
        pass
    big, small = ImageFont.load_default(46), ImageFont.load_default(30)
    lines, line = [], ""
    for word in title.upper().split():
        if d.textlength(f"{line} {word}", font=big) > 820 and line:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    for i, text in enumerate(lines + [line]):
        d.text((500, 230 + i * 60), text, font=big, fill="#1c0f96", anchor="mm")
    d.text((500, 420), "SAMPLE - replace with your own thumbnail", font=small, fill="#c8102e", anchor="mm")
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
    return out.getvalue()


def seed(con, root):
    now = datetime.now(timezone.utc)
    for i, (name, category, colour) in enumerate(SAMPLES):
        title = f"Sample: {name}"
        image = f"sample-{i}.jpg"
        con.execute("INSERT INTO media(name, data) VALUES(?,?) ON CONFLICT DO NOTHING", (image, _thumb(root, name, colour)))
        body = ("<p>This is a <strong>sample post</strong> that shows the layout. It is not a real opportunity.</p>"
                "<h2>Key details:</h2><ul><li><strong>Degree level:</strong> your text</li>"
                "<li><strong>Host country:</strong> your text</li><li><strong>Deadline:</strong> your text</li></ul>")
        con.execute("INSERT INTO posts(slug,title,category,content_html,social_html,thumb,social_image,status,"
                    "created_at,published_at) VALUES(?,?,?,?,?,?,?,'published',?,?) ON CONFLICT(slug) DO NOTHING",
                    (f"sample-{i}", title, category, body, body, image, image,
                     now.isoformat(), (now - timedelta(days=i // 3, minutes=i)).isoformat()))
