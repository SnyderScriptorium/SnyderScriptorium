from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo
import json
import math
import threading
import time
import re

from flask import jsonify, render_template, request
from analytics_common import traffic_source_label, is_site_file
from database import get_db, using_postgres
from app import admin_required

EASTERN = ZoneInfo("America/New_York")

LABELS = {
    "/": "Home",
    "/about": "About",
    "/blog": "Blog",
    "/index": "Home",
    "/home": "Home",
    "/blog/journalism": "Journalism",
    "/services": "Writing Services",
    "/scriptsmith-beta": "ScriptSmith Beta Sign-up",
    "/scriptsmith-privacy": "ScriptSmith Privacy Policy",
    "/scriptsmith-terms": "ScriptSmith Terms",
    "/scriptsmith-confirmed": "ScriptSmith Email Confirmed",
    "/scriptsmith-reset-password": "ScriptSmith Password Reset",
    "/find-us": "Find Us",
    "/search": "Search",
    "/blog/bookcurations": "Book Curations",
    "/blog/bookreviews": "Book Reviews",
    "/blog/curiosity_cabinet": "Curiosity Cabinet",
    "/blog/astrology": "Astrology",
    "/kwsnyderwriting": "K. W. Snyder Writing",
    "/kwsnyderwriting/membership": "K. W. Snyder Writing Membership",
    "/contact": "Contact",
    "/store": "The Scriptorium Book Store",
    "/merch": "Scriptorium Merch Shop",
    "/membership-terms": "Membership Terms",
}

CATEGORIES = {
    "curations": "Book Curations",
    "reviews": "Book Reviews",
    "curiosity": "Curiosity Cabinet",
    "astrology": "Astrology",
    "kwsnyderwriting": "K. W. Snyder Writing",
    "kw_short_stories": "K. W. Snyder Writing — Short Stories",
    "kw_poems": "K. W. Snyder Writing — Poems",
    "kw_vignettes": "K. W. Snyder Writing — Vignettes",
    "blog": "Blog",
    "site": "Home",
    "journal": "K. W. Snyder Writing",
    "Journal": "K. W. Snyder Writing",
}

PAGE_SIZE = 25


def normalize_period(period):
    return {
        "1": "day", "1d": "day", "day": "day", "today": "day",
        "7": "7d", "7d": "7d", "30": "30d", "30d": "30d",
        "90": "90d", "90d": "90d", "6": "6m", "6m": "6m",
        "12": "1y", "1y": "1y", "365": "1y", "365d": "1y",
        "all": "all", "alltime": "all", "all-time": "all",
    }.get(str(period or "30d").strip().lower(), "30d")


def start_for(period):
    now = datetime.now(EASTERN)
    if period == "day": return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "7d": return now - timedelta(days=7)
    if period == "30d": return now - timedelta(days=30)
    if period == "90d": return now - timedelta(days=90)
    if period == "6m": return now - timedelta(days=182)
    if period == "1y": return now - timedelta(days=365)
    return None


