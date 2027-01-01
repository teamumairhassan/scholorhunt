#!/usr/bin/env python3
"""Sign one ScholarHunt create_post/update_post payload for the private pull inbox.

Signing is RS256. The private key stays in a local mode-600 file; only the
public key (SCHOLARHUNT_INBOX_PUBLIC_KEY) is provisioned on the server.
The private key is never accepted as a command-line value and never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from pull_core import load_private_key, sign_envelope

DEFAULT_PRIVATE_KEY_FILE = os.path.expanduser(
    "~/workspace/.scholarhunt-pull/private-key.pem")


def read_private_key(path=None):
    path = (path or os.environ.get("SCHOLARHUNT_INBOX_PRIVATE_KEY_FILE", "").strip()
            or DEFAULT_PRIVATE_KEY_FILE)
    with open(path, "r", encoding="utf-8") as fh:
        return load_private_key(fh.read())


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("payload", help="JSON file containing create_post/update_post arguments")
    parser.add_argument("--action", choices=("create_post", "update_post", "send_sample_guide", "remove_sample_guide"), default="create_post")
    parser.add_argument("--out", required=True, help="where to write the signed envelope")
    parser.add_argument("--private-key-file",
                        help="RSA private key PEM (default: SCHOLARHUNT_INBOX_PRIVATE_KEY_FILE "
                             "or ~/workspace/.scholarhunt-pull/private-key.pem)")
    parser.add_argument("--ttl-hours", type=float, default=168,
                        help="envelope lifetime; use <=2 for jobs, default 168")
    args = parser.parse_args(argv)

    try:
        private_key = read_private_key(args.private_key_file)
    except (OSError, ValueError) as exc:
        parser.error(f"could not load private key: {exc}")
    with open(args.payload, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    envelope = sign_envelope(payload, private_key,
                             ttl_seconds=int(args.ttl_hours * 3600), action=args.action)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(envelope, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    print(json.dumps({"event_id": envelope["event_id"], "out": args.out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
