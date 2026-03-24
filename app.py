
import os
import sqlite3
import json
import calendar
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from collections import defaultdict
from flask import Flask, render_template, request, Response

app = Flask(__name__)

DB_FILE = "/data/stats.db"
LOCAL_TZ = ZoneInfo("America/New_York")

# RIT semester definitions: (month_start, day_start, month_end, day_end)
SEMESTER_DEFS = {
    "spring": (1, 13, 5, 11),
    "summer": (5, 13, 8, 23),
    "fall":   (8, 26, 12, 21),
}
SEMESTER_ORDER = ["spring", "summer", "fall"]
SEMESTER_NAMES = {"spring": "Spring", "summer": "Summer", "fall": "Fall"}


def json_response(data, status=200):
    return Response(json.dumps(data, ensure_ascii=False), status=status, mimetype="application/json")


def get_db():
    db = sqlite3.connect(DB_FILE)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=5000")
    db.row_factory = sqlite3.Row
    return db


def semester_bounds(year, season):
    d = SEMESTER_DEFS[season]
    return (
        datetime(year, d[0], d[1], tzinfo=LOCAL_TZ),
        datetime(year, d[2], d[3], 23, 59, 59, tzinfo=LOCAL_TZ),
    )


def current_semester():
    now = datetime.now(LOCAL_TZ)
    m = now.month
    if 1 <= m <= 5:
        return now.year, "spring"
    elif 6 <= m <= 8:
        return now.year, "summer"
    else:
        return now.year, "fall"


def shift_semester(year, season, offset):
    idx = SEMESTER_ORDER.index(season) + offset
    year += idx // 3
    idx = idx % 3
    return year, SEMESTER_ORDER[idx]


