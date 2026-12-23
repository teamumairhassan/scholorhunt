"""Adaptive sending: an hourly ceiling, a daily limit that follows the results, and the day-by-day report."""
from datetime import datetime, timedelta, timezone

START, CEILING, FLOOR = 30, 400, 10   # mails a day
HEALTHY, DANGER = 0.02, 0.05          # share of bounces or unsubscribes


def val(camp, key, default=0):
    try:
        return camp[key]
    except (KeyError, IndexError):
        return default


def hour_wait(con, cap, now):
    """When the next mail may go out if the hourly ceiling (all campaigns together) is reached, else None."""
    if not cap:
        return None
    since = (now - timedelta(hours=1)).isoformat()
    rows = con.execute("SELECT sent_at FROM email_recipients WHERE sent_at>? ORDER BY sent_at", (since,)).fetchall()
    if len(rows) < cap:
        return None
    return datetime.fromisoformat(rows[len(rows) - cap]["sent_at"]) + timedelta(hours=1, seconds=30)


def decide(limit, sent, bounced, unsubscribed, trouble):
    """(new daily limit, reason) from what happened on the last sending day."""
    if trouble:
        return limit, "held after a warning"
    if not sent:
        return limit, "nothing was sent, limit unchanged"
    b, u = bounced / sent, unsubscribed / sent
    facts = f"bounces {b:.0%}, unsubscribes {u:.0%}"
    if (b > DANGER and bounced >= 3) or (u > DANGER and unsubscribed >= 3):
        return max(FLOOR, limit // 2), f"halved: {facts}"
    if b >= HEALTHY or u >= HEALTHY:
        return limit, f"held: {facts}"
    if sent < limit // 2:
        return limit, f"held: only {sent} sent"
    return min(CEILING, round(limit * 1.5)), f"raised: {facts}"


def add_log(camp, day, limit, reason):
    lines = [ln for ln in val(camp, "pace_log", "").split("\n") if ln]
    return "\n".join((lines + [f"{day}: {limit} a day ({reason})"])[-30:])


def day_stats(con, cid, start_iso, end_iso):
    where = "campaign_id=? AND sent_at>=? AND sent_at<?"
    args = (cid, start_iso, end_iso)
    r = con.execute(f"SELECT COUNT(*) AS n, SUM(CASE WHEN status='bounced' THEN 1 ELSE 0 END) AS b FROM email_recipients WHERE {where}", args).fetchone()
    u = con.execute(f"SELECT COUNT(*) AS n FROM email_recipients WHERE {where} AND email IN "
                    "(SELECT email FROM email_unsubscribed WHERE source='unsubscribed')", args).fetchone()["n"]
    return r["n"], r["b"] or 0, u


def report(con, cid, tz):
    """[{day, sent, opened, clicked, subscribed, unsubscribed, bounced, failed}], newest first, in the campaign's time zone."""
    unsub = {r["email"]: r["created_at"] for r in con.execute("SELECT email, created_at FROM email_unsubscribed WHERE source='unsubscribed'").fetchall()}
    keys = ("sent", "opened", "clicked", "subscribed", "unsubscribed", "bounced", "failed")
    days = {}

    def add(iso, key):
        if iso:
            d = datetime.fromisoformat(iso).astimezone(tz).date().isoformat()
            days.setdefault(d, dict.fromkeys(keys, 0))[key] += 1

    for r in con.execute("SELECT * FROM email_recipients WHERE campaign_id=?", (cid,)).fetchall():
        add(r["sent_at"], "sent")
        add(r["opened_at"], "opened")
        add(r["clicked_at"], "clicked")
        add(r["subscribed_at"], "subscribed")
        if r["sent_at"] and r["email"] in unsub:
            add(unsub[r["email"]], "unsubscribed")
        if r["status"] in ("bounced", "failed"):
            add(r["updated_at"], r["status"])
    return [dict(day=d, **days[d]) for d in sorted(days, reverse=True)]
