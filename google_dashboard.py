"""Admin > Google: Google Analytics 4 + Google Search Console in one dashboard.

Data comes from the official Google APIs (GA4 Data API, Search Console API),
authenticated as a Google Cloud *service account* (read-only scopes). The
service-account JSON key is a secret: it lives only in the server environment
(GOOGLE_SERVICE_ACCOUNT_JSON / GOOGLE_APPLICATION_CREDENTIALS) or in the
settings table when pasted into this admin page. It is never rendered back,
never logged and never committed.

Until a key is saved and its email has been granted access to the GA4 property
and the Search Console property, the page shows a setup-pending state with the
exact steps — it never invents numbers.

No extra dependency: the service-account JWT is signed RS256 with the standard
library only (DER parsing + RSA PKCS#1 v1.5), so the cPanel virtualenv needs
nothing new installed.
"""
import base64
import hashlib
import json
import os
import time
from datetime import datetime, timedelta
from urllib.parse import quote

import requests
from flask import flash, redirect, render_template, request, url_for

A = None  # the app module, set by init()

MEASUREMENT_ID = "G-WL4WJGTWCW"          # GA4 web stream on scholarhunt.site (public, in every page)
DEFAULT_GSC_SITE = "sc-domain:scholarhunt.site"
SCOPES = ("https://www.googleapis.com/auth/analytics.readonly "
          "https://www.googleapis.com/auth/webmasters.readonly")
TOKEN_URL = "https://oauth2.googleapis.com/token"
CACHE_SECONDS = 600                      # API answers are cached 10 minutes (quota + page speed)

_token = {"value": "", "until": 0, "email": ""}
_cache = {}


class GoogleError(Exception):
    """A Google API call failed; the message is safe to show the admin (no secrets)."""


# ------------------------------------------------------------------ RS256 JWT (stdlib only)

def _der_read(data, pos):
    """One DER TLV at pos -> (tag, content_bytes, next_pos)."""
    tag = data[pos]
    pos += 1
    first = data[pos]
    pos += 1
    if first & 0x80:
        count = first & 0x7F
        length = int.from_bytes(data[pos:pos + count], "big")
        pos += count
    else:
        length = first
    return tag, data[pos:pos + length], pos + length


def _rsa_numbers(pem):
    """(n, d) from a PEM RSA private key (PKCS#8, as Google issues, or plain PKCS#1)."""
    body = "".join(line.strip() for line in pem.splitlines() if line.strip() and "-----" not in line)
    der = base64.b64decode(body)
    tag, seq, _ = _der_read(der, 0)
    if tag != 0x30:
        raise ValueError("not a DER sequence")
    pos = 0
    parts = []
    while pos < len(seq):
        tag, content, pos = _der_read(seq, pos)
        parts.append((tag, content))
    if len(parts) >= 3 and parts[2][0] == 0x04:      # PKCS#8: version, algorithm, octet-string key
        tag, seq, _ = _der_read(parts[2][1], 0)
        pos, parts = 0, []
        while pos < len(seq):
            tag, content, pos = _der_read(seq, pos)
            parts.append((tag, content))
    ints = [int.from_bytes(content, "big") for tag, content in parts if tag == 0x02]
    if len(ints) < 4:                                 # version, n, e, d, ...
        raise ValueError("RSA key fields missing")
    return ints[1], ints[3]


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def sign_jwt(claims, pem):
    """RS256-signed JWT for the service-account OAuth2 flow."""
    n, d = _rsa_numbers(pem)
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64url(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = f"{header}.{payload}".encode()
    digest = hashlib.sha256(signing_input).digest()
    # DigestInfo prefix for SHA-256, then PKCS#1 v1.5 padding to the key size.
    digest_info = bytes.fromhex("3031300d060960864801650304020105000420") + digest
    size = (n.bit_length() + 7) // 8
    padded = b"\x00\x01" + b"\xff" * (size - len(digest_info) - 3) + b"\x00" + digest_info
    signature = pow(int.from_bytes(padded, "big"), d, n).to_bytes(size, "big")
    return signing_input.decode() + "." + _b64url(signature)


# ------------------------------------------------------------------ credentials + API calls

def service_account(con):
    """The parsed service-account key dict, or None. Env wins over the settings table."""
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw and os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
        try:
            with open(os.environ["GOOGLE_APPLICATION_CREDENTIALS"], encoding="utf-8") as fh:
                raw = fh.read()
        except OSError:
            raw = ""
    if not raw:
        raw = A.get_setting(con, "google_service_account_json")
    if not raw:
        return None
    try:
        key = json.loads(raw)
    except ValueError:
        return None
    if key.get("type") != "service_account" or not key.get("client_email") or not key.get("private_key"):
        return None
    return key


def access_token(key):
    now = int(time.time())
    if _token["value"] and _token["email"] == key["client_email"] and _token["until"] > now + 60:
        return _token["value"]
    assertion = sign_jwt({"iss": key["client_email"], "scope": SCOPES, "aud": TOKEN_URL,
                          "iat": now, "exp": now + 3600}, key["private_key"])
    resp = requests.post(TOKEN_URL, timeout=15,
                         data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                               "assertion": assertion})
    if resp.status_code != 200:
        raise GoogleError(f"Google sign-in failed ({resp.status_code}). Check the service-account key.")
    data = resp.json()
    _token.update(value=data["access_token"], until=now + int(data.get("expires_in", 3600)),
                  email=key["client_email"])
    return _token["value"]