def _parse_loose_date(value):
    """Parse the TEXT dates the admin stores (now_string or browser locale date).

    Also accepts ISO-8601 (``2026-11-01T00:00:00Z``), the format PayPal
    subscription dates arrive in — a TEXT column can hold either, and a
    SQL ``>=`` comparison against an ISO string is meaningless for the
    ``MM/DD/YYYY`` rows, so every period count parses in Python.
    """
    s = str(value or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=EASTERN)
        return dt.astimezone(EASTERN)
    except ValueError:
        pass
    for fmt in ("%m/%d/%Y %I:%M %p", "%m/%d/%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=EASTERN)
        except ValueError:
            continue
    return None


def rowval(row, index, key=None):
    """Read one column by name when known, else by position.

    Postgres ``dict_row`` raises KeyError on ``row[0]`` (there is no
    integer key), so an index-only read silently renders 0 there. Prefer
    the column name; fall back to the positional value via ``values()``
    for dict rows, and to ``row[index]`` for sqlite Rows.
    """
    if row is None:
        return None
    if key is not None:
        try: return row[key]
        except (KeyError, TypeError, IndexError): pass
    try: return row[index]
    except (KeyError, TypeError, IndexError): pass
    try: return list(row.values())[index]
    except (AttributeError, TypeError, IndexError): return None


def _parse_view_time(raw):
    """Parse viewed_at to timezone-aware datetime, following the existing pattern."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        dt = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    return dt

def count_sessions(view_times, gap_minutes=30):
    """Count distinct visit sessions. A new session starts after gap_minutes of inactivity."""
    times = []
    for t in view_times:
        dt = _parse_view_time(t)
        if dt:
            times.append(dt)
    if not times:
        return 0
    times.sort()
    sessions = 1
    for i in range(1, len(times)):
        gap = (times[i] - times[i-1]).total_seconds() / 60
        if gap > gap_minutes:
            sessions += 1
    return sessions

def _month_label(index):
    year, month_zero = divmod(int(index), 12)
    return datetime(year, month_zero + 1, 1).strftime('%b %Y')


def _longest_month_streak(month_indexes):
    ordered = sorted(set(int(value) for value in month_indexes))
    if not ordered:
        return 0, None, None
    run_start = run_end = ordered[0]
    best_start = best_end = ordered[0]
    for value in ordered[1:]:
        if value == run_end + 1:
            run_end = value
            continue
        run_length = run_end - run_start + 1
        best_length = best_end - best_start + 1
        if run_length > best_length or (run_length == best_length and run_end > best_end):
            best_start, best_end = run_start, run_end
        run_start = run_end = value
    run_length = run_end - run_start + 1
    best_length = best_end - best_start + 1
    if run_length > best_length or (run_length == best_length and run_end > best_end):
        best_start, best_end = run_start, run_end
    return best_end - best_start + 1, best_start, best_end


def _month_range(start_index, end_index):
    if start_index is None or end_index is None:
        return ''
    start_label = _month_label(start_index)
    end_label = _month_label(end_index)
    start_year = start_index // 12
    end_year = end_index // 12
    if start_index == end_index:
        return start_label
    if start_year == end_year:
        return start_label.split()[0] + '-' + end_label
    return start_label + '-' + end_label


def _build_regular_visitors(recent_rows, history_rows, known_keys=None):
    recent_by_key = {}
    for row in recent_rows:
        key = str(rowval(row, 0, 'visitor_key') or '').strip()
        viewed_at = rowval(row, 1, 'viewed_at')
        if key and viewed_at:
            recent_by_key.setdefault(key, []).append(viewed_at)
    regular_keys = known_keys if known_keys is not None else {
        key for key, times in recent_by_key.items()
        if count_sessions(times, 360) >= 4
    }
    history_by_key = {}
    for row in history_rows:
        key = str(rowval(row, 0, 'visitor_key') or '').strip()
        if key not in regular_keys:
            continue
        dt = _parse_view_time(rowval(row, 1, 'viewed_at'))
        if dt is None:
            continue
        country = str(rowval(row, 2, 'country') or '').strip().upper()
        region = str(rowval(row, 3, 'region') or '').strip().upper()
        history_by_key.setdefault(key, []).append((dt, country, region))

    result = []
    for key in regular_keys:
        visits = history_by_key.get(key, [])
        visits.sort(key=lambda item: item[0])
        month_indexes = {dt.year * 12 + dt.month - 1 for dt, _, _ in visits}
        streak_length, streak_start, streak_end = _longest_month_streak(month_indexes)
        latest_place = next(
            ((country, region) for _, country, region in reversed(visits) if country or region),
            ('', ''),
        )
        country, region = latest_place
        result.append({
            'country': country,
            'region': region if country == 'US' else '',
            'longest_month_streak': streak_length,
            'streak_range': _month_range(streak_start, streak_end),
        })
    result.sort(key=lambda item: (
        -item['longest_month_streak'], item['country'], item['region'], item['streak_range']
    ))
    return result


# Views recorded before site files and missing addresses stopped being counted
# stay in the history; these say what they were.
OLD_FILES_LABEL = "Site files (no longer counted)"
OLD_ADDRESS_LABEL = "Missing or old addresses"


def clean_path(path):
    value = str(path or "").split("?", 1)[0].rstrip("/")
    return value or "/"


def pretty_path(path):
    parts = [p for p in clean_path(path).split("/") if p]
    return re.sub(r"[-_]+", " ", parts[-1]).strip().title() if parts else "Home"


def label(path, typ, cat, title):
    path = clean_path(path)
    if is_site_file(path): return OLD_FILES_LABEL
    if title and str(title).strip(): return str(title).strip()
    if path in LABELS: return LABELS[path]
    if path.startswith("/blog/post/"): return "Blog Post"
    if path.startswith("/kwsnyderwriting/post/"): return "K. W. Snyder Writing Post"
    if "/kwsnyderwriting/novel/" in path and "/chapter/" in path: return "Book Chapter"
    if "/kwsnyderwriting/novel/" in path: return "Novel"
    if str(cat) in {"site", "journal", "Journal"}:
        return "K. W. Snyder Writing" if str(cat).lower() == "journal" else OLD_ADDRESS_LABEL
    return CATEGORIES.get(str(cat), pretty_path(path))


SECTION_PATHS = {
    "/": "Home", "/index": "Home", "/home": "Home",
    "/blog": "Blog", "/blog/journalism": "Journalism",
    "/blog/bookcurations": "Book Curations", "/blog/bookreviews": "Book Reviews",
    "/blog/curiosity_cabinet": "Curiosity Cabinet", "/blog/astrology": "Astrology",
    "/about": "About", "/about-us": "About", "/contact": "Contact",
    "/services": "Writing Services", "/merch": "Merch", "/find-us": "Find Us", "/search": "Search",
}


def section_for(path, post_categories):
    """Section a viewed address belongs to, worked out from the address itself
    so older views are sorted correctly without rewriting any stored rows."""
    path = clean_path(path)
    if is_site_file(path):
        return OLD_FILES_LABEL
    if path.startswith("/scriptsmith-"):
        return "ScriptSmith"
    if path in SECTION_PATHS:
        return SECTION_PATHS[path]
    if path == "/store" or path.startswith("/store/"):
        return "Book Store"
    if path.startswith("/kwsnyderwriting"):
        return "K. W. Snyder Writing"
    match = re.match(r"^/blog/post/(\d+)", path)
    if match:
        category = post_categories.get(int(match.group(1)))
        if category is None:
            return "Removed posts"
        if category == "journalism":
            return "Journalism"
        return CATEGORIES.get(category, "Blog")
    return OLD_ADDRESS_LABEL


# Posts removed before their titles were saved on delete/unpublish.
EARLIER_REMOVED_TITLES = {63: "Homeless Camp Forced to Clear Out"}


def post_titles_for(conn, paths):
    """Titles for /blog/post/<id> paths, including posts no longer published."""
    ids = {}
    for path in paths:
        match = re.match(r"^/blog/post/(\d+)$", path)
        if match:
            ids[path] = int(match.group(1))
    if not ids:
        return {}
    wanted = sorted(set(ids.values()))
    marks = ",".join("?" for _ in wanted)
    live = {}
    for row in conn.execute(f"SELECT id, title FROM published_posts WHERE id IN ({marks})", tuple(wanted)).fetchall():
        live[int(rowval(row, 0, "id"))] = str(rowval(row, 1, "title") or "").strip()
    saved = {}
    for row in conn.execute("SELECT key, value FROM site_content WHERE key LIKE 'removed_post_title:%'").fetchall():
        saved[str(rowval(row, 0, "key"))] = str(rowval(row, 1, "value") or "").strip()
    titles = {}
    for path, post_id in ids.items():
        if post_id in live:
            titles[path] = live[post_id] or "Untitled post #%d" % post_id
        else:
            old = saved.get("removed_post_title:%d" % post_id) or EARLIER_REMOVED_TITLES.get(post_id)
            titles[path] = "%s (removed)" % old if old else "Removed post #%d" % post_id
    return titles


def source_label(value, referrer=""):
    """Prefer the stored label; otherwise map the referrer via analytics_common."""
    if value and str(value).strip(): return str(value).strip()
    return traffic_source_label(referrer)


def build_time_buckets(period, buckets, visitor_buckets):
    now = datetime.now(EASTERN)
    if period == "all": return sorted(buckets)
    if period == "day":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return [(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00") for i in range(24)]
    start = start_for(period).astimezone(EASTERN).replace(hour=0, minute=0, second=0, microsecond=0)
    end = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "1y":
        # Monthly buckets: one labeled point per month, not 365 daily dots.
        keys = []
        current = start.replace(day=1)
        while current <= end:
            keys.append(current.strftime("%Y-%m"))
            if current.month == 12:
                current = current.replace(year=current.year + 1, month=1)
            else:
                current = current.replace(month=current.month + 1)
        return keys
    keys = []
    current = start
    while current <= end:
        keys.append(current.strftime("%Y-%m-%d"))
        current += timedelta(days=1)
    return keys


def chart_scale(max_value):
    """Create a readable Y-axis scale that adapts to the actual data."""
    max_value = max(0, int(max_value or 0))
    if max_value <= 6:
        return max_value or 1, list(range(0, (max_value or 1) + 1))

    # Aim for about six intervals, then use a conventional 1/2/5 x 10^n step.
    raw_step = max_value / 6
    magnitude = 10 ** math.floor(math.log10(raw_step))
    normalized = raw_step / magnitude
    if normalized <= 1: nice_step = 1
    elif normalized <= 2: nice_step = 2
    elif normalized <= 5: nice_step = 5
    else: nice_step = 10
    step = max(1, int(nice_step * magnitude))
    chart_max = max(step, math.ceil(max_value / step) * step)
    return chart_max, list(range(0, chart_max + step, step))


def chart_label_for(key, period):
    if period == "day":
        try:
            return datetime.strptime(key, "%Y-%m-%dT%H:00").strftime("%I %p").lstrip("0")
        except ValueError: return key
    if period == "7d":
        # Weekday abbreviations: Mon, Tue, ...
        try:
            return datetime.strptime(key, "%Y-%m-%d").strftime("%a")
        except ValueError: return key
    if period == "1y":
        # Monthly buckets: Jan, Feb, ...
        try:
            return datetime.strptime(key, "%Y-%m").strftime("%b")
        except ValueError: return key
    try:
        return datetime.strptime(key, "%Y-%m-%d").strftime("%b %d").replace(" 0", " ")
    except ValueError: return key


def chart_full_label_for(key, period):
    if period == "day":
        try:
            return datetime.strptime(key, "%Y-%m-%dT%H:00").strftime("%B %d, %Y at %I %p").replace(" 0", " ")
        except ValueError: return key
    if period == "7d":
        try:
            return datetime.strptime(key, "%Y-%m-%d").strftime("%A, %B %d").replace(" 0", " ")
        except ValueError: return key
    if period == "1y":
        try:
            return datetime.strptime(key, "%Y-%m").strftime("%B %Y")
        except ValueError: return key
    try:
        return datetime.strptime(key, "%Y-%m-%d").strftime("%B %d, %Y").replace(" 0", " ")
    except ValueError: return key


def paginate(items, page):
    try: page = max(1, int(page))
    except (TypeError, ValueError): page = 1
    total = len(items)
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    start = (page - 1) * PAGE_SIZE
    return items[start:start + PAGE_SIZE], page, pages, total


def _bucket_key(local, period):
    if period == "day":
        return local.strftime("%Y-%m-%dT%H:00")
    if period == "1y":
        return local.strftime("%Y-%m")
    return local.strftime("%Y-%m-%d")


def _finalize_series(items, period):
    """Attach chart coordinates/labels to a list of {day, views, visitors} points."""
    chart_max, chart_ticks = chart_scale(max((item["views"] for item in items), default=0))
    point_count = len(items)
    # 7d (8 points) and 1y (13 points): label EVERY tick — the user wants all
    # weekdays / all months visible. Longer periods keep strided labels.
    label_stride = 1 if period in ("7d", "1y") else max(1, math.ceil(point_count / 10))
    for index, item in enumerate(items):
        item["label"] = chart_label_for(item["day"], period)
        item["full_label"] = chart_full_label_for(item["day"], period)
        item["show_label"] = index % label_stride == 0 or index == point_count - 1
        item["chart_x"] = 24 if point_count <= 1 else 24 + (index / (point_count - 1)) * 952
        item["chart_y"] = 300 - ((item["views"] / chart_max) * 280 if chart_max else 0)
    return items, chart_max, chart_ticks


# Short TTL cache for analytics reports. Data trickles in slowly; no need to
# re-run 10+ queries when she taps between periods within a minute.
_REPORT_CACHE = {}
_REPORT_TTL = 60  # seconds, for today
_REPORT_TTL_LONG = 300  # seconds, for every longer period
_REGULARS_CACHE = {}
_REGULARS_TTL = 600


def _rollback(conn):
    # Postgres refuses every later query after a failed one until rollback.
    try:
        conn.rollback()
    except Exception:
        pass

def _safe_page(value, default=1):
    """Page number from an untrusted query string: never raises, never < 1."""
    try:
        return max(1, int(value or default))
    except (TypeError, ValueError):
        return default


def _period_counts_pg(conn, period, where, params, drill_path=None):
    """Totals, returning visitors and chart buckets, counted inside Postgres."""
    who = "NULLIF(pv.visitor_key, '')"
    head = conn.execute(
        f"SELECT COUNT(*) AS n, COUNT(DISTINCT {who}) AS u FROM page_views pv{where}", params).fetchone()
    back = conn.execute(
        "SELECT COUNT(DISTINCT visitor_key) AS n FROM ("
        " SELECT pv.visitor_key, pv.viewed_at - LAG(pv.viewed_at) OVER"
        " (PARTITION BY pv.visitor_key ORDER BY pv.viewed_at) AS gap"
        f" FROM page_views pv{where} AND pv.visitor_key <> '') g"
        " WHERE gap > INTERVAL '30 minutes'", params).fetchone()
    shape = {"day": 'YYYY-MM-DD"T"HH24":00"', "1y": "YYYY-MM"}.get(period, "YYYY-MM-DD")
    local = f"to_char(pv.viewed_at AT TIME ZONE 'America/New_York', '{shape}')"

    def series(extra="", extra_params=()):
        rows = conn.execute(
            f"SELECT {local} AS k, COUNT(*) AS n, COUNT(DISTINCT {who}) AS u"
            f" FROM page_views pv{where}{extra} GROUP BY 1", list(params) + list(extra_params)).fetchall()
        return ({r["k"]: int(r["n"]) for r in rows}, {r["k"]: int(r["u"]) for r in rows})

    views, visitors = series()
    drill_views, drill_visitors = {}, {}
    if drill_path:
        drill_views, drill_visitors = series(
            " AND COALESCE(NULLIF(RTRIM(SPLIT_PART(pv.path, CHR(63), 1), '/'), ''), '/') = ?", [drill_path])
    return int(head["n"]), int(head["u"]), int(back["n"]), views, visitors, drill_views, drill_visitors


def _regular_keys_pg(conn, since):
    """Visitor keys with 4+ sessions (six-hour gap) since the given time."""
    rows = conn.execute(
        "SELECT visitor_key FROM ("
        " SELECT pv.visitor_key, pv.viewed_at - LAG(pv.viewed_at) OVER"
        " (PARTITION BY pv.visitor_key ORDER BY pv.viewed_at) AS gap"
        " FROM page_views pv WHERE pv.is_bot = 0 AND pv.viewed_at >= ? AND pv.visitor_key <> '') g"
        " GROUP BY visitor_key HAVING 1 + COUNT(*) FILTER (WHERE gap > INTERVAL '6 hours') >= 4",
        [since]).fetchall()
    return {r["visitor_key"] for r in rows}


def _regular_history_pg(conn, keys):
    """One row per regular, month and place (latest view), not every view."""
    marks = ",".join("?" for _ in keys)
    return conn.execute(
        "SELECT pv.visitor_key, MAX(pv.viewed_at) AS viewed_at, pv.country, pv.region FROM page_views pv"
        " WHERE pv.is_bot = 0 AND pv.visitor_key IN (" + marks + ")"
        " GROUP BY pv.visitor_key, date_trunc('month', pv.viewed_at), pv.country, pv.region",
        tuple(keys)).fetchall()


def report(period, content_page=1, source_page=1, drill_path=None):
    import time
    # Unvalidated int() here used to 500 on ?content_page=abc; validate first.
    content_page = _safe_page(content_page)
    source_page = _safe_page(source_page)
    _period = normalize_period(period)
    _ck = (_period, content_page, source_page, str(drill_path or ""))
    _now = time.time()
    _hit = _REPORT_CACHE.get(_ck)
    if _hit and _now - _hit[0] < (_REPORT_TTL if _period == "day" else _REPORT_TTL_LONG):
        return _hit[1]
    _result = _report_uncached(period, content_page, source_page, drill_path)
    _REPORT_CACHE[_ck] = (_now, _result)
    # Keep cache small
    if len(_REPORT_CACHE) > 40:
        _oldest = min(_REPORT_CACHE, key=lambda k: _REPORT_CACHE[k][0])
        del _REPORT_CACHE[_oldest]
    return _result


def _report_uncached(period, content_page=1, source_page=1, drill_path=None):
    import time
    period = normalize_period(period)
    start = start_for(period)
    content_page = _safe_page(content_page)
    source_page = _safe_page(source_page)
    conn = get_db()
    # Human-only reporting: rows flagged is_bot (known bot agents, referrer
    # spam, abusive visitor keys) never count as viewers anywhere below.
    where = " WHERE pv.is_bot = 0"
    params = []
    if start:
        where += " AND pv.viewed_at >= ?"
        params = [start.isoformat()]
    # Defaults: EVERY query group below runs in its own try/except and
    # degrades to zeros/empty lists, so one failing query can never 500
    # the whole dashboard or the Store endpoint (the old bare try/finally
    # closed the connection but let any single failure kill the report).
    total = unique = returning = regulars = all_time = 0
    daily = []
    chart_max, chart_ticks = 1, [0, 1]
    drilldown = None
    content_page_items, content_pages, content_total = [], 1, 0
    all_post_views = []
    sections = []
    traffic_sources, source_page_items = [], []
    countries, us_states = [], []
    source_pages, source_total = 1, 0
    counts = {}
    new_last_30 = new_subs = cancelled = 0
    published_in_period = chapters_in_period = 0
    store_views = store_uniques = books_posted = books_sold = 0
    store_daily, store_books, store_paths = [], [], []
    try:
        if using_postgres():
            # The database does the counting: sending every view to the web
            # process made the long periods time out on the live server.
            try:
                drill_path = clean_path(drill_path) if drill_path else None
                total, unique, returning, buckets, visitor_buckets, drill_buckets, drill_visitor_buckets = _period_counts_pg(
                    conn, period, where, params, drill_path)
                bucket_keys = build_time_buckets(period, buckets, {})
                daily, chart_max, chart_ticks = _finalize_series([{
                    "day": key, "views": buckets.get(key, 0), "visitors": visitor_buckets.get(key, 0),
                } for key in bucket_keys], period)
                if drill_path:
                    drill_items, drill_max, drill_ticks = _finalize_series([{
                        "day": key, "views": drill_buckets.get(key, 0), "visitors": drill_visitor_buckets.get(key, 0),
                    } for key in bucket_keys], period)
                    drilldown = {
                        "path": drill_path, "daily": drill_items, "chart_max": drill_max,
                        "chart_ticks": drill_ticks, "total_views": sum(item["views"] for item in drill_items),
                    }
            except Exception as exc:
                print("[analytics] period counts failed: %s" % exc, flush=True)
                _rollback(conn)
                daily, chart_max, chart_ticks, drilldown = [], 1, [0, 1], None
        else:
            # One read of the period's rows feeds the totals, returning visitors
            # and the chart, so long periods do not load the same rows four times.
            try:
                period_rows = [
                    (rowval(r, 0, "viewed_at"), rowval(r, 1, "visitor_key"), rowval(r, 2, "path"))
                    for r in conn.execute(f"SELECT pv.viewed_at AS viewed_at,pv.visitor_key AS visitor_key,pv.path AS path FROM page_views pv{where}", params).fetchall()
                ]
            except Exception as exc:
                print("[analytics] period rows failed: %s" % exc, flush=True)
                period_rows = []
                _rollback(conn)
            total = len(period_rows)
            unique = len({r[1] for r in period_rows if r[1]})
            # Returning visitors: distinct visitors with 2+ separate visit sessions in the period.
            # A session ends after 30 min of inactivity. Leaving and coming back = returning.
            try:
                _vt = {}
                for _va, _vk, _ in period_rows:
                    if _vk:
                        _vt.setdefault(_vk, []).append(_va)
                returning = sum(1 for _t in _vt.values() if len(_t) > 1 and count_sessions(_t) > 1)
            except Exception:
                returning = 0

            try:
                drill_path = clean_path(drill_path) if drill_path else None
                buckets = {}
                visitor_buckets = {}
                drill_buckets = {}
                drill_visitor_buckets = {}
                for raw, visitor_key, row_path in period_rows:
                    try:
                        dt = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                    except ValueError:
                        continue
                    if dt.tzinfo is None: dt = dt.replace(tzinfo=ZoneInfo("UTC"))
                    local = dt.astimezone(EASTERN)
                    key = _bucket_key(local, period)
                    buckets[key] = buckets.get(key, 0) + 1
                    visitor_buckets.setdefault(key, set()).add(str(visitor_key or ""))
                    if drill_path and clean_path(row_path) == drill_path:
                        drill_buckets[key] = drill_buckets.get(key, 0) + 1
                        drill_visitor_buckets.setdefault(key, set()).add(str(visitor_key or ""))

                bucket_keys = build_time_buckets(period, buckets, visitor_buckets)
                daily, chart_max, chart_ticks = _finalize_series([{
                    "day": key,
                    "views": buckets.get(key, 0),
                    "visitors": len(visitor_buckets.get(key, set()) - {""}),
                } for key in bucket_keys], period)

                if drill_path:
                    drill_items, drill_max, drill_ticks = _finalize_series([{
                        "day": key,
                        "views": drill_buckets.get(key, 0),
                        "visitors": len(drill_visitor_buckets.get(key, set()) - {""}),
                    } for key in bucket_keys], period)
                    drilldown = {
                        "path": drill_path,
                        "daily": drill_items,
                        "chart_max": drill_max,
                        "chart_ticks": drill_ticks,
                        "total_views": sum(item["views"] for item in drill_items),
                    }
            except Exception:
                daily = []
                chart_max, chart_ticks = 1, [0, 1]
                drilldown = None

        try:
            rows = conn.execute(f"""
                SELECT pv.path AS path,pv.page_type AS page_type,pv.content_id AS content_id,pv.category AS category,
                       COALESCE(pp.title,mb.title,mc.title) AS title,COUNT(*) AS views,
                       COUNT(DISTINCT pv.visitor_key) AS unique_visitors
                FROM page_views pv
                LEFT JOIN published_posts pp ON pp.id=pv.content_id AND (
                    pv.page_type IN ('post','member_post') OR pv.path LIKE '/blog/post/%' OR pv.path LIKE '/kwsnyderwriting/post/%')
                LEFT JOIN manuscript_books mb ON mb.id=pv.content_id AND (
                    pv.page_type='novel' OR pv.path LIKE '/kwsnyderwriting/novel/%') AND pv.path NOT LIKE '%/chapter/%'
                LEFT JOIN manuscript_chapters mc ON mc.id=pv.content_id AND (
                    pv.page_type='chapter' OR pv.path LIKE '/kwsnyderwriting/novel/%/chapter/%')
                {where}
                GROUP BY pv.path,pv.page_type,pv.content_id,pv.category,pp.title,mb.title,mc.title
                ORDER BY views DESC,pv.path
            """, params).fetchall()

            content = []
            post_titles = post_titles_for(conn, [clean_path(rowval(row, 0, "path")) for row in rows])
            post_categories = {
                int(rowval(r, 0, "id")): str(rowval(r, 1, "category") or "")
                for r in conn.execute("SELECT id, category FROM published_posts").fetchall()
            }
            section_totals = {}
            for row in rows:
                path = clean_path(rowval(row, 0, "path")); typ = rowval(row, 1, "page_type")
                cat = rowval(row, 3, "category"); title = rowval(row, 4, "title"); effective = typ
                if path.startswith("/blog/post/"): effective = "post"
                elif path.startswith("/kwsnyderwriting/post/"): effective = "member_post"
                elif "/kwsnyderwriting/novel/" in path and "/chapter/" in path: effective = "chapter"
                elif "/kwsnyderwriting/novel/" in path: effective = "novel"
                section = section_for(path, post_categories)
                section_totals[section] = section_totals.get(section, 0) + int(rowval(row, 5, "views") or 0)
                content.append({
                    "title": label(path, effective, cat, post_titles.get(path) or title),
                    "category": section,
                    "content_type": effective,
                    "views": int(rowval(row, 5, "views") or 0),
                    "unique_visitors": int(rowval(row, 6, "unique_visitors") or 0),
                    "path": path,
                })
            sections = [{"section": n, "views": v} for n, v in
                        sorted(section_totals.items(), key=lambda x: (-x[1], x[0]))]
            # One row per displayed title: merge rows that show the same title
            # (e.g. "/" vs "/home", or legacy reclassifications, used to repeat "Home").
            # The highest-traffic row's path is kept so per-post drilldown still works.
            _merged = []
            _seen = {}
            for item in content:
                _key = str(item["title"]).strip().lower()
                if _key in _seen:
                    _m = _merged[_seen[_key]]
                    _m["views"] += item["views"]
                    _m["unique_visitors"] = max(_m["unique_visitors"], item["unique_visitors"])
                else:
                    _seen[_key] = len(_merged)
                    _merged.append(item)
            _merged.sort(key=lambda x: (-x["views"], x["path"]))
            content = _merged
            # Every post, not only those that made the first page of all content.
            all_post_views = [item for item in content if item["content_type"] == "post"]
            content_page_items, content_page, content_pages, content_total = paginate(content, content_page)

            if drilldown is not None:
                match = next((c for c in content if c["path"] == drilldown["path"]), None)
                drilldown["title"] = match["title"] if match else pretty_path(drilldown["path"])
                drilldown["category"] = match["category"] if match else ""
        except Exception:
            content_page_items, content_pages, content_total = [], 1, 0

        try:
            source_rows = conn.execute(f"""
                SELECT traffic_source AS source,referrer AS referrer,COUNT(*) AS views,
                       COUNT(DISTINCT visitor_key) AS unique_visitors
                FROM page_views pv {where}
                GROUP BY traffic_source,referrer ORDER BY views DESC,referrer
            """, params).fetchall()
            details = []; source_totals = {}
            import urllib.parse as _up
            for row in source_rows:
                name = source_label(rowval(row, 0, "source"), rowval(row, 1, "referrer"))
                if name == "Spam":
                    continue  # referrer spam: stripped from the sources display
                raw_ref = str(rowval(row, 1, "referrer") or "").strip()
                # Extract clean domain for display (e.g. "https://m.facebook.com/x" -> "m.facebook.com")
                domain = ""
                if raw_ref and raw_ref.startswith("http"):
                    try:
                        domain = _up.urlparse(raw_ref).netloc.lower().replace("www.", "")
                    except Exception:
                        domain = ""
                ref = raw_ref or (
                    "No referrer recorded (direct/bookmark or privacy-hidden referrer)" if name == "Direct" else "Referrer not recorded")
                views = int(rowval(row, 2, "views") or 0); uv = int(rowval(row, 3, "unique_visitors") or 0)
                details.append({"source": name, "referrer": ref, "domain": domain, "views": views, "unique_visitors": uv})
                source_totals[name] = source_totals.get(name, 0) + views
            source_page_items, source_page, source_pages, source_total = paginate(details, source_page)
            traffic_sources = [{"source": n, "views": v} for n, v in sorted(source_totals.items(), key=lambda x: (-x[1], x[0]))]
        except Exception:
            source_page_items, source_pages, source_total = [], 1, 0
            traffic_sources = []

        try:
            def places(column, extra=""):
                rows = conn.execute(f"""
                    SELECT pv.{column} AS code, COUNT(*) AS views,
                           COUNT(DISTINCT pv.visitor_key) AS unique_visitors
                    FROM page_views pv {where} AND pv.{column} <> ''{extra}
                    GROUP BY pv.{column} ORDER BY views DESC, code
                """, params).fetchall()
                return [{"code": rowval(r, 0, "code"), "views": int(rowval(r, 1, "views") or 0),
                         "unique_visitors": int(rowval(r, 2, "unique_visitors") or 0)} for r in rows]
            countries = places("country")
            us_states = places("region", " AND pv.country = 'US'")
        except Exception as exc:
            print("[analytics] location report failed: %s" % exc, flush=True)
            countries, us_states = [], []

        try:
            counts = {str(rowval(r, 0, "subscription_status") or "inactive"): int(rowval(r, 1, "count") or 0)
                      for r in conn.execute("SELECT subscription_status,COUNT(*) AS count FROM members GROUP BY subscription_status").fetchall()}
        except Exception:
            counts = {}

        # Member/subscription dates are TEXT in "MM/DD/YYYY hh:MM AM" (or
        # ISO from PayPal) — comparing them with >= against an ISO string
        # in SQL is meaningless and always counted 0. Parse in Python, the
        # same pattern the published/chapter counts below already use.
        try:
            _cutoff_30 = datetime.now(EASTERN) - timedelta(days=30)
            new_last_30 = 0
            for row in conn.execute("SELECT date_created FROM members").fetchall():
                dt = _parse_loose_date(rowval(row, 0, "date_created"))
                if dt and dt >= _cutoff_30:
                    new_last_30 += 1
        except Exception:
            new_last_30 = 0

        try:
            new_subs = 0
            for row in conn.execute("SELECT date_started FROM subscriptions").fetchall():
                if start is None:
                    new_subs += 1
                else:
                    dt = _parse_loose_date(rowval(row, 0, "date_started"))
                    if dt and dt >= start:
                        new_subs += 1
        except Exception:
            new_subs = 0

        try:
            cancelled = 0
            for row in conn.execute("SELECT status, date_ends FROM subscriptions").fetchall():
                if str(rowval(row, 0, "status") or "") not in ("cancelled", "expired"):
                    continue
                if start is None:
                    if rowval(row, 1, "date_ends"):
                        cancelled += 1
                else:
                    dt = _parse_loose_date(rowval(row, 1, "date_ends"))
                    if dt and dt >= start:
                        cancelled += 1
        except Exception:
            cancelled = 0

        try:
            all_time = int(rowval(conn.execute("SELECT COUNT(*) AS total FROM page_views WHERE is_bot = 0").fetchone(), 0, "total") or 0)
        except Exception:
            all_time = 0

        published_in_period = 0
        chapters_in_period = 0
        try:
            for row in conn.execute("SELECT date_published FROM published_posts").fetchall():
                dt = _parse_loose_date(rowval(row, 0, "date_published"))
                if dt and (start is None or dt >= start):
                    published_in_period += 1
            for row in conn.execute("SELECT date_created FROM manuscript_chapters").fetchall():
                dt = _parse_loose_date(rowval(row, 0, "date_created"))
                if dt and (start is None or dt >= start):
                    chapters_in_period += 1
        except Exception:
            pass

        # Regulars are anonymous browser visitor keys with at least four
        # separate sessions in the rolling 30-day window. A session starts
        # again after six hours without a page view, matching the existing
        # dashboard count. Only aggregate location and month streaks leave
        # this function; visitor keys and IP addresses are never returned.
        regular_visitors = []
        _cached_regulars = _REGULARS_CACHE.get("value")
        if _cached_regulars and time.time() - _cached_regulars[0] < _REGULARS_TTL:
            _, regulars, regular_visitors = _cached_regulars
        else:
            try:
                _reg_start = (datetime.now(EASTERN) - timedelta(days=30)).isoformat()
                if using_postgres():
                    _reg_rows = None
                    _regular_keys = _regular_keys_pg(conn, _reg_start)
                else:
                    _reg_rows = conn.execute(
                        'SELECT pv.visitor_key, pv.viewed_at FROM page_views pv'
                        ' WHERE pv.is_bot = 0 AND pv.viewed_at >= ?'
                        ' AND pv.visitor_key IS NOT NULL',
                        [_reg_start]
                    ).fetchall()
                    _recent_by_key = {}
                    for _r in _reg_rows:
                        _vk = str(rowval(_r, 0, 'visitor_key') or '').strip()
                        if _vk:
                            _recent_by_key.setdefault(_vk, []).append(rowval(_r, 1, 'viewed_at'))
                    _regular_keys = {
                        _vk for _vk, _times in _recent_by_key.items()
                        if count_sessions(_times, 360) >= 4
                    }
                regulars = len(_regular_keys)
                if _regular_keys:
                    if using_postgres():
                        _history_rows = _regular_history_pg(conn, _regular_keys)
                        _regular_rows = [{"visitor_key": k, "viewed_at": _reg_start} for k in _regular_keys]
                        regular_visitors = _build_regular_visitors(_regular_rows, _history_rows, _regular_keys)
                    else:
                        _marks = ','.join('?' for _ in _regular_keys)
                        _history_rows = conn.execute(
                            'SELECT pv.visitor_key, pv.viewed_at, pv.country, pv.region FROM page_views pv'
                            ' WHERE pv.is_bot = 0 AND pv.visitor_key IN (' + _marks + ')'
                            ' ORDER BY pv.viewed_at',
                            tuple(_regular_keys)
                        ).fetchall()
                        regular_visitors = _build_regular_visitors(_reg_rows, _history_rows)
            except Exception as exc:
                print('[analytics] regular visitor details failed: %s' % exc, flush=True)
                regulars = 0
                regular_visitors = []
                _rollback(conn)
            else:
                _REGULARS_CACHE["value"] = (time.time(), regulars, regular_visitors)

        # Store-specific analytics (each query isolated: one failure must not zero the rest)
        _store_where = " WHERE pv.is_bot = 0 AND pv.viewed_at >= ?" if start else " WHERE pv.is_bot = 0"
        _store_params = [start.isoformat()] if start else []
        _store_and = " AND" if _store_where else " WHERE"
        # Store = /store and /store/book/* paths (more reliable than category)
        _store_filter = f"{_store_and} (pv.path = '/store' OR pv.path LIKE '/store/%')"
        try:
            store_views = int(rowval(conn.execute(
                f"SELECT COUNT(*) AS n FROM page_views pv{_store_where}{_store_filter}",
                _store_params).fetchone(), 0, "n") or 0)
        except Exception:
            store_views = 0
        try:
            store_uniques = int(rowval(conn.execute(
                f"SELECT COUNT(DISTINCT pv.visitor_key) AS n FROM page_views pv{_store_where}{_store_filter} AND pv.visitor_key IS NOT NULL AND pv.visitor_key <> ''",
                _store_params).fetchone(), 0, "n") or 0)
        except Exception:
            store_uniques = 0
        # Books posted in period (date_created is TEXT "MM/DD/YYYY...", parse in Python)
        try:
            books_posted = 0
            for row in conn.execute("SELECT date_created FROM store_products").fetchall():
                dt = _parse_loose_date(rowval(row, 0, "date_created"))
                if dt and (start is None or dt >= start):
                    books_posted += 1
        except Exception:
            books_posted = 0
        # Books sold in period (paid orders; date_created is TEXT, parse in Python)
        try:
            books_sold = 0
            for row in conn.execute(
                """SELECT o.date_created, oi.quantity FROM store_order_items oi
                    JOIN store_orders o ON o.id = oi.order_id
                    WHERE o.payment_status = 'paid'""").fetchall():
                dt = _parse_loose_date(rowval(row, 0, "date_created"))
                if dt and (start is None or dt >= start):
                    books_sold += int(rowval(row, 1, "quantity") or 0)
        except Exception:
            books_sold = 0
        # Store views over time (for line graph). Bucketed in Python by Eastern
        # date: the Postgres session runs in UTC, so SQL DATE() would put
        # evening views on the next day.
        try:
            _ts_rows = conn.execute(
                f"""SELECT pv.viewed_at AS ts
                    FROM page_views pv{_store_where}{_store_filter}""",
                _store_params).fetchall()
            from collections import Counter
            _day_counts = Counter()
            for _r in _ts_rows:
                _dt = _parse_view_time(rowval(_r, 0, "ts"))
                if _dt is not None:
                    _day_counts[_dt.astimezone(EASTERN).date().isoformat()] += 1
            store_daily = [{"date": _d, "views": _day_counts[_d]} for _d in sorted(_day_counts)]
        except Exception:
            store_daily = []
        # Per-book views (path-based, consistent with store_views filter).
        # Join on content_id first, falling back to the slug in the path so a
        # missed tracker lookup can never hide a book from this list.
        try:
            _book_where = " WHERE pv.is_bot = 0 AND pv.viewed_at >= ?" if start else " WHERE pv.is_bot = 0"
            _book_and = " AND" if _book_where else " WHERE"
            store_book_rows = conn.execute(
                f"""SELECT sp.title, sp.author, COUNT(*) AS views, COUNT(DISTINCT pv.visitor_key) AS uniques
                    FROM page_views pv
                    LEFT JOIN store_products sp ON sp.id = pv.content_id
                        OR (pv.content_id IS NULL AND '/store/book/' || sp.slug = RTRIM(pv.path, '/'))
                    {_book_where}{_book_and} pv.path LIKE '/store/book/%'
                    GROUP BY sp.id, sp.title, sp.author
                    ORDER BY views DESC LIMIT 50""",
                _store_params).fetchall()
            store_books = [{
                "title": rowval(r, 0, "title") or "(unknown)",
                "author": rowval(r, 1, "author") or "",
                "views": int(rowval(r, 2, "views") or 0),
                "unique_visitors": int(rowval(r, 3, "uniques") or 0),
            } for r in store_book_rows]
        except Exception:
            store_books = []
        # Raw store path breakdown (transparency: shows exactly which store
        # pages the views came from, e.g. /store vs /store/book/*)
        try:
            _path_where = " WHERE pv.is_bot = 0 AND pv.viewed_at >= ?" if start else " WHERE pv.is_bot = 0"
            _path_and = " AND" if _path_where else " WHERE"
            store_path_rows = conn.execute(
                f"""SELECT pv.path AS path, COUNT(*) AS views,
                    COUNT(DISTINCT pv.visitor_key) AS uniques
                    FROM page_views pv
                    {_path_where}{_path_and} (pv.path = '/store' OR pv.path LIKE '/store/%')
                    GROUP BY pv.path ORDER BY views DESC LIMIT 15""",
                _store_params).fetchall()
            store_paths = [{
                "path": rowval(r, 0, "path") or "(unknown)",
                "views": int(rowval(r, 1, "views") or 0),
                "unique_visitors": int(rowval(r, 2, "uniques") or 0),
            } for r in store_path_rows]
        except Exception:
            store_paths = []

        return {
            "period": period, "total_views": total, "total_views_today": total if period == "day" else None,
            "unique_visitors": unique, "returning_visitors": returning, "regulars": regulars, "regular_visitors": regular_visitors,
            "all_time_views": all_time, "daily_views": daily,
            "published_in_period": published_in_period, "chapters_in_period": chapters_in_period,
            "chart_max": chart_max, "chart_ticks": chart_ticks, "drilldown": drilldown, "content_views": content_page_items, "post_views": all_post_views, "sections": sections,
            "content_pagination": {"page": content_page, "pages": content_pages, "total": content_total},
            "traffic_sources": traffic_sources, "source_details": source_page_items,
            "countries": countries, "us_states": us_states,
            "source_pagination": {"page": source_page, "pages": source_pages, "total": source_total},
            "members": {
                "total": sum(counts.values()), "active": counts.get("active", 0), "past_due": counts.get("past_due", 0),
                "paused": counts.get("paused", 0), "cancelled": counts.get("cancelled", 0),
                "expired": counts.get("expired", 0), "inactive": counts.get("inactive", 0), "new_last_30_days": new_last_30,
            },
            "subscription_activity": {"new": new_subs, "cancelled_or_expired": cancelled},
            "store_views": store_views, "store_unique_visitors": store_uniques,
            "store_books_posted": books_posted, "store_books_sold": books_sold,
            "store_daily": store_daily, "store_books": store_books,
            "store_paths": store_paths,
        }
    finally:
        conn.close()

# Long periods take 15-25 seconds to count on the live server, so their last
# finished report is kept in the database and answered at once; a fresh count
# runs in the background when the kept one is getting old.
SAVED_PERIODS = {"7d", "30d", "90d", "1y", "all"}
_SAVED_PREFIX = "analytics_saved:"
_SAVED_MAX_AGE = 600  # seconds before a background recount
_refreshing = {}
_refresh_lock = threading.Lock()


def _read_saved(period):
    conn = None
    try:
        conn = get_db()
        row = conn.execute("SELECT value FROM site_content WHERE key = ?", (_SAVED_PREFIX + period,)).fetchone()
        return json.loads(rowval(row, 0, "value")) if row else None
    except Exception as exc:
        print("[analytics] saved report read failed: %s" % exc, flush=True)
        return None
    finally:
        if conn is not None:
            conn.close()


def _count_and_save(period):
    data = dict(report(period, 1, 1, None))
    data["saved_at"] = time.time()
    # A failed query shows up as zeros or blanks: never keep that over good numbers.
    if not (data.get("total_views") and data.get("all_time_views") and data.get("sections")
            and data.get("traffic_sources") and data.get("daily_views")):
        return data
    conn = None
    try:
        conn = get_db()
        conn.execute(
            "INSERT INTO site_content(key,value,updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (_SAVED_PREFIX + period, json.dumps(data, default=str), datetime.now(EASTERN).isoformat()))
        conn.commit()
    except Exception as exc:
        print("[analytics] saved report write failed: %s" % exc, flush=True)
    finally:
        if conn is not None:
            conn.close()
    return data


def _refresh_in_background(period):
    with _refresh_lock:
        # One recount at a time per web process keeps the public site responsive.
        if _refreshing:
            return
        _refreshing[period] = True

    def work():
        try:
            _REPORT_CACHE.pop((period, 1, 1, ""), None)
            _count_and_save(period)
        except Exception as exc:
            print("[analytics] background recount failed: %s" % exc, flush=True)
        finally:
            _refreshing.pop(period, None)

    threading.Thread(target=work, daemon=True).start()


def saved_report(period):
    saved = _read_saved(period)
    if saved is None:
        return _count_and_save(period)
    if time.time() - float(saved.get("saved_at") or 0) > _SAVED_MAX_AGE:
        _refresh_in_background(period)
        saved["refreshing"] = True
    return saved


def register(app):
    # Idempotent: wsgi import-time boot and gunicorn post_worker_init run
    # the same registration sequence on the same app object, so a second
    # call must be a no-op — otherwise Flask raises AssertionError for
    # overwriting the analytics_removed endpoint. Same guard pattern as
    # member_auth_guard.register_member_auth_guard.
    if getattr(app, "_analytics_v3_registered", False):
        return

    @app.get("/admin/analytics")
    @admin_required
    def analytics_removed():
        from flask import redirect
        return redirect("/admin", code=302)

    @app.get("/api/analytics/store")
    @admin_required
    def api_store_analytics():
        """JSON store stats for the admin dashboard Store sub-tab."""
        from flask import jsonify
        period = request.args.get("period", "30d")
        data = report(period, 1, 1, None)
        top_books = [
            {"title": b.get("title"), "author": b.get("author"), "views": b.get("views", 0)}
            for b in (data.get("store_books") or [])[:10]
        ]
        return jsonify({
            "books_posted": data.get("store_books_posted", 0),
            "books_sold": data.get("store_books_sold", 0),
            "store_views": data.get("store_views", 0),
            "unique_visitors": data.get("store_unique_visitors", 0),
            "top_books": top_books,
            "store_paths": data.get("store_paths") or [],
            "store_daily": data.get("store_daily") or [],
        })

    @app.get("/admin/analytics-audit")
    @admin_required
    def analytics_audit():
        # Human-vs-noise audit of the visitor count. Read-only.
        # Each query group degrades to zeros instead of 500ing the page;
        # a failure is shown as a banner in the report, not a blank 500.
        conn = get_db()
        visitors = pageviews = single_hit = multi_hit = fp_keys = bot_views = bot_keys = 0
        daily_rows = []
        errors = []
        try:
            def one(sql, params=(), key="n"):
                r = conn.execute(sql, params).fetchone()
                return rowval(r, 0, key) or 0
            try:
                visitors = one("SELECT COUNT(DISTINCT visitor_key) AS n FROM page_views WHERE is_bot = 0 AND visitor_key IS NOT NULL AND visitor_key<>''")
                pageviews = one("SELECT COUNT(*) AS n FROM page_views WHERE is_bot = 0")
            except Exception as exc:
                errors.append("visitor totals: %s" % exc)
            try:
                br = conn.execute(
                    "SELECT SUM(CASE WHEN cnt=1 THEN 1 ELSE 0 END) AS single_hit, SUM(CASE WHEN cnt>1 THEN 1 ELSE 0 END) AS multi_hit "
                    "FROM (SELECT COUNT(*) AS cnt FROM page_views WHERE is_bot = 0 AND visitor_key IS NOT NULL AND visitor_key<>'' GROUP BY visitor_key) t"
                ).fetchone()
                single_hit = int(rowval(br, 0, "single_hit") or 0)
                multi_hit = int(rowval(br, 1, "multi_hit") or 0)
            except Exception as exc:
                errors.append("single/multi-hit split: %s" % exc)
            try:
                fp_keys = one("SELECT COUNT(DISTINCT visitor_key) AS n FROM page_views WHERE is_bot = 0 AND visitor_key LIKE 'fp-%'")
                bot_views = one("SELECT COUNT(*) AS n FROM page_views WHERE is_bot = 1")
                bot_keys = one("SELECT COUNT(DISTINCT visitor_key) AS n FROM page_views WHERE is_bot = 1 AND visitor_key IS NOT NULL AND visitor_key<>''")
            except Exception as exc:
                errors.append("fingerprint-key count: %s" % exc)
            # Daily buckets computed in Python by Eastern date: the Postgres
            # session runs in UTC, so SQL DATE() would shift evening views.
            try:
                _all_ts = conn.execute(
                    "SELECT viewed_at, visitor_key FROM page_views WHERE is_bot = 0 AND viewed_at >= ?",
                    [(datetime.now(EASTERN) - timedelta(days=15)).isoformat()],
                ).fetchall()
                from collections import Counter, defaultdict
                _d_views = Counter()
                _d_visitors = defaultdict(set)
                for _r in _all_ts:
                    _dt = _parse_view_time(rowval(_r, 0, "viewed_at"))
                    if _dt is None:
                        continue
                    _dk = _dt.astimezone(EASTERN).date().isoformat()
                    _d_views[_dk] += 1
                    _vk = rowval(_r, 1, "visitor_key")
                    if _vk:
                        _d_visitors[_dk].add(_vk)
                daily_rows = [
                    {"day": _dk, "visitors": len(_d_visitors[_dk]), "views": _d_views[_dk]}
                    for _dk in sorted(_d_views, reverse=True)[:14]
                ]
            except Exception as exc:
                errors.append("daily buckets: %s" % exc)
                daily_rows = []
        finally:
            try:
                conn.close()
            except Exception:
                pass
        html = render_template(
            "analytics_audit.html", visitors=visitors, pageviews=pageviews,
            single_hit=single_hit, multi_hit=multi_hit, fp_keys=fp_keys,
            bot_views=bot_views, bot_keys=bot_keys,
            daily=daily_rows)
        if errors:
            # The template has no error slot; inject a visible banner instead.
            banner = ('<p style="padding:12px;background:#F3D5D0;border:1px solid '
                      '#B65B50;border-radius:6px;color:#6B2F29">Some audit numbers '
                      'could not be loaded and are shown as 0: %s</p>'
                      % "; ".join(errors))
            html = html.replace("<h1>", banner + "<h1>", 1)
        return html

    @app.get("/api/analytics-v3")
    @admin_required
    def analytics_api_v3():
        period = normalize_period(request.args.get("period", "30d"))
        if (period in SAVED_PERIODS and not request.args.get("drilldown")
                and _safe_page(request.args.get("content_page")) == 1
                and _safe_page(request.args.get("source_page")) == 1):
            return jsonify(saved_report(period))
        return jsonify(report(
            request.args.get("period", "30d"), request.args.get("content_page", 1),
            request.args.get("source_page", 1), request.args.get("drilldown")))

    @app.get("/admin/member-reads")
    @admin_required
    def admin_member_reads():
        """Per-member private-library reading report.

        Successful reads (access_result='ok') and blocked attempts
        (access_result='blocked') are shown separately, with the member
        who opened what and when. General visitors, membership-page
        visits, bots, and failed attempts never appear as reads. Rows
        recorded before member-level tracking began carry no member id
        and are never presented as confirmed member reads; the
        tracking-start date is shown so the gap is explicit.

        Each query group degrades to zeros/empty lists instead of 500ing
        the page; a failure is shown as a banner in the report.
        """
        conn = get_db()
        tracking_since = None
        total_reads = total_blocked = distinct_readers = 0
        reads, blocked, top_rows = [], [], []
        emails = {}
        post_titles, novel_titles, chapter_titles = {}, {}, {}
        errors = []
        try:
            try:
                row = conn.execute("SELECT value FROM site_content WHERE key = 'member_read_tracking_since'").fetchone()
                if row:
                    tracking_since = dict(row).get("value")
            except Exception as exc:
                errors.append("tracking start date: %s" % exc)

            def count(sql):
                r = conn.execute(sql).fetchone()
                return int(dict(r).get("n") or 0) if r else 0

            try:
                total_reads = count("SELECT COUNT(*) AS n FROM page_views WHERE is_bot = 0 AND category = 'kwsnyderwriting' AND access_result = 'ok'")
                total_blocked = count("SELECT COUNT(*) AS n FROM page_views WHERE is_bot = 0 AND category = 'kwsnyderwriting' AND access_result = 'blocked'")
                distinct_readers = count("SELECT COUNT(DISTINCT member_id) AS n FROM page_views WHERE is_bot = 0 AND category = 'kwsnyderwriting' AND access_result = 'ok' AND member_id IS NOT NULL")
            except Exception as exc:
                errors.append("read totals: %s" % exc)
                total_reads = total_blocked = distinct_readers = 0

            def load(access_result):
                rows = conn.execute(
                    "SELECT path, page_type, content_id, viewed_at, member_id FROM page_views "
                    "WHERE is_bot = 0 AND category = 'kwsnyderwriting' AND access_result = ? ORDER BY viewed_at DESC LIMIT 200",
                    (access_result,),
                ).fetchall()
                return [dict(r) for r in rows]

            try:
                reads = load("ok")
            except Exception as exc:
                errors.append("successful reads: %s" % exc)
                reads = []
            try:
                blocked = load("blocked")
            except Exception as exc:
                errors.append("blocked attempts: %s" % exc)
                blocked = []
            try:
                top_rows = conn.execute(
                    "SELECT member_id, COUNT(*) AS n FROM page_views WHERE is_bot = 0 AND category = 'kwsnyderwriting' "
                    "AND access_result = 'ok' AND member_id IS NOT NULL GROUP BY member_id ORDER BY n DESC LIMIT 10"
                ).fetchall()
                top_rows = [dict(r) for r in top_rows]
            except Exception as exc:
                errors.append("top readers: %s" % exc)
                top_rows = []

            try:
                member_ids = sorted({r["member_id"] for r in reads + blocked if r.get("member_id")} | {r["member_id"] for r in top_rows})
                if member_ids:
                    placeholders = ",".join("?" for _ in member_ids)
                    for m in conn.execute(f"SELECT id, email FROM members WHERE id IN ({placeholders})", tuple(member_ids)).fetchall():
                        d = dict(m)
                        emails[d["id"]] = d["email"]
            except Exception as exc:
                errors.append("member emails: %s" % exc)
                emails = {}

            def titles_for(page_type, table, id_col="id"):
                ids = sorted({r["content_id"] for r in reads + blocked if r["page_type"] == page_type and r.get("content_id")})
                found = {}
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    for t in conn.execute(f"SELECT {id_col}, title FROM {table} WHERE {id_col} IN ({placeholders})", tuple(ids)).fetchall():
                        d = dict(t)
                        found[d[id_col]] = d["title"]
                return found

            try:
                post_titles = titles_for("member_post", "published_posts")
                novel_titles = titles_for("novel", "manuscript_books")
            except Exception as exc:
                errors.append("post/novel titles: %s" % exc)
                post_titles, novel_titles = {}, {}
            try:
                chapter_ids = sorted({r["content_id"] for r in reads + blocked if r["page_type"] == "chapter" and r.get("content_id")})
                if chapter_ids:
                    placeholders = ",".join("?" for _ in chapter_ids)
                    for c in conn.execute(
                        f"SELECT c.id, c.title, b.title AS book_title FROM manuscript_chapters c "
                        f"JOIN manuscript_books b ON b.id = c.book_id WHERE c.id IN ({placeholders})",
                        tuple(chapter_ids),
                    ).fetchall():
                        d = dict(c)
                        chapter_titles[d["id"]] = "%s — %s" % (d["book_title"], d["title"])
            except Exception as exc:
                errors.append("chapter titles: %s" % exc)
                chapter_titles = {}

            def describe(row):
                if row["page_type"] == "member_section":
                    if row["path"] == "/kwsnyderwriting":
                        return "Library home"
                    return "Section: " + row["path"].rsplit("/", 1)[-1].replace("-", " ").title()
                if row["page_type"] == "member_post":
                    return post_titles.get(row["content_id"]) or row["path"]
                if row["page_type"] == "novel":
                    return novel_titles.get(row["content_id"]) or row["path"]
                if row["page_type"] == "chapter":
                    return chapter_titles.get(row["content_id"]) or row["path"]
                return row["path"]

            for row in reads + blocked:
                row["member_email"] = emails.get(row["member_id"]) if row.get("member_id") else None
                row["content_label"] = describe(row)
            top_readers = [{"email": emails.get(r["member_id"], "?"), "reads": int(r["n"])} for r in top_rows]

            html = render_template(
                "admin_member_reads.html",
                tracking_since=tracking_since,
                total_reads=total_reads,
                total_blocked=total_blocked,
                distinct_readers=distinct_readers,
                reads=reads,
                blocked=blocked,
                top_readers=top_readers,
            )
            if errors:
                # The template has no error slot; inject a visible banner instead.
                banner = ('<p style="padding:12px;background:#F3D5D0;border:1px solid '
                          '#B65B50;border-radius:6px;color:#6B2F29">Some readership '
                          'numbers could not be loaded and are shown as 0: %s</p>'
                          % "; ".join(errors))
                html = html.replace("<h1>", banner + "<h1>", 1)
            return html
        finally:
            conn.close()
    @app.get("/api/visitor-count")
    def visitor_count():
        # Public all-time distinct-visitor count, same definition as the
        # analytics dashboard's "unique visitors". Used by the front-page counter.
        conn = get_db()
        try:
            row = conn.execute(
                "SELECT COUNT(DISTINCT visitor_key) AS n FROM page_views "
                "WHERE is_bot = 0 AND visitor_key IS NOT NULL AND visitor_key<>''"
            ).fetchone()
            n = int(rowval(row, 0, "n") or 0)
        except Exception:
            n = 0
        finally:
            try:
                conn.close()
            except Exception:
                pass
        return jsonify({"visitors": n})

    @app.after_request
    def analytics_ui_v3(response):
        if request.path != "/admin/analytics" or "text/html" not in response.content_type:
            return response
        text = response.get_data(as_text=True)
        tab = request.args.get("tab", "overview")
        drill = request.args.get("drilldown", "")
        drill_q = f"&drilldown={quote(drill, safe='')}" if drill else ""
        cur_period = normalize_period(request.args.get("period", "30d"))
        nav = "".join(
            f'<a href="/admin/analytics?period={key}&tab={tab}{drill_q}"'
            f'{" class=\"active\"" if key == cur_period else ""}>{value}</a>'
            for key, value in [
            ("day", "1 Day — Today"), ("7d", "7 Days"), ("30d", "30 Days"), ("90d", "90 Days"),
            ("6m", "6 Months"), ("1y", "1 Year"), ("all", "All Time")])
        text = re.sub(r'<nav class="periods".*?</nav>', f'<nav class="periods" aria-label="Analytics period">{nav}</nav>', text, flags=re.S)
        text = text.replace("Journal", "K. W. Snyder Writing").replace("Homepage", "Home")
        if request.args.get("period") in {"day", "1d", "today", "1"}:
            text = text.replace("Views by day", "Views by hour")
        response.set_data(text)
        return response

    app._analytics_v3_registered = True
