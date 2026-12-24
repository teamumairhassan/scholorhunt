"""Clean pasted HTML (e.g. from ChatGPT) and turn it into plain text for social media."""
import re
from html import escape
from html.parser import HTMLParser

ALLOWED = {"p", "br", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "strong", "b", "em", "i",
           "u", "s", "a", "span", "div", "blockquote", "table", "thead", "tbody", "tr", "td", "th",
           "hr", "pre", "code", "sup", "sub", "font"}
VOID = {"br", "hr"}
DROP_CONTENT = {"script", "style", "iframe", "object", "svg", "button", "noscript", "template", "title"}
STYLE_PROPS = {"color", "background-color", "font-size", "text-align", "font-weight", "font-style",
               "text-decoration"}
SAFE_VALUE = re.compile(r"^[#a-zA-Z0-9 .,%()\-]+$")
# Emails also keep the chosen font and line height (font names contain quotes, which are escaped on output).
EMAIL_PROPS = STYLE_PROPS | {"font-family", "line-height"}
EMAIL_SAFE_VALUE = re.compile(r"^[#a-zA-Z0-9 .,%()'\"\-]+$")


def _clean_style(style, props=STYLE_PROPS, safe=SAFE_VALUE):
    keep = []
    for part in style.split(";"):
        if ":" not in part:
            continue
        k, v = (x.strip() for x in part.split(":", 1))
        k = k.lower()
        if k in props and safe.match(v) and "url" not in v.lower():
            keep.append(f"{k}: {v}")
    return "; ".join(keep)


class _Sanitizer(HTMLParser):
    def __init__(self, props=STYLE_PROPS, safe=SAFE_VALUE):
        super().__init__(convert_charrefs=True)
        self.out, self.stack, self.skip = [], [], 0
        self.props, self.safe = props, safe

    def handle_starttag(self, tag, attrs):
        if tag in DROP_CONTENT:
            self.skip += 1
            return
        if self.skip or tag not in ALLOWED:
            return
        a, extra = dict(attrs), ""
        style = a.get("style") or ""
        if tag == "font":  # produced by some browsers' colour/size commands
            if a.get("color"):
                style += f";color:{a['color']}"
            if a.get("face"):
                style += f";font-family:{a['face']}"
            tag_out = "span"
        else:
            tag_out = tag
        style = _clean_style(style, self.props, self.safe)
        if style:
            extra += f' style="{escape(style)}"'
        href = (a.get("href") or "").strip()
        if tag == "a" and re.match(r"^/(post|scholarships|guides|category|deadline-soon)(/|$)", href):
            extra += f' href="{escape(href)}"'  # our own pages: same tab, normal link
        elif tag == "a" and re.match(r"^(https?://|mailto:)", href, re.I):
            extra += f' href="{escape(href)}" target="_blank" rel="noopener nofollow"'
        if tag == "ol" and (a.get("start") or "").isdigit():
            extra += f' start="{a["start"]}"'
        if tag in ("td", "th"):
            for k in ("colspan", "rowspan"):
                if (a.get(k) or "").isdigit():
                    extra += f' {k}="{a[k]}"'
        self.out.append(f"<{tag_out}{extra}>")
        if tag not in VOID:
            self.stack.append((tag, tag_out))

    def handle_endtag(self, tag):
        if tag in DROP_CONTENT:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or not any(t == tag for t, _ in self.stack):
            return
        while self.stack:
            t, out = self.stack.pop()
            self.out.append(f"</{out}>")
            if t == tag:
                break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(escape(data, quote=False))


def sanitize(html, email=False):
    p = _Sanitizer(EMAIL_PROPS, EMAIL_SAFE_VALUE) if email else _Sanitizer()
    p.feed(html or "")
    p.close()
    while p.stack:
        p.out.append(f"</{p.stack.pop()[1]}>")
    return "".join(p.out).strip()


def _bold(text):
    """Unicode 'bold' letters, because social networks have no real formatting."""
    out = []
    for ch in text:
        if "A" <= ch <= "Z":
            out.append(chr(0x1D5D4 + ord(ch) - ord("A")))
        elif "a" <= ch <= "z":
            out.append(chr(0x1D5EE + ord(ch) - ord("a")))
        elif "0" <= ch <= "9":
            out.append(chr(0x1D7EC + ord(ch) - ord("0")))
        else:
            out.append(ch)
    return "".join(out)


class _Plain(HTMLParser):
    def __init__(self, fancy):
        super().__init__(convert_charrefs=True)
        self.fancy, self.out, self.lists = fancy, "", []
        self.bold = 0
        self.href = None
        self.link_start = 0

    def _newlines(self, n):
        if not self.out or self.out.endswith("• ") or re.search(r"(^|\n) *\d+\. $", self.out):
            return  # text inside <li><p> stays on the bullet's line
        self.out = self.out.rstrip(" \n") + "\n" * n

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._newlines(2)
            self.bold += 1
        elif tag in ("strong", "b"):
            self.bold += 1
        elif tag in ("ul", "ol"):
            self._newlines(1 if self.lists else 2)
            start = a.get("start") or "1"
            self.lists.append([tag, int(start) - 1 if start.isdigit() else 0])
        elif tag == "li":
            trimmed = self.out.rstrip(" \n")
            gap = 2 if len(self.lists) == 1 and self.out.endswith("\n\n") else 1
            self.out = trimmed + ("\n" * gap if trimmed else "")
            indent = "   " * max(0, len(self.lists) - 1)
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                self.out += f"{indent}{self.lists[-1][1]}. "
            else:
                self.out += f"{indent}• "
        elif tag == "br":
            self.out += "\n"
        elif tag in ("p", "div", "blockquote", "table", "pre"):
            self._newlines(1 if self.lists else 2)
        elif tag == "tr":
            self._newlines(1)
        elif tag == "hr":
            self._newlines(2)
            self.out += "———"
            self._newlines(2)
        elif tag == "a":
            self.href = a.get("href")
            self.link_start = len(self.out)

    def handle_endtag(self, tag):
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.bold = max(0, self.bold - 1)
            self._newlines(1)
        elif tag in ("strong", "b"):
            self.bold = max(0, self.bold - 1)
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            if not self.lists:
                self.out = self.out.rstrip(" \n") + "\n\n"
        elif tag in ("p", "div", "blockquote", "table", "pre") and not self.lists:
            self._newlines(2)
        elif tag in ("td", "th"):
            self.out += "  "
        elif tag == "a" and self.href:
            if self.href.startswith("http") and "://" not in self.out[self.link_start:]:
                self.out += f" ({self.href})"
            self.href = None

    def handle_data(self, data):
        text = re.sub(r"[ \t\r\n]+", " ", data)
        if not self.out or self.out.endswith(("\n", " ")):
            text = text.lstrip(" ")
        if self.fancy and self.bold and "://" not in text and not text.startswith(("#", "@")):
            text = " ".join(w if w.startswith(("#", "@")) else _bold(w) for w in text.split(" "))
        self.out += text


def to_plain(html, fancy=True):
    p = _Plain(fancy)
    p.feed(sanitize(html))
    p.close()
    text = "\n".join(line.rstrip() for line in p.out.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()
