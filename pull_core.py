"""Core logic for ScholarHunt's signed pull-inbox.

This module deliberately has no ScholarHunt-repo imports.  In production the
``create_fn`` passed to :class:`Importer` is a thin local adapter around the
existing ``connector.call_tool("create_post", payload)`` running inside the
server process, so no inbound HTTP request to /mcp is needed.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

ENVELOPE_VERSION = 1
INBOX_DOMAIN = b"scholarhunt-inbox-v1\n"
STATUS_DOMAIN = b"scholarhunt-status-v1\n"
MAX_ENVELOPE_BYTES = 1_000_000
MAX_CONTENT_CHARS = 200_000
MAX_SOCIAL_CHARS = 20_000

CATEGORIES = {
    "bs-ms-scholarships",
    "phd-scholarships",
    "postdoc-fellowships",
    "summer-schools",
    "conferences",
    "internships",
    "jobs",
}

# Only the fields current ScholarHunt posts need.  In particular this excludes
# allow_duplicate, image_url/image_prompt/image_base64 and library image ids,
# which keeps a leaked signing key from becoming a general admin API.
AUDIENCES = {"main", "extra_image", "extra_reel"}

ALLOWED_CREATE_KEYS = {
    "title",
    "category",
    "content_html",
    "social_text",
    "official_url",
    "apply_url",
    "deadline_date",
    "country",
    "degree_level",
    "funding_type",
    "job_posted_date",
    "action",
    "fancy",
    "audience",
    "card",
}

ALLOWED_UPDATE_KEYS = {
    "id", "slug", "title", "category", "content_html", "social_text",
    "official_url", "apply_url", "deadline_date", "country", "degree_level",
    "funding_type", "fancy", "audience", "card",
}
ALLOWED_PAYLOAD_KEYS = ALLOWED_CREATE_KEYS

ALLOWED_CARD_KEYS = {
    "heading",
    "title",
    "intro",
    "company",
    "location",
    "salary",
    "job_type",
    "kind",
    "facts",
    "key_details",
    "benefits",
    "fields",
    "deadline",
    "country_code",
    "country",
    "thumb_template",
    "social_template",
}

_EVENT_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_URL_RE = re.compile(r"^https?://[^\s]+$", re.I)


class ValidationError(ValueError):
    """The envelope/payload must be rejected without creating a post."""


class ImportRejected(Exception):
    """The existing create_post validation rejected the payload (terminal)."""


class TransientImportError(Exception):
    """A temporary local failure; the same event may be retried later."""


def utcnow():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(value, field):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise ValidationError(f"{field} must be an ISO-8601 timestamp")
    if dt.tzinfo is None:
        raise ValidationError(f"{field} must include a timezone")
    return dt.astimezone(timezone.utc)


def canonical_bytes(obj, domain):
    return domain + json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def _hmac_hex(secret, data):
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    if not secret or len(secret) < 32:
        raise ValidationError("HMAC secret must be at least 32 bytes")
    return hmac.new(secret, data, hashlib.sha256).hexdigest()


def payload_hash(payload):
    return hashlib.sha256(canonical_bytes(payload, b"scholarhunt-payload-v1\n")).hexdigest()


def _check_string(payload, key, max_len, required=False):
    value = payload.get(key)
    if value is None:
        if required:
            raise ValidationError(f"{key} is required")
        return
    if not isinstance(value, str):
        raise ValidationError(f"{key} must be a string")
    if required and not value.strip():
        raise ValidationError(f"{key} is required")
    if len(value) > max_len:
        raise ValidationError(f"{key} is too long")


def _check_card(card):
    if card is None:
        return
    if not isinstance(card, dict):
        raise ValidationError("card must be an object")
    unknown = set(card) - ALLOWED_CARD_KEYS
    if unknown:
        raise ValidationError("card contains unsupported keys: " + ", ".join(sorted(unknown)))
    for key, value in card.items():
        if key in ("facts", "key_details"):
            if not isinstance(value, list) or len(value) > 10:
                raise ValidationError(f"card.{key} must be a list of at most 10 rows")
            for row in value:
                if not isinstance(row, dict) or set(row) - {"label", "value"}:
                    raise ValidationError(f"card.{key} rows must contain only label/value")
                if not all(isinstance(row.get(k), str) and len(row.get(k, "")) <= 300
                           for k in ("label", "value")):
                    raise ValidationError(f"card.{key} label/value must be short strings")
        elif key in ("benefits", "fields"):
            if not isinstance(value, list) or len(value) > 12:
                raise ValidationError(f"card.{key} must be a list of at most 12 strings")
            if not all(isinstance(v, str) and len(v) <= 300 for v in value):
                raise ValidationError(f"card.{key} must contain short strings")
        elif not isinstance(value, str) or len(value) > 1000:
            raise ValidationError(f"card.{key} must be a short string")


def _check_common(payload):
    _check_string(payload, "title", 200)
    _check_string(payload, "category", 60)
    _check_string(payload, "content_html", MAX_CONTENT_CHARS)
    _check_string(payload, "social_text", MAX_SOCIAL_CHARS)
    _check_string(payload, "official_url", 500)
    _check_string(payload, "apply_url", 500)
    _check_string(payload, "deadline_date", 40)
    _check_string(payload, "country", 80)
    _check_string(payload, "degree_level", 60)
    _check_string(payload, "funding_type", 60)
    if payload.get("category") is not None and payload["category"] not in CATEGORIES:
        raise ValidationError("category must be an exact ScholarHunt category slug")
    if "fancy" in payload and not isinstance(payload["fancy"], bool):
        raise ValidationError("fancy must be a boolean")
    if "audience" in payload and payload["audience"] not in AUDIENCES:
        raise ValidationError("audience must be 'main', 'extra_image' or 'extra_reel'")
    if payload.get("audience") in ("extra_image", "extra_reel") and payload.get("category") == "jobs":
        raise ValidationError("extra-account audiences are for scholarships, not jobs")
    for key in ("official_url", "apply_url"):
        value = payload.get(key) or ""
        if value and not _URL_RE.match(value):
            raise ValidationError(f"{key} must start with http:// or https://")
    _check_card(payload.get("card"))


def validate_payload(payload, action="create_post"):
    """Strict allowlist validation before existing create/update validation."""
    if not isinstance(payload, dict):
        raise ValidationError("payload must be an object")
    if action == "create_post":
        unknown = set(payload) - ALLOWED_CREATE_KEYS
        if unknown:
            raise ValidationError("payload contains unsupported keys: " + ", ".join(sorted(unknown)))
        _check_string(payload, "title", 200, required=True)
        _check_string(payload, "category", 60, required=True)
        _check_string(payload, "content_html", MAX_CONTENT_CHARS, required=True)
        _check_string(payload, "job_posted_date", 40)
        _check_common(payload)
        if payload.get("action") not in ("queue", "now"):
            raise ValidationError("action must be explicitly 'queue' or 'now'")
        if payload["category"] == "jobs":
            if payload["action"] != "now":
                raise ValidationError("jobs must use action='now'")
            if not payload.get("apply_url"):
                raise ValidationError("apply_url is required for jobs")
            if not payload.get("job_posted_date"):
                raise ValidationError("job_posted_date is required for jobs")
        return payload
    if action == "update_post":
        unknown = set(payload) - ALLOWED_UPDATE_KEYS
        if unknown:
            raise ValidationError("payload contains unsupported keys: " + ", ".join(sorted(unknown)))
        has_id = payload.get("id") is not None
        has_slug = payload.get("slug") is not None
        if has_id == has_slug:
            raise ValidationError("update_post requires exactly one of id or slug")
        if has_id and (not isinstance(payload["id"], int) or isinstance(payload["id"], bool) or payload["id"] <= 0):
            raise ValidationError("id must be a positive integer")
        if has_slug:
            _check_string(payload, "slug", 200, required=True)
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", payload["slug"]):
                raise ValidationError("slug has an invalid format")
        if not (set(payload) - {"id", "slug"}):
            raise ValidationError("update_post requires at least one field to change")
        _check_common(payload)
        return payload
    raise ValidationError("unsupported envelope action")


def sign_envelope(payload, secret, event_id=None, issued_at=None, ttl_seconds=7 * 24 * 3600, action="create_post"):
    validate_payload(payload, action)
    issued = issued_at or utcnow()
    if issued.tzinfo is None:
        issued = issued.replace(tzinfo=timezone.utc)
    envelope = {
        "version": ENVELOPE_VERSION,
        "event_id": event_id or str(uuid.uuid4()),
        "issued_at": _iso(issued),
        "expires_at": _iso(issued + timedelta(seconds=ttl_seconds)),
        "action": action,
        "payload_sha256": payload_hash(payload),
        "payload": payload,
    }
    if not _EVENT_ID_RE.match(envelope["event_id"]):
        raise ValidationError("event_id must be a lowercase UUID")
    unsigned = dict(envelope)
    envelope["signature"] = _hmac_hex(secret, canonical_bytes(unsigned, INBOX_DOMAIN))
    return envelope


def verify_envelope(envelope, secret, now=None, raw_size=None):
    if raw_size is not None and raw_size > MAX_ENVELOPE_BYTES:
        raise ValidationError("envelope is larger than 1 MB")
    if not isinstance(envelope, dict):
        raise ValidationError("envelope must be an object")
    expected_keys = {
        "version", "event_id", "issued_at", "expires_at", "action",
        "payload_sha256", "payload", "signature",
    }
    if set(envelope) != expected_keys:
        raise ValidationError("envelope keys do not match the v1 format")
    if envelope["version"] != ENVELOPE_VERSION or envelope["action"] not in ("create_post", "update_post"):
        raise ValidationError("unsupported envelope version/action")
    if not isinstance(envelope["event_id"], str) or not _EVENT_ID_RE.match(envelope["event_id"]):
        raise ValidationError("event_id must be a lowercase UUID")

    unsigned = {k: v for k, v in envelope.items() if k != "signature"}
    expected_sig = _hmac_hex(secret, canonical_bytes(unsigned, INBOX_DOMAIN))
    if not isinstance(envelope["signature"], str) or not hmac.compare_digest(
        envelope["signature"], expected_sig
    ):
        raise ValidationError("signature verification failed")

    payload = validate_payload(envelope["payload"], envelope["action"])
    if envelope["payload_sha256"] != payload_hash(payload):
        raise ValidationError("payload hash mismatch")

    now = now or utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    issued = _parse_iso(envelope["issued_at"], "issued_at")
    expires = _parse_iso(envelope["expires_at"], "expires_at")
    if issued > now + timedelta(minutes=5):
        raise ValidationError("envelope issued_at is in the future")
    if expires <= now:
        raise ValidationError("envelope has expired")
    if expires - issued > timedelta(days=14):
        raise ValidationError("envelope lifetime is too long")
    return envelope


def sign_status(status, secret):
    signed = dict(status)
    signed.pop("signature", None)
    signed["signature"] = _hmac_hex(secret, canonical_bytes(signed, STATUS_DOMAIN))
    return signed


def verify_status(status, secret, max_age_seconds=3600, now=None):
    if not isinstance(status, dict) or "signature" not in status:
        raise ValidationError("status snapshot is unsigned")
    unsigned = {k: v for k, v in status.items() if k != "signature"}
    expected = _hmac_hex(secret, canonical_bytes(unsigned, STATUS_DOMAIN))
    if not hmac.compare_digest(str(status["signature"]), expected):
        raise ValidationError("status signature verification failed")
    generated = _parse_iso(status.get("generated_at"), "generated_at")
    now = now or utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if generated > now + timedelta(minutes=5):
        raise ValidationError("status snapshot is from the future")
    if (now - generated).total_seconds() > max_age_seconds:
        raise ValidationError("status snapshot is stale")
    return status


class SqliteEventStore:
    """Prototype event store.  Production uses the same table in the app DB."""

    def __init__(self, path):
        self.path = path
        self.con = sqlite3.connect(path)
        self.con.row_factory = sqlite3.Row
        self.con.execute(
            """
            CREATE TABLE IF NOT EXISTS inbox_events(
              event_id TEXT PRIMARY KEY,
              payload_sha256 TEXT NOT NULL,
              title TEXT NOT NULL DEFAULT '',
              official_url TEXT NOT NULL DEFAULT '',
              apply_url TEXT NOT NULL DEFAULT '',
              status TEXT NOT NULL,
              post_id INTEGER,
              attempts INTEGER NOT NULL DEFAULT 0,
              result_json TEXT NOT NULL DEFAULT '',
              error TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            )
            """
        )
        self.con.commit()

    def close(self):
        self.con.close()

    def get(self, event_id):
        row = self.con.execute(
            "SELECT * FROM inbox_events WHERE event_id=?", (event_id,)
        ).fetchone()
        return dict(row) if row else None

    def claim(self, envelope):
        """Return (state, row).  State is new/retry/completed/failed/processing."""
        event_id = envelope["event_id"]
        payload = envelope["payload"]
        now = _iso(utcnow())
        cur = self.con.execute(
            """
            INSERT INTO inbox_events(
              event_id, payload_sha256, title, official_url, apply_url,
              status, attempts, created_at, updated_at)
            VALUES(?,?,?,?,?,'processing',1,?,?)
            ON CONFLICT(event_id) DO NOTHING
            """,
            (
                event_id,
                envelope["payload_sha256"],
                payload.get("title", ""),
                payload.get("official_url", ""),
                payload.get("apply_url", ""),
                now,
                now,
            ),
        )
        self.con.commit()
        if cur.rowcount == 1:
            return "new", self.get(event_id)

        row = self.get(event_id)
        if row["payload_sha256"] != envelope["payload_sha256"]:
            raise ValidationError("event_id was already used with a different payload")
        if row["status"] == "pending_retry":
            cur = self.con.execute(
                """
                UPDATE inbox_events
                SET status='processing', attempts=attempts+1, updated_at=?
                WHERE event_id=? AND status='pending_retry'
                """,
                (now, event_id),
            )
            self.con.commit()
            if cur.rowcount == 1:
                return "retry", self.get(event_id)
            row = self.get(event_id)
        return row["status"], row

    def complete(self, event_id, post_id, result, recovered=False):
        status = "completed_recovered" if recovered else "completed"
        self.con.execute(
            """
            UPDATE inbox_events
            SET status=?, post_id=?, result_json=?, error='', updated_at=?
            WHERE event_id=?
            """,
            (status, post_id, json.dumps(result, ensure_ascii=False), _iso(utcnow()), event_id),
        )
        self.con.commit()
        return self.get(event_id)

    def fail(self, event_id, error, retryable=False):
        status = "pending_retry" if retryable else "failed"
        self.con.execute(
            "UPDATE inbox_events SET status=?, error=?, updated_at=? WHERE event_id=?",
            (status, str(error)[:1000], _iso(utcnow()), event_id),
        )
        self.con.commit()
        return self.get(event_id)

    def recent(self, limit=50):
        rows = self.con.execute(
            "SELECT * FROM inbox_events ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


class Importer:
    """Verify + claim + create exactly once (as far as the event store can tell)."""

    def __init__(self, store, create_fn, find_existing_fn=None, execute_fn=None):
        self.store = store
        self.create_fn = create_fn
        self.find_existing_fn = find_existing_fn
        self.execute_fn = execute_fn

    def process(self, envelope, secret, now=None, raw_size=None):
        envelope = verify_envelope(envelope, secret, now=now, raw_size=raw_size)
        state, row = self.store.claim(envelope)
        event_id = envelope["event_id"]

        if state in ("completed", "completed_recovered"):
            return {"event_id": event_id, "status": "already_completed",
                    "post_id": row.get("post_id")}
        if state == "failed":
            return {"event_id": event_id, "status": "already_failed",
                    "error": row.get("error", "")}
        if state == "processing":
            # A previous worker may have crashed after insert/publish but before
            # marking the event complete.  Never blindly create again.
            existing = None
            if envelope["action"] == "create_post" and self.find_existing_fn:
                existing = self.find_existing_fn(envelope["payload"])
            if existing:
                post_id = existing.get("id") if isinstance(existing, dict) else existing
                self.store.complete(
                    event_id, post_id,
                    {"recovered": True, "existing_post": existing}, recovered=True,
                )
                return {"event_id": event_id, "status": "completed_recovered",
                        "post_id": post_id}
            return {"event_id": event_id, "status": "processing_needs_check"}

        try:
            if self.execute_fn:
                result = self.execute_fn(envelope["action"], envelope["payload"])
            elif envelope["action"] == "create_post":
                result = self.create_fn(envelope["payload"])
            else:
                raise ImportRejected("update_post is not supported by this importer")
        except ImportRejected as exc:
            self.store.fail(event_id, exc, retryable=False)
            return {"event_id": event_id, "status": "failed", "error": str(exc)}
        except TransientImportError as exc:
            self.store.fail(event_id, exc, retryable=True)
            return {"event_id": event_id, "status": "pending_retry", "error": str(exc)}

        if not isinstance(result, dict) or not result.get("id"):
            error = "executor did not return a post id"
            self.store.fail(event_id, error, retryable=False)
            return {"event_id": event_id, "status": "failed", "error": error}

        self.store.complete(event_id, result["id"], result)
        return {"event_id": event_id, "status": "completed",
                "post_id": result["id"], "result": result}
