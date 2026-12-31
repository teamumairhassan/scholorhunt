#!/usr/bin/env python3
"""Sign one ScholarHunt create_post/update_post payload for the private pull inbox.

The secret is read from SCHOLARHUNT_INBOX_HMAC_SECRET or --secret-file.
It is never accepted as a command-line value and never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from pull_core import sign_envelope


def read_secret(path=None):
    if path:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    return os.environ.get("SCHOLARHUNT_INBOX_HMAC_SECRET", "").strip()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("payload", help="JSON file containing create_post/update_post arguments")
    parser.add_argument("--action", choices=("create_post", "update_post"), default="create_post")
    parser.add_argument("--out", required=True, help="where to write the signed envelope")
    parser.add_argument("--secret-file", help="file containing the HMAC secret")
    parser.add_argument("--ttl-hours", type=float, default=168,
                        help="envelope lifetime; use <=2 for jobs, default 168")
    args = parser.parse_args(argv)

    secret = read_secret(args.secret_file)
    if len(secret) < 32:
        parser.error("HMAC secret is missing or shorter than 32 characters")
    with open(args.payload, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    envelope = sign_envelope(payload, secret, ttl_seconds=int(args.ttl_hours * 3600), action=args.action)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(envelope, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    print(json.dumps({"event_id": envelope["event_id"], "out": args.out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
