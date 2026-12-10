"""Bot-filtering tests for visitor analytics (Dec 2026 work).

Covers: widened bot user-agent detection at write time, user_agent storage
on human rows, the boot-time historical reclassify (spam referrers and
abusive visitor keys), and human-only counts in the dashboard report and
the front-page visitor counter.

Run:  python3 tests/test_analytics_bots.py
Exit code 0 = every scenario passed.
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_membership import conn, check, admin_session, app  # noqa: F401,E402
from wsgi import boot_app  # noqa: E402

boot_app(app)
client = app.test_client()

HUMAN_UA = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"}
BOT_UAS = [
    "python-requests/2.31.0",
    "curl/8.4.0",
    "Go-http-client/2.0",
    "okhttp/4.12.0",
    "Apache-HttpClient/4.5.14 (Java/17.0.8)",
    "node-fetch/1.0 (+https://github.com/bitinn/node-fetch)",
    "Scrapy/2.11.0 (+https://scrapy.org)",
]


def _count(sql, params=()):
    c = conn()
    try:
        return dict(c.execute(sql, params).fetchone())["n"]
    finally:
        c.close()


def main():
    # 1. Newly detected bot agents never reach page_views.
    before = _count("SELECT COUNT(*) AS n FROM page_views")
    for ua in BOT_UAS:
        r = client.get("/about", headers={"User-Agent": ua})
        assert r.status_code == 200, (ua, r.status_code)
    after = _count("SELECT COUNT(*) AS n FROM page_views")
    check("script/scraper agents not recorded", after == before, "before=%d after=%d" % (before, after))

    # 2. A human browser view is recorded with its user agent, is_bot = 0.
    r = client.get("/about", headers=HUMAN_UA)
    assert r.status_code == 200
    c = conn()
    try:
        row = dict(c.execute(
            "SELECT user_agent, is_bot FROM page_views WHERE path = '/about' ORDER BY id DESC LIMIT 1"
        ).fetchone())
    finally:
        c.close()
    check("human view recorded with UA, not flagged",
          row["is_bot"] == 0 and "iPhone" in row["user_agent"], str(row))

    # 3. Historical reclassify: spam-referrer rows and abusive visitor keys
    #    get flagged is_bot = 1 by the boot-time pass.
    c = conn()
    try:
        c.execute("INSERT INTO page_views(path, visitor_key, referrer) VALUES ('/x-old', 'spamkey1', 'https://semalt.com/')")
        for i in range(150):
            c.execute("INSERT INTO page_views(path, visitor_key, viewed_at) VALUES ('/y-old', 'abusekey1', '2026-11-02T10:00:00+00:00')")
        c.commit()
    finally:
        c.close()
    import canonical_analytics_tracker as tracker
    app._bot_reclassify_done = False
    tracker.run_bot_reclassify(app)
    check("spam-referrer history flagged",
          _count("SELECT COUNT(*) AS n FROM page_views WHERE visitor_key = 'spamkey1' AND is_bot = 1") == 1, "")
    check("abusive visitor key flagged",
          _count("SELECT COUNT(*) AS n FROM page_views WHERE visitor_key = 'abusekey1' AND is_bot = 1") == 150, "")
    check("human row stays unflagged",
          _count("SELECT COUNT(*) AS n FROM page_views WHERE path = '/about' AND is_bot = 0") >= 1, "")

    # 4. The dashboard report counts humans only.
    import analytics_dashboard_v3 as dash
    data = dash._report_uncached("all", 1, 1, None)
    c = conn()
    try:
        human_total = dict(c.execute("SELECT COUNT(*) AS n FROM page_views WHERE is_bot = 0").fetchone())["n"]
    finally:
        c.close()
    check("report total excludes flagged bots",
          data["total_views"] == human_total,
          "report=%d human=%d" % (data["total_views"], human_total))

    # 5. Front-page visitor counter is human-only.
    admin_session(client)
    r = client.get("/api/visitor-count")
    assert r.status_code == 200
    human_uniques = _count("SELECT COUNT(DISTINCT visitor_key) AS n FROM page_views WHERE is_bot = 0 AND visitor_key IS NOT NULL AND visitor_key <> ''")
    check("visitor counter excludes flagged bots",
          r.get_json()["visitors"] == human_uniques,
          "counter=%s human=%d" % (r.get_json(), human_uniques))


if __name__ == "__main__":
    main()
    print("all analytics-bot checks passed")
