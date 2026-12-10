"""Live fixes for the storefront analytics dashboard."""

from flask import jsonify, request

from app import app, admin_required
from database import get_db
import analytics_dashboard_v3 as analytics


def _store_period_start(period):
    normalized = analytics.normalize_period(period)
    return normalized, analytics.start_for(normalized)


def _store_data(period):
    normalized, start = _store_period_start(period)
    conn = get_db()
    try:
        where = " WHERE pv.is_bot = 0 AND pv.viewed_at >= ?" if start else " WHERE pv.is_bot = 0"
        params = [start.isoformat()] if start else []
        extra = " AND" if where else " WHERE"
        store_filter = f"{extra} (pv.path = '/store' OR pv.path LIKE '/store/book/%')"

        views_row = conn.execute(
            f"SELECT COUNT(*) AS n FROM page_views pv{where}{store_filter}", params
        ).fetchone()
        unique_row = conn.execute(
            f"SELECT COUNT(DISTINCT pv.visitor_key) AS n FROM page_views pv{where}{store_filter}"
            " AND pv.visitor_key IS NOT NULL AND pv.visitor_key <> ''", params
        ).fetchone()

        store_views = int(views_row["n"] or 0)
        store_unique_visitors = int(unique_row["n"] or 0)

        if normalized == "day":
            # Same hourly shape as the Overview's Today graph: one point per
            # Eastern hour (12 AM-11 PM), zeros included, so the Store day
            # graph is a curve instead of a single dot.
            from collections import Counter
            ts_rows = conn.execute(
                f"""SELECT pv.viewed_at AS ts
                    FROM page_views pv{where}{store_filter}""", params
            ).fetchall()
            hour_counts = Counter()
            for _r in ts_rows:
                _dt = analytics._parse_view_time(_r["ts"])
                if _dt is not None:
                    hour_counts[_dt.astimezone(analytics.EASTERN).strftime("%Y-%m-%dT%H:00")] += 1
            hour_keys = analytics.build_time_buckets("day", hour_counts, {})
            store_daily = [{"date": k, "views": hour_counts.get(k, 0)} for k in hour_keys]
        else:
            # Bucket in Python, not with substr(): viewed_at is TEXT in
            # SQLite but TIMESTAMPTZ in Postgres, and substr() on a
            # timestamptz throws on Postgres, 500ing the Store endpoint
            # for every non-day period. Python bucketing also keeps
            # Eastern dates correct (the Postgres session runs in UTC).
            from collections import Counter
            ts_rows = conn.execute(
                f"""SELECT pv.viewed_at AS ts
                    FROM page_views pv{where}{store_filter}""", params
            ).fetchall()
            day_counts = Counter()
            for _r in ts_rows:
                _dt = analytics._parse_view_time(_r["ts"])
                if _dt is not None:
                    day_counts[_dt.astimezone(analytics.EASTERN).date().isoformat()] += 1
            store_daily = [{"date": d, "views": day_counts[d]} for d in sorted(day_counts)]

        book_rows = conn.execute(
            f"""SELECT sp.id, sp.title, sp.author,
                       COUNT(*) AS views,
                       COUNT(DISTINCT pv.visitor_key) AS uniques
                FROM page_views pv
                LEFT JOIN store_products sp
                  ON sp.id = pv.content_id
                  OR ('/store/book/' || sp.slug) = pv.path
                {where}{extra} pv.path LIKE '/store/book/%'
                GROUP BY sp.id, sp.title, sp.author
                ORDER BY views DESC, LOWER(COALESCE(sp.title, '')), sp.id
                LIMIT 50""", params
        ).fetchall()
        store_books = [
            {"id": r["id"], "title": r["title"] or "(unknown book)",
             "author": r["author"] or "", "views": int(r["views"] or 0),
             "unique_visitors": int(r["uniques"] or 0)}
            for r in book_rows
        ]

        path_rows = conn.execute(
            f"""SELECT pv.path AS path, COUNT(*) AS n,
                       COUNT(DISTINCT pv.visitor_key) AS uniques
                FROM page_views pv{where}{extra} (pv.path = '/store' OR pv.path LIKE '/store/%')
                GROUP BY pv.path ORDER BY n DESC LIMIT 15""", params
        ).fetchall()
        store_paths = [
            {"path": r["path"] or "(unknown)", "views": int(r["n"] or 0),
             "unique_visitors": int(r["uniques"] or 0)}
            for r in path_rows
        ]

        return {"period": normalized, "store_views": store_views,
                "store_unique_visitors": store_unique_visitors,
                "store_daily": store_daily, "store_books": store_books,
                "store_paths": store_paths}
    finally:
        conn.close()