def api(key, method, url, body=None):
    resp = requests.request(method, url, timeout=20, json=body,
                            headers={"Authorization": f"Bearer {access_token(key)}"})
    if resp.status_code >= 400:
        message = ""
        try:
            message = (resp.json().get("error") or {}).get("message", "")
        except ValueError:
            pass
        raise GoogleError(f"Google API {resp.status_code}: {message or 'request failed'}"[:300])
    return resp.json() if resp.content else {}


def cached(name, build):
    hit = _cache.get(name)
    if hit and hit[0] > time.time():
        return hit[1]
    value = build()
    _cache[name] = (time.time() + CACHE_SECONDS, value)
    return value


# ------------------------------------------------------------------ GA4

def ga_property_id(con, key):
    """Numeric GA4 property id: saved setting / env, else discovered via the Admin API."""
    saved = (A.get_setting(con, "google_ga_property_id") or os.environ.get("GA4_PROPERTY_ID", "")).strip()
    if saved:
        return saved.removeprefix("properties/")
    data = api(key, "GET", "https://analyticsadmin.googleapis.com/v1beta/accountSummaries")
    for account in data.get("accountSummaries", []):
        for prop in account.get("propertySummaries", []):
            pid = (prop.get("property") or "").removeprefix("properties/")
            if pid:
                A.set_setting(con, "google_ga_property_id", pid)
                con.commit()
                return pid
    raise GoogleError("No GA4 property is shared with this service account yet.")


def _ga_rows(data):
    rows = []
    for row in data.get("rows", []):
        dims = [d.get("value", "") for d in row.get("dimensionValues", [])]
        mets = [m.get("value", "0") for m in row.get("metricValues", [])]
        rows.append((dims, mets))
    return rows


def ga_report(con, key):
    pid = ga_property_id(con, key)
    base = f"https://analyticsdata.googleapis.com/v1beta/properties/{pid}"

    def build():
        realtime = api(key, "POST", base + ":runRealtimeReport",
                       {"metrics": [{"name": "activeUsers"}]})
        active_now = int(_ga_rows(realtime)[0][1][0]) if _ga_rows(realtime) else 0

        def totals(start):
            data = api(key, "POST", base + ":runReport",
                       {"dateRanges": [{"startDate": start, "endDate": "today"}],
                        "metrics": [{"name": "activeUsers"}, {"name": "screenPageViews"},
                                    {"name": "sessions"}]})
            rows = _ga_rows(data)
            vals = [int(float(v)) for v in rows[0][1]] if rows else [0, 0, 0]
            return {"users": vals[0], "views": vals[1], "sessions": vals[2]}

        def top(dimension, metric, limit=10):
            data = api(key, "POST", base + ":runReport",
                       {"dateRanges": [{"startDate": "28daysAgo", "endDate": "today"}],
                        "dimensions": [{"name": dimension}], "metrics": [{"name": metric}],
                        "orderBys": [{"metric": {"metricName": metric}, "desc": True}], "limit": limit})
            return [{"label": dims[0] or "(not set)", "n": int(float(mets[0]))}
                    for dims, mets in _ga_rows(data)]

        return {"property_id": pid, "active_now": active_now, "today": totals("today"),
                "last28": totals("28daysAgo"), "pages": top("pagePath", "screenPageViews"),
                "countries": top("country", "activeUsers", 8),
                "sources": top("sessionSourceMedium", "sessions", 8)}

    return cached("ga:" + pid, build)


# ------------------------------------------------------------------ Search Console

