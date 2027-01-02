"""Source receipts. Compare live results before ranking, dedupe and cache fallback."""
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json

from . import db

TAIPEI = timezone(timedelta(hours=8))
TABLE = """CREATE TABLE IF NOT EXISTS collection_health (
    source TEXT PRIMARY KEY, checked TEXT NOT NULL, observed INTEGER,
    reference TEXT NOT NULL, ends TEXT NOT NULL, issue TEXT NOT NULL
)"""


def histogram(events):
    # Count a series once, through its last performance. Undated rows cannot
    # establish that an upcoming event disappeared.
    ends = Counter()
    for event in events:
        end = max((str(p.get("end_time") or p.get("start_time") or "")[:10]
                   for p in event.get("performances") or [] if isinstance(p, dict)), default="")
        try:
            ends[date.fromisoformat(end).isoformat()] += 1
        except ValueError:
            continue
    return dict(ends)


def remaining(ends, today):
    return sum(count for end, count in ends.items() if end >= today)


def observe(conn, source, events, now, *, seed=None):
    stamp = now.astimezone(TAIPEI).isoformat(timespec="seconds")
    conn.execute(TABLE)
    old = conn.execute("SELECT reference, ends FROM collection_health WHERE source=?", (source,)).fetchone()
    reference, ends = (old[0], json.loads(old[1])) if old else (seed or ("", {}))
    today = stamp[:10]
    if reference and now - datetime.fromisoformat(reference) > timedelta(days=7):
        reference, ends = "", {}
    expected = remaining(ends, today)
    issue = ""
    count = None
    if events is None:
        issue = "error"
    else:
        current = histogram(events)
        count = len(events)
        if expected and count == 0:
            issue = "empty"
        elif expected >= 10 and count * 2 < expected:
            issue = "drop"
        else:
            reference, ends = stamp, current
    conn.execute("INSERT OR REPLACE INTO collection_health VALUES (?,?,?,?,?,?)",
                 (source, stamp, count, reference, json.dumps(ends), issue))


def clear_error(name):
    with db.connect() as conn:
        conn.execute(TABLE)
        conn.execute("DELETE FROM collection_health WHERE source=?", (name,))


def report(now=None):
    now = (now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    rows = []
    with db.connect() as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='collection_health'").fetchone():
            rows = conn.execute("SELECT * FROM collection_health ORDER BY source").fetchall()
    checks, warnings = [], []
    for row in rows:
        expected = remaining(json.loads(row["ends"]), now.date().isoformat())
        issue = row["issue"]
        if now - datetime.fromisoformat(row["checked"]) > timedelta(hours=36):
            issue = "stale"
        elif ((issue == "empty" and not expected) or
              (issue == "drop" and (expected < 10 or row["observed"] * 2 >= expected))):
            issue = ""
        check = {"source": row["source"], "checkedAt": row["checked"], "referenceAt": row["reference"],
                 "count": row["observed"], "expected": expected, "state": issue or "ok"}
        checks.append(check)
        if issue:
            warnings.append({"source": row["source"], "kind": issue,
                             "count": row["observed"], "expected": expected})
    if not rows:
        warnings.append({"source": "pipeline", "kind": "uninitialized"})
    return {"version": 1, "checked": len(checks), "checks": checks, "warnings": warnings}
