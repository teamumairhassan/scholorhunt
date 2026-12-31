"""Run: python3 -m unittest tests.test_pull_inbox -v"""
import json
import os
import sqlite3
import sys
import subprocess
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pull_core import (  # noqa: E402
    Importer,
    SqliteEventStore,
    ValidationError,
    finalize_status,
    format_public_key,
    load_private_key,
    parse_public_key,
    sign_envelope,
    validate_payload,
    verify_envelope,
    verify_status,
)
from pull_inbox import AppEventStore, GitHubInbox  # noqa: E402



def create_payload(**over):
    payload = {
        "title": "KAIST Scholarship 2027 in South Korea",
        "category": "bs-ms-scholarships",
        "content_html": "<p>" + "word " * 500 + "</p>",
        "social_text": "KAIST",
        "official_url": "https://example.edu/kaist",
        "apply_url": "https://example.edu/apply",
        "action": "now",
        "audience": "extra_image",
        "card": {"heading": "KAIST", "intro": "x", "country_code": "kr"},
    }
    payload.update(over)
    return payload


class PullInboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key_tmp = tempfile.TemporaryDirectory()
        cls.private_key_path = os.path.join(cls.key_tmp.name, "private-key.pem")
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "RSA",
             "-pkeyopt", "rsa_keygen_bits:2048", "-out", cls.private_key_path],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with open(cls.private_key_path, "r", encoding="utf-8") as fh:
            cls.private_key = load_private_key(fh.read())
        cls.public_key = parse_public_key(
            format_public_key(cls.private_key[:2]))

    @classmethod
    def tearDownClass(cls):
        cls.key_tmp.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SqliteEventStore(os.path.join(self.tmp.name, "events.db"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_audience_enum(self):
        for audience in ("main", "extra_image", "extra_reel"):
            validate_payload(create_payload(audience=audience))
        with self.assertRaises(ValidationError):
            validate_payload(create_payload(audience="everyone"))
        with self.assertRaises(ValidationError):
            validate_payload(create_payload(category="jobs", audience="extra_image",
                                            job_posted_date="2026-12-31"))

    def test_signed_create_replay_and_tamper(self):
        calls = []
        importer = Importer(self.store, lambda p: calls.append(p) or {"id": 42})
        envelope = sign_envelope(create_payload(), self.private_key)
        self.assertEqual(importer.process(envelope, self.public_key)["status"], "completed")
        self.assertEqual(importer.process(envelope, self.public_key)["status"], "already_completed")
        self.assertEqual(len(calls), 1)
        tampered = json.loads(json.dumps(envelope))
        tampered["payload"]["title"] = "Changed"
        with self.assertRaises(ValidationError):
            verify_envelope(tampered, self.public_key)

    def test_signed_update_by_slug(self):
        seen = []

        def execute(action, payload):
            seen.append((action, payload))
            return {"updated": True, "id": 7}

        importer = Importer(self.store, None, execute_fn=execute)
        payload = {"slug": "kaust-phd-fellowship-2027", "title": "KAUST PhD Fellowship 2027",
                   "content_html": "<p>updated</p>", "audience": "main"}
        envelope = sign_envelope(payload, self.private_key, action="update_post")
        result = importer.process(envelope, self.public_key)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["post_id"], 7)
        self.assertEqual(seen[0][0], "update_post")
        with self.assertRaises(ValidationError):
            validate_payload({"id": 1, "slug": "x", "title": "y"}, "update_post")
        with self.assertRaises(ValidationError):
            validate_payload({"slug": "x", "allow_duplicate": True}, "update_post")

    def test_status_integrity_and_freshness(self):
        status = finalize_status(
            {"generated_at": "2999-01-01T00:00:00Z", "posts": [], "queued": [], "events": []})
        with self.assertRaises(ValidationError):
            verify_status(status)
        tampered = dict(status, posts=[{"id": 1}])
        with self.assertRaises(ValidationError):
            verify_status(tampered)

    def test_github_empty_inbox_and_status_write(self):
        calls = []

        def transport(method, url, headers, body):
            calls.append((method, url, body))
            if method == "GET" and "/contents/inbox" in url:
                return 404, b"{}"
            if method == "GET" and "/contents/status/latest.json" in url:
                return 404, b"{}"
            if method == "PUT":
                return 201, b"{}"
            return 500, b"{}"

        github = GitHubInbox("teamumairhassan", "scholarhunt-inbox", "token", transport=transport)
        self.assertEqual(github.list_envelopes(), [])
        github.write_status({"generated_at": "2026-12-31T00:00:00Z"})
        self.assertTrue(any(c[0] == "PUT" for c in calls))

    def test_app_event_store_claim_replay(self):
        db_path = os.path.join(self.tmp.name, "app.db")

        class Conn:
            def __init__(self):
                self.raw = sqlite3.connect(db_path)
                self.raw.row_factory = sqlite3.Row

            def execute(self, sql, args=()):
                return self.raw.execute(sql, args)

            def commit(self):
                self.raw.commit()

            def close(self):
                self.raw.close()

        class FakeApp:
            @staticmethod
            def connect():
                return Conn()

        con = Conn()
        con.execute("""CREATE TABLE inbox_events(
          event_id TEXT PRIMARY KEY, payload_sha256 TEXT NOT NULL,
          title TEXT NOT NULL DEFAULT '', official_url TEXT NOT NULL DEFAULT '',
          apply_url TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, post_id INTEGER,
          attempts INTEGER NOT NULL DEFAULT 0, result_json TEXT NOT NULL DEFAULT '',
          error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        con.commit()
        con.close()

        store = AppEventStore(FakeApp)
        envelope = sign_envelope(create_payload(), self.private_key)
        self.assertEqual(store.claim(envelope)[0], "new")
        self.assertEqual(store.claim(envelope)[0], "processing")
        store.complete(envelope["event_id"], 99, {"id": 99})
        self.assertEqual(store.claim(envelope)[0], "completed")


if __name__ == "__main__":
    unittest.main()