def gsc_report(con, key):
    site = (A.get_setting(con, "google_gsc_site") or DEFAULT_GSC_SITE).strip()
    encoded = quote(site, safe="")
    base = f"https://searchconsole.googleapis.com/webmasters/v3/sites/{encoded}"

    def build():
        today = datetime.now(A.BERLIN).date()
        start = (today - timedelta(days=27)).isoformat()

        def query(dimensions=(), limit=10):
            body = {"startDate": start, "endDate": today.isoformat(), "rowLimit": limit}
            if dimensions:
                body["dimensions"] = list(dimensions)
            return api(key, "POST", base + "/searchAnalytics/query", body).get("rows", [])

        totals = query(limit=1)
        t = totals[0] if totals else {}
        indexed = submitted = None
        try:
            for sitemap in api(key, "GET", base + "/sitemaps").get("sitemap", []):
                for content in sitemap.get("contents", []):
                    submitted = (submitted or 0) + int(content.get("submitted", 0))
                    indexed = (indexed or 0) + int(content.get("indexed", 0))
        except GoogleError:
            pass  # sitemap figures are a bonus; search analytics above is the core
        shape = lambda rows: [{"label": r["keys"][0], "clicks": int(r.get("clicks", 0)),
                               "impressions": int(r.get("impressions", 0)),
                               "ctr": round(100 * r.get("ctr", 0), 1),
                               "position": round(r.get("position", 0), 1)} for r in rows]
        return {"site": site, "start": start, "end": today.isoformat(),
                "clicks": int(t.get("clicks", 0)), "impressions": int(t.get("impressions", 0)),
                "ctr": round(100 * t.get("ctr", 0), 1), "position": round(t.get("position", 0), 1),
                "queries": shape(query(("query",))), "pages": shape(query(("page",))),
                "indexed": indexed, "submitted": submitted}

    return cached("gsc:" + site, build)


# ------------------------------------------------------------------ wiring

def init(app_module):
    global A
    A = app_module
    app = A.app

    @app.get("/admin/google", endpoint="google_dashboard_page")
    @A.admin_required
    def google_dashboard_page():
        con = A.db()
        key = service_account(con)
        ga = gsc = ga_error = gsc_error = None
        if key:
            try:
                ga = ga_report(con, key)
            except Exception as exc:  # shown on the page, never a 500 for the admin
                ga_error = str(exc)
            try:
                gsc = gsc_report(con, key)
            except Exception as exc:
                gsc_error = str(exc)
        own = None
        try:
            import analytics
            today = analytics.report(con, 1)
            own = {"visitors": today["visitors"], "views": today["views"],
                   "active_now": today["active_now"]}
        except Exception:
            pass
        return render_template(
            "google_dashboard.html", measurement_id=MEASUREMENT_ID,
            connected=bool(key), service_email=(key or {}).get("client_email", ""),
            ga=ga, gsc=gsc, ga_error=ga_error, gsc_error=gsc_error, own=own,
            ga_property_id=A.get_setting(con, "google_ga_property_id"),
            gsc_site=A.get_setting(con, "google_gsc_site") or DEFAULT_GSC_SITE,
            fetched=datetime.now(A.BERLIN).strftime("%d %b %Y %H:%M"))

    @app.post("/admin/google/settings", endpoint="google_dashboard_settings")
    @A.admin_required
    def google_dashboard_settings():
        con = A.db()
        what = request.form.get("what")
        if what == "save_key":
            raw = request.form.get("service_account_json", "").strip()
            try:
                key = json.loads(raw)
                assert key.get("type") == "service_account" and key.get("client_email") \
                    and "PRIVATE KEY" in key.get("private_key", "")
                _rsa_numbers(key["private_key"])  # prove the key parses before saving it
            except Exception:
                flash("That does not look like a Google service-account JSON key. Nothing was saved.")
                return redirect(url_for("google_dashboard_page"))
            A.set_setting(con, "google_service_account_json", raw)
            con.commit()
            _token.update(value="", until=0, email="")
            _cache.clear()
            flash(f"Key saved. Now add {key['client_email']} to the GA4 property and to "
                  "Search Console (steps below), then reload this page.")
        elif what == "save_ids":
            pid = request.form.get("ga_property_id", "").strip().removeprefix("properties/")
            if pid and not pid.isdigit():
                flash("The GA4 property ID is numbers only (Admin > Property settings).")
                return redirect(url_for("google_dashboard_page"))
            A.set_setting(con, "google_ga_property_id", pid)
            A.set_setting(con, "google_gsc_site",
                          request.form.get("gsc_site", "").strip() or DEFAULT_GSC_SITE)
            con.commit()
            _cache.clear()
            flash("Google settings saved.")
        elif what == "clear_key":
            A.set_setting(con, "google_service_account_json", "")
            con.commit()
            _token.update(value="", until=0, email="")
            _cache.clear()
            flash("Service-account key removed from the server.")
        return redirect(url_for("google_dashboard_page"))
