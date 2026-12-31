#!/usr/bin/env python3
"""ScholarHunt signed pull-inbox worker.

Run from cPanel cron. The server makes only outbound calls to GitHub (HTTPS
API with a token, or git over SSH with a deploy key when
SCHOLARHUNT_INBOX_GIT_SSH_KEY is set, so provisioning needs no secret paste),
verifies RS256-signed envelopes from the private scholarhunt-inbox repo, then
calls the existing local connector create_post/update_post functions. No
inbound automation request to /mcp is needed for routine publishing.
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import json
import os
import shlex
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# Must be set before importing app: cron must not start a second scheduler.
os.environ.setdefault("RUN_SCHEDULER", "0")
os.environ.setdefault("PUBLIC_URL", "https://scholarhunt.site")

from pull_core import (  # noqa: E402
    ImportRejected,
    Importer,
    ValidationError,
    finalize_status,
    parse_public_key,
    verify_envelope,
)


def load_env_file(path):
    """Load KEY=VALUE lines without executing shell code."""
    if not path:
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


class GitHubInbox:
    """Minimal private-repo client using only the standard library."""

    def __init__(self, owner, repo, token, branch="main", transport=None):
        self.owner = owner
        self.repo = repo
        self.token = token
        self.branch = branch
        self.transport = transport or self._urllib_transport

    def _urllib_transport(self, method, url, headers, body):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def _request(self, method, path, body=None, accept="application/vnd.github+json"):
        url = "https://api.github.com" + path
        headers = {
            "Accept": accept,
            "Authorization": "Bearer " + self.token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ScholarHunt-Pull-Inbox/1.0",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        status, raw = self.transport(method, url, headers, body)
        if status >= 400:
            raise RuntimeError(f"GitHub API {method} {path} failed with HTTP {status}")
        return raw

    def _contents_path(self, path):
        quoted = urllib.parse.quote(path, safe="/")
        return f"/repos/{self.owner}/{self.repo}/contents/{quoted}"

    def list_envelopes(self, directory="inbox", limit=20):
        path = self._contents_path(directory) + "?" + urllib.parse.urlencode({"ref": self.branch})
        try:
            raw_entries = self._request("GET", path)
        except RuntimeError as exc:
            if "HTTP 404" in str(exc):
                return []  # empty/new private repo or inbox folder not created yet
            raise
        entries = json.loads(raw_entries.decode("utf-8"))
        if not isinstance(entries, list):
            raise RuntimeError("GitHub inbox path is not a directory")
        files = [e for e in entries if e.get("type") == "file" and str(e.get("name", "")).endswith(".json")]
        files.sort(key=lambda e: e["name"])
        out = []
        for entry in files[:limit]:
            if int(entry.get("size") or 0) > 1_000_000:
                raise ValidationError(f"{entry['name']} is larger than 1 MB")
            raw = self._request(
                "GET",
                self._contents_path(entry["path"]) + "?" + urllib.parse.urlencode({"ref": self.branch}),
                accept="application/vnd.github.raw+json",
            )
            out.append((entry["name"], raw))
        return out

    def write_status(self, status, path="status/latest.json"):
        content = json.dumps(status, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        sha = None
        try:
            current = json.loads(self._request(
                "GET",
                self._contents_path(path) + "?" + urllib.parse.urlencode({"ref": self.branch}),
            ).decode("utf-8"))
            sha = current.get("sha")
        except RuntimeError as exc:
            if "HTTP 404" not in str(exc):
                raise
        body = {
            "message": "Update ScholarHunt pull-inbox status",
            "content": base64.b64encode(content).decode("ascii"),
            "branch": self.branch,
        }
        if sha:
            body["sha"] = sha
        self._request("PUT", self._contents_path(path), body=body)


class GitSshInbox:
    """Private-repo client using git over SSH with a deploy key.

    Same interface as GitHubInbox: list_envelopes() -> [(name, raw_bytes)],
    write_status(status). The private key stays in a file on the server; only
    its path is configured, so provisioning never pastes a secret. The key
    contents are never read or logged here.
    """

    def __init__(self, owner, repo, branch="main", ssh_key=None, git_dir=None,
                 git_url=None):
        self.owner = owner
        self.repo = repo
        self.branch = branch
        self.ssh_key = os.path.expanduser(ssh_key) if ssh_key else None
        self.git_url = git_url or f"git@github.com:{owner}/{repo}.git"
        self.git_dir = os.path.expanduser(
            git_dir or os.path.join(os.path.expanduser("~"), ".scholarhunt-inbox-git"))

    def _env(self):
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        if self.ssh_key:
            env["GIT_SSH_COMMAND"] = (
                "ssh -i " + shlex.quote(self.ssh_key)
                + " -o IdentitiesOnly=yes"
                + " -o StrictHostKeyChecking=accept-new"
                + " -o BatchMode=yes")
        return env

    def _git(self, args, check=True, cwd=None):
        proc = subprocess.run(
            ["git"] + args, cwd=cwd or self.git_dir, env=self._env(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        if check and proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", "replace").strip()[-500:]
            raise RuntimeError(f"git {' '.join(args[:2])} failed: {detail}")
        return proc

    def _ref_exists(self, ref):
        return self._git(["rev-parse", "--verify", "-q", ref],
                         check=False).returncode == 0

    def _sync(self):
        """Clone if needed, then fast-forward/rebase onto the remote branch.

        Handles a brand-new empty repo (no commits, no main branch yet) by
        pointing HEAD at the unborn target branch; the first write_status()
        then creates the initial commit and pushes it.
        """
        if not os.path.isdir(os.path.join(self.git_dir, ".git")):
            if os.path.isdir(self.git_dir) and os.listdir(self.git_dir):
                raise RuntimeError(
                    f"{self.git_dir} exists and is not a git checkout; "
                    "set SCHOLARHUNT_INBOX_GIT_DIR to an empty/new path")
            parent = os.path.dirname(os.path.abspath(self.git_dir))
            os.makedirs(parent, exist_ok=True)
            self._git(["clone", self.git_url, self.git_dir], cwd=parent)
        else:
            remotes = self._git(["remote"]).stdout.decode().split()
            if "origin" in remotes:
                self._git(["remote", "set-url", "origin", self.git_url])
            else:
                self._git(["remote", "add", "origin", self.git_url])
            self._git(["fetch", "origin"])

        self._git(["config", "user.name", "ScholarHunt Pull Inbox"])
        self._git(["config", "user.email", "scholarhunt-pull@localhost"])

        remote_ref = f"refs/remotes/origin/{self.branch}"
        local_ref = f"refs/heads/{self.branch}"
        if self._ref_exists(remote_ref):
            if self._ref_exists(local_ref):
                self._git(["checkout", self.branch])
                self._git(["pull", "--rebase", "origin", self.branch])
            else:
                self._git(["checkout", "-b", self.branch, f"origin/{self.branch}"])
        elif self._ref_exists(local_ref):
            # Local commits not yet pushed (e.g. an earlier push failed).
            self._git(["checkout", self.branch])
        elif self._ref_exists("HEAD"):
            self._git(["checkout", "-B", self.branch, "HEAD"])
        else:
            # Empty repo: no commits anywhere. Aim HEAD at the target branch.
            self._git(["symbolic-ref", "HEAD", local_ref])

    def list_envelopes(self, directory="inbox", limit=20):
        self._sync()
        folder = os.path.join(self.git_dir, directory)
        if not os.path.isdir(folder):
            return []
        names = sorted(n for n in os.listdir(folder)
                       if n.endswith(".json")
                       and os.path.isfile(os.path.join(folder, n)))
        out = []
        for name in names[:limit]:
            path = os.path.join(folder, name)
            if os.path.getsize(path) > 1_000_000:
                raise ValidationError(f"{name} is larger than 1 MB")
            with open(path, "rb") as fh:
                out.append((name, fh.read()))
        return out

    def write_status(self, status, path="status/latest.json"):
        content = json.dumps(status, ensure_ascii=False, indent=2,
                             sort_keys=True).encode("utf-8")
        self._sync()
        target = os.path.join(self.git_dir, path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as fh:
            fh.write(content)
        self._git(["add", "--", path])
        staged = self._git(["diff", "--cached", "--quiet", "--", path],
                           check=False).returncode != 0
        if staged:
            self._git(["commit", "-m", "Update ScholarHunt pull-inbox status",
                       "--", path])
        elif not self._ref_exists("HEAD"):
            return  # nothing to commit and no history yet; cannot push
        push = self._git(["push", "origin", self.branch], check=False)
        if push.returncode != 0:
            # Someone pushed meanwhile: rebase once and retry.
            self._git(["pull", "--rebase", "origin", self.branch])
            self._git(["push", "origin", self.branch])


def _now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class AppEventStore:
    """inbox_events in the live ScholarHunt DB (SQLite or Postgres wrapper)."""

    def __init__(self, app_module):
        self.A = app_module

    def _con(self):
        return self.A.connect()

    @staticmethod
    def _dict(row):
        return dict(row) if row else None

    def get(self, event_id):
        con = self._con()
        try:
            return self._dict(con.execute(
                "SELECT * FROM inbox_events WHERE event_id=?", (event_id,)).fetchone())
        finally:
            con.close()

    def claim(self, envelope):
        event_id = envelope["event_id"]
        payload = envelope["payload"]
        now = _now_iso()
        con = self._con()
        try:
            cur = con.execute(
                """
                INSERT INTO inbox_events(
                  event_id, payload_sha256, title, official_url, apply_url,
                  status, attempts, created_at, updated_at)
                VALUES(?,?,?,?,?,'processing',1,?,?)
                ON CONFLICT(event_id) DO NOTHING
                """,
                (event_id, envelope["payload_sha256"], payload.get("title", ""),
                 payload.get("official_url", ""), payload.get("apply_url", ""), now, now),
            )
            con.commit()
            inserted = cur.rowcount == 1
        finally:
            con.close()
        if inserted:
            return "new", self.get(event_id)

        row = self.get(event_id)
        if row["payload_sha256"] != envelope["payload_sha256"]:
            raise ValidationError("event_id was already used with a different payload")
        if row["status"] == "pending_retry":
            con = self._con()
            try:
                cur = con.execute(
                    "UPDATE inbox_events SET status='processing', attempts=attempts+1, updated_at=? "
                    "WHERE event_id=? AND status='pending_retry'",
                    (now, event_id),
                )
                con.commit()
                claimed = cur.rowcount == 1
            finally:
                con.close()
            if claimed:
                return "retry", self.get(event_id)
            row = self.get(event_id)
        return row["status"], row

    def complete(self, event_id, post_id, result, recovered=False):
        status = "completed_recovered" if recovered else "completed"
        con = self._con()
        try:
            con.execute(
                "UPDATE inbox_events SET status=?, post_id=?, result_json=?, error='', updated_at=? WHERE event_id=?",
                (status, post_id, json.dumps(result, ensure_ascii=False), _now_iso(), event_id),
            )
            con.commit()
        finally:
            con.close()
        return self.get(event_id)

    def fail(self, event_id, error, retryable=False):
        status = "pending_retry" if retryable else "failed"
        con = self._con()
        try:
            con.execute(
                "UPDATE inbox_events SET status=?, error=?, updated_at=? WHERE event_id=?",
                (status, str(error)[:1000], _now_iso(), event_id),
            )
            con.commit()
        finally:
            con.close()
        return self.get(event_id)

    def recent(self, limit=50):
        con = self._con()
        try:
            rows = con.execute(
                "SELECT * FROM inbox_events ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            con.close()


def build_status(app_module, store):
    con = app_module.connect()
    try:
        sample_sql = app_module.SAMPLE_SQL
        posts = [dict(r) for r in con.execute(
            "SELECT id,title,category,status,created_at,published_at,updated_at,official_url,apply_url,slug,audience "
            f"FROM posts WHERE NOT ({sample_sql}) ORDER BY id DESC LIMIT 1000",
            app_module.SAMPLE_SLUGS).fetchall()]
        queued = [dict(r) for r in con.execute(
            "SELECT id,title,category,status,position,slug,audience FROM posts "
            f"WHERE status='queued' AND NOT ({sample_sql}) ORDER BY position IS NULL, position, id",
            app_module.SAMPLE_SLUGS).fetchall()]
    finally:
        con.close()
    return {
        "generated_at": _now_iso(),
        "posts": posts,
        "queued": queued,
        "events": store.recent(50),
    }


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", help="private KEY=VALUE file, e.g. ~/.scholarhunt-pull.env")
    parser.add_argument("--github-owner")
    parser.add_argument("--github-repo")
    parser.add_argument("--github-branch", default="main")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--force-status", action="store_true",
                        help="write status snapshot even when no envelope arrived")
    parser.add_argument("--verify-only", action="store_true",
                        help="verify envelopes without importing or writing status")
    args = parser.parse_args(argv)

    load_env_file(args.env_file)
    os.environ.setdefault("RUN_SCHEDULER", "0")
    os.environ.setdefault("PUBLIC_URL", "https://scholarhunt.site")
    public_key = os.environ.get("SCHOLARHUNT_INBOX_PUBLIC_KEY", "").strip()
    try:
        public_key = parse_public_key(public_key)
    except ValidationError as exc:
        parser.error(f"SCHOLARHUNT_INBOX_PUBLIC_KEY is invalid: {exc}")
    owner = args.github_owner or os.environ.get("SCHOLARHUNT_INBOX_GITHUB_OWNER", "").strip()
    repo = args.github_repo or os.environ.get("SCHOLARHUNT_INBOX_GITHUB_REPO", "").strip()
    token = os.environ.get("SCHOLARHUNT_INBOX_GITHUB_TOKEN", "").strip()
    ssh_key = os.environ.get("SCHOLARHUNT_INBOX_GIT_SSH_KEY", "").strip()
    git_dir = os.environ.get("SCHOLARHUNT_INBOX_GIT_DIR", "").strip()
    git_url = os.environ.get("SCHOLARHUNT_INBOX_GIT_URL", "").strip()
    if not owner or not repo:
        parser.error("GitHub owner/repo missing (args or SCHOLARHUNT_INBOX_GITHUB_OWNER/REPO)")
    if not token and not ssh_key and not git_url:
        parser.error("Set SCHOLARHUNT_INBOX_GITHUB_TOKEN (API transport) or "
                     "SCHOLARHUNT_INBOX_GIT_SSH_KEY (git-over-SSH deploy key)")

    lock_path = os.environ.get(
        "SCHOLARHUNT_PULL_LOCK",
        os.path.join(os.path.expanduser("~"), ".scholarhunt-pull.lock"))
    lock_fh = open(lock_path, "a+")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({"status": "already_running"}))
        return 0

    if ssh_key or git_url:
        # Deploy-key transport wins when configured; token may be absent.
        github = GitSshInbox(owner, repo, branch=args.github_branch,
                             ssh_key=ssh_key or None,
                             git_dir=git_dir or None,
                             git_url=git_url or None)
    else:
        github = GitHubInbox(owner, repo, token, branch=args.github_branch)
    items = github.list_envelopes(limit=args.limit)

    if args.verify_only:
        results = []
        for name, raw in items:
            try:
                envelope = verify_envelope(json.loads(raw.decode("utf-8")), public_key, raw_size=len(raw))
                results.append({"file": name, "event_id": envelope["event_id"],
                                "action": envelope["action"], "status": "verified_only"})
            except Exception as exc:
                results.append({"file": name, "status": "rejected", "error": str(exc)})
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0

    # Import only after env/lock: app import initialises DB/migrations.
    import app as A
    import connector

    store = AppEventStore(A)

    def execute(action, payload):
        with A.app.app_context():
            result, is_error = connector.call_tool(action, payload)
        if is_error:
            raise ImportRejected(result.get("error", f"{action} rejected the payload"))
        return result

    def find_existing(payload):
        con = A.connect()
        try:
            row = con.execute(
                "SELECT id,title,status,slug FROM posts WHERE title=? AND official_url=? AND apply_url=? "
                "ORDER BY id DESC LIMIT 1",
                (payload.get("title", ""), payload.get("official_url", ""), payload.get("apply_url", "")),
            ).fetchone()
            return dict(row) if row else None
        finally:
            con.close()

    importer = Importer(store, None, find_existing_fn=find_existing, execute_fn=execute)
    results = []
    for name, raw in items:
        try:
            result = importer.process(json.loads(raw.decode("utf-8")), public_key, raw_size=len(raw))
            results.append({"file": name, **result})
        except Exception as exc:
            results.append({"file": name, "status": "rejected", "error": str(exc)})

    # Status after every batch and at least hourly on empty runs, without a
    # status commit every 5 minutes.
    state_path = os.environ.get(
        "SCHOLARHUNT_PULL_STATE",
        os.path.join(os.path.expanduser("~"), ".scholarhunt-pull-status-state"))
    status_due = bool(results or args.force_status)
    if not status_due:
        try:
            status_due = (datetime.now(timezone.utc).timestamp() - os.path.getmtime(state_path)) > 50 * 60
        except OSError:
            status_due = True
    if status_due:
        github.write_status(finalize_status(build_status(A, store)))
        with open(state_path, "w", encoding="utf-8") as fh:
            fh.write(_now_iso() + "\n")

    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
