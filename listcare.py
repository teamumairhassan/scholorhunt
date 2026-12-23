"""Helpers that keep bulk mail healthy: cleaning uploaded lists, checking the sending domain and counting link clicks."""
import html
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

import mailer

DNS_URL = "https://dns.google/resolve"
TYPOS = {"gmial.com": "gmail.com", "gmai.com": "gmail.com", "gmal.com": "gmail.com", "gamil.com": "gmail.com",
         "gmail.co": "gmail.com", "gmail.con": "gmail.com", "gmaill.com": "gmail.com", "gnail.com": "gmail.com",
         "hotmial.com": "hotmail.com", "hotmail.con": "hotmail.com", "yahooo.com": "yahoo.com", "yahoo.con": "yahoo.com",
         "outlok.com": "outlook.com", "outlook.con": "outlook.com"}
ROLE = {"noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon", "postmaster", "abuse", "admin", "info",
        "support", "sales", "contact", "office", "webmaster"}
THROWAWAY = {"mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.com", "temp-mail.org", "yopmail.com",
             "trashmail.com", "sharklasers.com"}


def fix_typo(email):
    local, _, domain = email.rpartition("@")
    return f"{local}@{TYPOS[domain]}" if domain in TYPOS else email


def risk(email):
    """Why this address should not get bulk mail, or ''."""
    local, _, domain = email.partition("@")
    if local in ROLE:
        return "shared role address (info@, admin@ ...)"
    if domain in THROWAWAY:
        return "throwaway address"
    return ""


def tidy_name(name):
    """ALI KHAN / ali khan -> Ali Khan; names that already mix upper and lower case are left alone."""
    return name.title() if name and (name.isupper() or name.islower()) else name


def dns_lookup(name, kind):
    """(status, [answers]) or None when the lookup itself did not work."""
    if os.environ.get("EMAIL_DNS_CHECK") == "0":
        return None
    try:
        data = requests.get(DNS_URL, params={"name": name, "type": kind}, timeout=3).json()
        code = {"MX": 15, "A": 1, "TXT": 16}[kind]
        return data["Status"], [a["data"] for a in data.get("Answer", []) if a.get("type") == code]
    except Exception:
        return None


def is_dead(domain):
    """True only when DNS clearly says this domain cannot receive mail."""
    mx = dns_lookup(domain, "MX")
    if mx is None or mx[0] not in (0, 3):
        return False
    if mx[0] == 3:
        return True
    if mx[1]:
        return all(a.split()[-1] == "." for a in mx[1])
    a = dns_lookup(domain, "A")
    return bool(a and a[0] == 0 and not a[1])


def dead_domains(domains, budget=15):
    end = time.time() + budget
    with ThreadPoolExecutor(8) as pool:
        return {d for d, dead in pool.map(lambda d: (d, time.time() < end and is_dead(d)), list(domains)) if dead}


def spread(rows, email_of):
    """Take the domains in turn, so one provider does not get a long run of mails at once."""
    groups = {}
    for row in rows:
        groups.setdefault(email_of(row).partition("@")[2], []).append(row)
    queues = [list(reversed(g)) for g in groups.values()]
    out = []
    while queues:
        out += [q.pop() for q in queues]
        queues = [q for q in queues if q]
    return out


def domain_report(domain):
    """[(ok, text)] about the DNS records mail providers look at. ok is None when it could not be checked."""
    def txt(name, marker):
        r = dns_lookup(name, "TXT")
        return None if r is None else any(marker in a.replace('" "', "").strip('"').lower() for a in r[1])

    out = []
    for label, name, marker, fix in (
            ("SPF", domain, "v=spf1", "add it in cPanel > Email Deliverability"),
            ("DKIM", "default._domainkey." + domain, "p=", "turn it on in cPanel > Email Deliverability (your host may use another selector)"),
            ("DMARC", "_dmarc." + domain, "v=dmarc1", 'add a TXT record named _dmarc with the value "v=DMARC1; p=none"')):
        found = txt(name, marker)
        if found is None:
            out.append((None, f"{label}: could not be checked right now."))
        else:
            out.append((found, f"{label} for {domain}: found." if found else f"{label} for {domain}: not found - {fix}."))
    return out


# ------------------------------------------------------------------ link clicks

def click_token(secret, rid):
    return f"{rid}.{mailer.unsubscribe_token(secret, f'click:{rid}')[:16]}"


def read_token(secret, token):
    rid = (token or "").partition(".")[0]
    if rid.isdigit() and len(rid) < 12 and click_token(secret, int(rid)) == token:
        return int(rid)
    return None


def _host(url):
    return urlsplit(url).netloc.lower().removeprefix("www.")


def tag_url(url, base, token):
    """Add the reader's mark to a link to our own website; every other link stays as it is."""
    if not base or _host(url) != _host(base) or not url.lower().startswith(("http://", "https://")):
        return url
    p = urlsplit(url)
    query = parse_qsl(p.query, keep_blank_values=True) + [("em", token)]
    return urlunsplit((p.scheme, p.netloc, p.path or "/", urlencode(query), p.fragment))


def tag_html(body, base, token):
    return re.sub(r'(<a\b[^>]*?\shref=")([^"]*)(")',
                  lambda m: m[1] + html.escape(tag_url(html.unescape(m[2]), base, token)) + m[3], body)


def tag_text(text, base, token):
    return re.sub(r"https?://[^\s<>\"')]*[^\s<>\"').,;:!?]", lambda m: tag_url(m[0], base, token), text)