def get_time_bounds(period, offset=0):
    now = datetime.now(LOCAL_TZ)

    if period == "today":
        day = now + timedelta(days=offset)
        start = day.replace(hour=0, minute=0, second=0, microsecond=0)
        end = day.replace(hour=23, minute=59, second=59, microsecond=0)
        if offset == 0:
            label = "Today"
        elif offset == -1:
            label = "Yesterday"
        else:
            label = day.strftime("%a, %b %-d")
        return start, end, label

    elif period == "week":
        base = now + timedelta(weeks=offset)
        mon = (base - timedelta(days=base.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        sun = mon + timedelta(days=6, hours=23, minutes=59, seconds=59)
        if offset == 0:
            label = "This Week"
        elif offset == -1:
            label = "Last Week"
        else:
            label = "Week of " + mon.strftime("%b %-d")
        return mon, sun, label

    elif period == "month":
        m = now.month + offset
        y = now.year
        while m < 1:
            m += 12; y -= 1
        while m > 12:
            m -= 12; y += 1
        start = datetime(y, m, 1, tzinfo=LOCAL_TZ)
        last_day = calendar.monthrange(y, m)[1]
        end = datetime(y, m, last_day, 23, 59, 59, tzinfo=LOCAL_TZ)
        if offset == 0:
            label = "This Month"
        else:
            label = start.strftime("%B %Y")
        return start, end, label

    elif period == "semester":
        cy, cs = current_semester()
        ty, ts = shift_semester(cy, cs, offset)
        start, end = semester_bounds(ty, ts)
        if offset == 0:
            label = "This Semester (" + SEMESTER_NAMES[ts] + " " + str(ty) + ")"
        else:
            label = SEMESTER_NAMES[ts] + " " + str(ty)
        return start, end, label

    elif period == "year":
        y = now.year + offset
        start = datetime(y, 1, 1, tzinfo=LOCAL_TZ)
        end = datetime(y, 12, 31, 23, 59, 59, tzinfo=LOCAL_TZ)
        if offset == 0:
            label = "This Year"
        else:
            label = str(y)
        return start, end, label

    else:
        return None, None, "All Time"


def get_previous_bounds(period, offset=0):
    start, end, _ = get_time_bounds(period, offset - 1)
    return start, end


def parse_ts(raw):
    ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(LOCAL_TZ)


def pick_granularity(span_seconds):
    hours = span_seconds / 3600
    days = hours / 24
    weeks = days / 7
    months = days / 30
    if hours <= 2:      return "15min"
    elif hours <= 5:    return "30min"
    elif hours <= 12:   return "1hr"
    elif days <= 2:     return "2hr"
    elif days <= 5:     return "4hr"
    elif weeks <= 3:    return "daily"
    elif weeks <= 8:    return "weekly"
    elif months <= 4:   return "biweekly"
    else:               return "monthly"


GRAN_STEPS = {
    "15min": timedelta(minutes=15), "30min": timedelta(minutes=30),
    "1hr": timedelta(hours=1), "2hr": timedelta(hours=2),
    "4hr": timedelta(hours=4), "daily": timedelta(days=1),
    "weekly": timedelta(weeks=1), "biweekly": timedelta(weeks=2),
}
GRAN_LABELS = {
    "15min": "15-min", "30min": "30-min", "1hr": "Hourly",
    "2hr": "2-Hour", "4hr": "4-Hour", "daily": "Daily",
    "weekly": "Weekly", "biweekly": "Bi-weekly", "monthly": "Monthly",
}


def bucket_snap(dt, gran):
    if gran == "15min":
        return dt.replace(minute=(dt.minute // 15) * 15, second=0, microsecond=0)
    elif gran == "30min":
        return dt.replace(minute=(dt.minute // 30) * 30, second=0, microsecond=0)
    elif gran == "1hr":
        return dt.replace(minute=0, second=0, microsecond=0)
    elif gran == "2hr":
        return dt.replace(hour=(dt.hour // 2) * 2, minute=0, second=0, microsecond=0)
    elif gran == "4hr":
        return dt.replace(hour=(dt.hour // 4) * 4, minute=0, second=0, microsecond=0)
    elif gran == "daily":
        return dt.replace(hour=0, minute=0, second=0, microsecond=0)
    elif gran in ("weekly", "biweekly"):
        start = dt - timedelta(days=dt.weekday())
        return start.replace(hour=0, minute=0, second=0, microsecond=0)
    elif gran == "monthly":
        return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return dt


def bucket_label(dt, gran):
    if gran in ("15min", "30min"):
        return dt.strftime("%I:%M %p")
    elif gran in ("1hr", "2hr", "4hr"):
        return dt.strftime("%I %p")
    elif gran == "daily":
        return dt.strftime("%a %m/%d")
    elif gran in ("weekly", "biweekly"):
        return "Wk " + dt.strftime("%m/%d")
    elif gran == "monthly":
        return dt.strftime("%b %Y")
    return dt.strftime("%m/%d")


def generate_buckets(range_start, range_end, gran):
    buckets = []
    seen = set()
    if gran == "monthly":
        current = bucket_snap(range_start, gran)
        while current <= range_end:
            key = bucket_label(current, gran)
            if key not in seen:
                buckets.append(key)
                seen.add(key)
            if current.month == 12:
                current = current.replace(year=current.year + 1, month=1)
            else:
                current = current.replace(month=current.month + 1)
        return buckets
    step = GRAN_STEPS.get(gran, timedelta(days=1))
    current = bucket_snap(range_start, gran)
    while current <= range_end:
        key = bucket_label(current, gran)
        if key not in seen:
            buckets.append(key)
            seen.add(key)
        current += step
    return buckets


def query_history(db, start, end, types, username=None):
    sql = "SELECT username, type, timestamp, channel, ticket, ticket_url, slack_ts FROM history WHERE 1=1"
    params = []

    if start:
        sql += " AND timestamp >= ?"
        params.append(start.astimezone(timezone.utc).isoformat())
    if end:
        sql += " AND timestamp <= ?"
        params.append(end.astimezone(timezone.utc).isoformat())
    if types:
        placeholders = ",".join("?" for _ in types)
        sql += f" AND type IN ({placeholders})"
        params.extend(types)
    if username:
        sql += " AND username = ?"
        params.append(username)

    sql += " ORDER BY timestamp"

    results = []
    for row in db.execute(sql, params):
        entry = dict(row)
        try:
            ts = parse_ts(entry["timestamp"])
        except Exception:
            continue
        results.append((ts, entry))
    return results


@app.route("/")
def index():
    return render_template("index.html")


@app.after_request
def no_cache(response):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@app.route("/api/stats")
def stats():
    db = get_db()
    period = request.args.get("period", "all")
    offset = int(request.args.get("offset", 0))
    types = request.args.getlist("types")
    start, end, period_label = get_time_bounds(period, offset)

    filtered = query_history(db, start, end, types)

    user_counts = {}
    user_last_active = {}
    user_tasks = defaultdict(set)
    total_tasks = set()
    hourly = defaultdict(lambda: defaultdict(int))
    hourly_techs = {}

    for ts, entry in filtered:
        u = entry["username"]
        user_counts[u] = user_counts.get(u, 0) + 1
        iso = ts.isoformat()
        if u not in user_last_active or iso > user_last_active[u]:
            user_last_active[u] = iso
        ticket = entry.get("ticket")
        if ticket:
            user_tasks[u].add(ticket)
            total_tasks.add(ticket)
        hourly[ts.hour][entry.get("type", "unknown")] += 1
        hour_key = str(ts.hour)
        if hour_key not in hourly_techs:
            hourly_techs[hour_key] = {}
        hourly_techs[hour_key][u] = hourly_techs[hour_key].get(u, 0) + 1

    sorted_users = sorted(user_counts.items(), key=lambda x: x[1], reverse=True)

    type_breakdown = {}
    for _, entry in filtered:
        u = entry["username"]
        t = entry.get("type", "unknown")
        if u not in type_breakdown:
            type_breakdown[u] = {}
        type_breakdown[u][t] = type_breakdown[u].get(t, 0) + 1

    type_totals = {}
    for _, entry in filtered:
        t = entry.get("type", "unknown")
        type_totals[t] = type_totals.get(t, 0) + 1

    prev_start, prev_end = get_previous_bounds(period, offset)
    prev_total = 0
    prev_type_totals = {}
    prev_tech_count = 0
    prev_task_count = 0
    if prev_start is not None:
        pf = query_history(db, prev_start, prev_end, types)
        prev_total = len(pf)
        prev_users = set()
        prev_tasks = set()
        for _, entry in pf:
            t = entry.get("type", "unknown")
            prev_type_totals[t] = prev_type_totals.get(t, 0) + 1
            prev_users.add(entry["username"])
            ticket = entry.get("ticket")
            if ticket:
                prev_tasks.add(ticket)
        prev_tech_count = len(prev_users)
        prev_task_count = len(prev_tasks)

    row = db.execute("SELECT timestamp FROM history ORDER BY timestamp DESC LIMIT 1").fetchone()
    last_updated = row["timestamp"] if row else None

    user_task_counts = {u: len(tix) for u, tix in user_tasks.items()}

    hourly_dist = {}
    for h in range(24):
        hourly_dist[str(h)] = dict(hourly[h]) if h in hourly else {}

    db.close()

    return json_response({
        "sorted_users": [[u, c] for u, c in sorted_users],
        "total": sum(user_counts.values()),
        "type_totals": type_totals,
        "type_breakdown": type_breakdown,
        "user_last_active": user_last_active,
        "user_task_counts": user_task_counts,
        "total_tasks": len(total_tasks),
        "last_updated": last_updated,
        "period": period,
        "period_label": period_label,
        "offset": offset,
        "prev_total": prev_total,
        "prev_type_totals": prev_type_totals,
        "prev_tech_count": prev_tech_count,
        "prev_task_count": prev_task_count,
        "hourly": hourly_dist,
        "hourly_techs": hourly_techs,
    })


@app.route("/api/tech/<username>")
def tech_detail(username):
    db = get_db()
    period = request.args.get("period", "all")
    offset = int(request.args.get("offset", 0))
    types = request.args.getlist("types")
    start, end, _ = get_time_bounds(period, offset)

    filtered = query_history(db, start, end, types, username=username)
    db.close()

    entries = []
    tasks = defaultdict(list)
    task_urls = {}

    for ts, entry in filtered:
        etype = entry.get("type", "unknown")
        entries.append((ts, etype))
        ticket = entry.get("ticket")
        if ticket:
            tasks[ticket].append({"type": etype, "timestamp": ts.isoformat()})
            if ticket not in task_urls and entry.get("ticket_url"):
                task_urls[ticket] = entry["ticket_url"]

    if not entries:
        return json_response({
            "username": username, "period": period,
            "granularity": "daily", "granularity_label": "Daily",
            "labels": [], "series": {}, "totals": {},
            "task_count": 0, "tasks": {},
        })

    earliest = min(e[0] for e in entries)
    latest = max(e[0] for e in entries)
    span = max((latest - earliest).total_seconds(), 60)
    gran = pick_granularity(span)

    pad = GRAN_STEPS.get(gran, timedelta(days=1))
    range_start = bucket_snap(earliest, gran) - pad
    range_end = bucket_snap(latest, gran) + pad
    if start and range_start < start:
        range_start = start
    now = datetime.now(LOCAL_TZ)
    if range_end > now:
        range_end = now

    bucket_order = generate_buckets(range_start, range_end, gran)

    series = defaultdict(lambda: defaultdict(int))
    total_by_type = defaultdict(int)
    for ts, etype in entries:
        snapped = bucket_snap(ts, gran)
        label = bucket_label(snapped, gran)
        series[etype][label] += 1
        total_by_type[etype] += 1

    for type_data in series.values():
        for b in type_data:
            if b not in bucket_order:
                bucket_order.append(b)

    while len(bucket_order) > 1:
        last = bucket_order[-1]
        all_zero = all(buckets.get(last, 0) == 0 for buckets in series.values())
        if not all_zero:
            break
        bucket_order.pop()
    if bucket_order:
        full_buckets = generate_buckets(range_start, range_end + pad, gran)
        last_label = bucket_order[-1]
        found = False
        for b in full_buckets:
            if found:
                bucket_order.append(b)
                break
            if b == last_label:
                found = True

    result = {}
    for etype, buckets in series.items():
        result[etype] = [buckets.get(b, 0) for b in bucket_order]

    task_summary = {}
    for tid, updates in tasks.items():
        type_counts = defaultdict(int)
        for u in updates:
            type_counts[u["type"]] += 1
        task_summary[tid] = {"updates": len(updates), "types": dict(type_counts)}
        if tid in task_urls:
            task_summary[tid]["url"] = task_urls[tid]
    task_summary = dict(sorted(task_summary.items(), key=lambda x: x[1]["updates"], reverse=True))

    return json_response({
        "username": username, "period": period,
        "granularity": gran,
        "granularity_label": GRAN_LABELS.get(gran, gran),
        "labels": bucket_order,
        "series": result,
        "totals": dict(total_by_type),
        "task_count": len(tasks),
        "tasks": task_summary,
    })


@app.route("/api/reset", methods=["POST"])
def reset():
    db = get_db()
    db.execute("DELETE FROM history")
    db.commit()
    db.close()
    return json_response({"ok": True})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