_original_report = analytics.report


def patched_report(period, content_page=1, source_page=1, drill_path=None):
    data = _original_report(period, content_page, source_page, drill_path)
    try:
        data.update(_store_data(period))
    except Exception:
        data.setdefault("store_views", 0)
        data.setdefault("store_unique_visitors", 0)
        data.setdefault("store_daily", [])
        data.setdefault("store_books", [])
    return data


analytics.report = patched_report


@admin_required
def api_store_analytics_fixed():
    period = request.args.get("period", "30d")
    try:
        data = _store_data(period)
    except Exception:
        # A store-query failure degrades to zeros, like patched_report()
        # below — it must never 500 the Store endpoint.
        data = {"store_views": 0, "store_unique_visitors": 0,
                "store_daily": [], "store_books": [], "store_paths": []}
    try:
        base = _original_report(period, 1, 1, None)
        books_posted = base.get("store_books_posted", 0)
        books_sold = base.get("store_books_sold", 0)
    except Exception:
        books_posted = 0
        books_sold = 0
    return jsonify({"books_posted": books_posted, "books_sold": books_sold,
                    "store_views": data["store_views"],
                    "unique_visitors": data["store_unique_visitors"],
                    "top_books": data["store_books"],
                    "viewed_books": data["store_books"],
                    "store_daily": data.get("store_daily") or [],
                    "store_paths": data.get("store_paths") or []})


@admin_required
def admin_product_stats_fixed():
    """Accurate per-book counts using both content_id and canonical URL."""
    raw_ids = (request.args.get("ids") or "").strip()
    ids = []
    for value in raw_ids.split(",")[:100] if raw_ids else []:
        try:
            pid = int(value)
            if pid > 0 and pid not in ids:
                ids.append(pid)
        except (TypeError, ValueError):
            continue

    conn = get_db()
    try:
        if not ids:
            return jsonify({"stats": {}})
        placeholders = ",".join("?" for _ in ids)
        sql = """SELECT sp.id AS product_id, COUNT(*) AS views,
                         COUNT(DISTINCT pv.visitor_key) AS uniques
                  FROM page_views pv
                  JOIN store_products sp
                    ON sp.id = pv.content_id
                    OR ('/store/book/' || sp.slug) = pv.path
                  WHERE pv.is_bot = 0 AND pv.path LIKE '/store/book/%'
                    AND sp.id IN (""" + placeholders + """)
                  GROUP BY sp.id"""
        rows = conn.execute(sql, tuple(ids)).fetchall()
        stats = {str(r["product_id"]): {"views": int(r["views"] or 0),
                                         "uniques": int(r["uniques"] or 0)} for r in rows}
        return jsonify({"stats": stats})
    finally:
        conn.close()


if "api_store_analytics" in app.view_functions:
    app.view_functions["api_store_analytics"] = api_store_analytics_fixed
# admin_product_stats lives on the store blueprint, so its endpoint is
# "store.admin_product_stats", not "admin_product_stats" — the old name
# never matched and the swap silently never applied.
if "store.admin_product_stats" in app.view_functions:
    app.view_functions["store.admin_product_stats"] = admin_product_stats_fixed

# FOLLOW-UP (not folded in this pass): fold this patch into
# analytics_dashboard_v3.py so the dashboard owns the store section
# outright instead of monkey-patching view functions at import time.
