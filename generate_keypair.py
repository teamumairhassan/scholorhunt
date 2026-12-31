#!/usr/bin/env python3
"""Generate/rotate the ScholarHunt pull-inbox RSA keypair.

The private key is written mode-600 outside git and never printed. Only the
public key line for SCHOLARHUNT_INBOX_PUBLIC_KEY is printed.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

from pull_core import format_public_key, load_private_key
from sign_payload import DEFAULT_PRIVATE_KEY_FILE


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--private-key-file", default=DEFAULT_PRIVATE_KEY_FILE)
    parser.add_argument("--bits", type=int, default=3072)
    parser.add_argument("--force", action="store_true",
                        help="overwrite an existing private key (rotation)")
    args = parser.parse_args(argv)
    if args.bits < 2048:
        parser.error("--bits must be at least 2048")
    path = os.path.expanduser(args.private_key_file)
    if os.path.exists(path) and not args.force:
        # Still report the existing public key so provisioning can proceed.
        with open(path, "r", encoding="utf-8") as fh:
            private_key = load_private_key(fh.read())
        print("SCHOLARHUNT_INBOX_PUBLIC_KEY=" + format_public_key(private_key[:2]))
        return 0
    os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
    tmp_path = path + ".tmp"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA",
         "-pkeyopt", f"rsa_keygen_bits:{args.bits}", "-out", tmp_path],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)
    os.chmod(path, 0o600)
    with open(path, "r", encoding="utf-8") as fh:
        private_key = load_private_key(fh.read())
    print("SCHOLARHUNT_INBOX_PUBLIC_KEY=" + format_public_key(private_key[:2]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
