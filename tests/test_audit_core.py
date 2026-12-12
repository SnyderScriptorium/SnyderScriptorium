"""Audit-core tests for the Snyder Scriptorium website audit (2026-11-15).

Covers the DB-layer core (``insert_and_get_id`` / ``_repair_sequences``),
boot-order/schema completeness, analytics resilience, and double-boot
safety — against the real Flask application with the same throwaway
SQLite database and FakePayPal harness as ``test_membership``.

Run:  python3 tests/run_membership_tests.py
Exit code 0 = every scenario passed.
"""

import os
import sys
import tempfile
from contextlib import contextmanager

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Importing test_membership builds the throwaway DB, the app, and the
# FakePayPal harness; reuse its helpers instead of duplicating them.
from test_membership import (
    FAKE, make_member, attach_sub, add_payment, member_session, admin_session,
    check, clear_session, conn, UA, BOOK_ID, POST_ID, app,
)

import database
from database import PostgresConnection, insert_and_get_id

# Importing wsgi runs boot_app() on the real app at import time — this must
# happen BEFORE any test request is handled (Flask refuses add_url_rule
# after the first request), so it lives here at module top, not inside d03.
from wsgi import boot_app


# --- Postgres stubs (t26 pattern) ------------------------------------------

class _StubCursor:
    def __init__(self, rows=None, one=None, lastrowid=None):
        self._rows = rows or []
        self._one = one
        self._lastrowid = lastrowid
        self.sql = None

    def execute(self, sql, params=()):
        self.sql = sql

    def fetchone(self):
        return self._one

    def fetchall(self):
        return list(self._rows)

    @property
    def rowcount(self):
        return 1

    @property
    def lastrowid(self):
        return self._lastrowid


class _StubConn:
    """Bare stub connection: every INSERT reports id 7 by default.

    Pass ``one=None`` to model fetchone() returning None (a02, ON CONFLICT
    DO NOTHING); ``execute()`` is also present so the stub works both
    wrapped in PostgresConnection (a01/a02) and as a direct connection
    (d01, where app.database_get_db is patched)."""
    def __init__(self, one="SEVEN"):
        self.cursor_obj = _StubCursor(one={"id": 7} if one == "SEVEN" else one)

    def cursor(self):
        return self.cursor_obj

    def execute(self, sql, params=()):
        # Direct-connection shape: execute() returns the cursor itself.
        self.cursor_obj.sql = sql
        return self.cursor_obj

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


@contextmanager
def _postgres_mode():
    """Pretend the app is on Postgres (insert_and_get_id reads
    database.DATABASE_URL at call time)."""
    orig_url = database.DATABASE_URL
    database.DATABASE_URL = "postgresql://stub/stub"
    try:
        yield
    finally:
        database.DATABASE_URL = orig_url


@contextmanager
def _fresh_sqlite_db():
    """Point database.DATABASE at a brand-new throwaway SQLite file."""
    tmp = tempfile.mkdtemp(prefix="snyder_audit_core_")
    path = os.path.join(tmp, "scriptorium.db")
    orig_db, orig_url = database.DATABASE, database.DATABASE_URL
    database.DATABASE, database.DATABASE_URL = path, ""
    try:
        yield path
    finally:
        database.DATABASE, database.DATABASE_URL = orig_db, orig_url


# --- a01/a02: insert_and_get_id ---------------------------------------------

# The 13 lastrowid sites, with the exact INSERT strings from the code.
# store_orders appears twice (single-book checkout + cart checkout).
A01_CASES = [
    ("drafts (create)",
     "INSERT INTO drafts(title, category, content, date_created) VALUES (?, ?, ?, ?)",
     ("Audit Draft", "curations", "body", "11/15/2026 09:00 AM")),
    ("drafts (restore/copy)",
     "INSERT INTO drafts(title, category, content, date_created) VALUES (?, ?, ?, ?)",
     ("Audit Draft Copy", "curations", "body", "11/15/2026 09:00 AM")),
    ("published_posts",
     "INSERT INTO published_posts(title, category, category_name, content, date_published, access_level) VALUES (?, ?, ?, ?, ?, ?)",
     ("Audit Post", "curations", "Book Curations", "body", "11/15/2026", "public")),
    ("manuscript_books",
     "INSERT INTO manuscript_books(title, description, date_created, updated_at) VALUES (?, ?, ?, ?)",
     ("Audit Novel", "", "11/15/2026 09:00 AM", "11/15/2026 09:00 AM")),
    ("manuscript_chapters",
     "INSERT INTO manuscript_chapters(book_id, chapter_number, title, content, published, date_created, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
     (BOOK_ID, 99, "Audit Chapter", "body", 0, "11/15/2026 09:00 AM", "11/15/2026 09:00 AM")),
    ("site_sync_tokens",
     "INSERT INTO site_sync_tokens(token_hash, label, created_at, revoked) VALUES (?, ?, ?, 0)",
     ("hash-a01", "Audit", "11/15/2026 09:00 AM")),
    ("members",
     "INSERT INTO members(email, password_hash, subscription_status, date_created) VALUES (?, ?, 'pending_payment', ?)",
     ("a01@example.com", "x", "11/15/2026 09:00 AM")),
    ("pending_signups",
     "INSERT INTO pending_signups(email, password_hash, subscription_id, created_at) VALUES (?, ?, ?, ?)",
     ("a01p@example.com", "x", None, "2026-11-15T00:00:00Z")),
    ("store_images",
     "INSERT INTO store_images(data, mime, date_created) VALUES (?, ?, ?)",
     (b"\x00\x01", "image/png", "11/15/2026 09:00 AM")),
    ("store_products",
     "INSERT INTO store_products(title, slug, author, description, price_cents, format, isbn, cover_image_url, category, genre, language, fulfillment_source, fulfillment_method, stock_quantity, availability_status, condition, is_new_release, is_kw_snyder, status, publisher, publication_year, edition, condition_notes, notes, sale_type, date_created, date_updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
     ("Audit Book", "audit-core-a01", "Author", "desc", 100, "Paperback", "", "",
      "Books", "", "English", "Ingram Content Group", "Direct to Home", 1,
      "automatic", "new", 0, 0, "active", "", "", "", "", "", "one_time",
      "11/15/2026 09:00 AM", "11/15/2026 09:00 AM")),
    ("store_orders (single-book checkout)",
     "INSERT INTO store_orders (customer_name, customer_email, total_cents, payment_status, order_status, provider, provider_order_id, date_created, date_updated) VALUES (?, ?, ?, 'unpaid', 'pending', 'paypal', '', ?, ?)",
     ("", "", 100, "11/15/2026 09:00 AM", "11/15/2026 09:00 AM")),
    ("store_orders (cart checkout)",
     "INSERT INTO store_orders (customer_name, customer_email, total_cents, payment_status, order_status, provider, provider_order_id, date_created, date_updated) VALUES (?, ?, ?, 'unpaid', 'pending', 'paypal', '', ?, ?)",
     ("", "", 100, "11/15/2026 09:00 AM", "11/15/2026 09:00 AM")),
    ("find_us_events",
     "INSERT INTO find_us_events(title, date, start_time, end_time, location, address, description, website_url, image_url, is_active, is_featured, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)",
     ("Audit Event", "2026-12-01", "", "", "", "", "", "", "", 1, 0)),
]


def a01_insert_and_get_id(client):
    """Every lastrowid site goes through the ONE id mechanism: on the
    Postgres stub it appends RETURNING id and returns 7; on SQLite it
    returns a real id. The old hardcoded RETURNING-allowlist is deleted
    and is NOT tested for."""
    check("a01 13 sites", len(A01_CASES) == 13, str(len(A01_CASES)))
    with _postgres_mode():
        for name, sql, params in A01_CASES:
            stub = _StubConn()
            pg = PostgresConnection(stub)
            got = insert_and_get_id(pg, sql, params)
            check("a01 RETURNING id: %s" % name, "RETURNING id" in (stub.cursor_obj.sql or ""),
                  stub.cursor_obj.sql)
            check("a01 insert id 7: %s" % name, got == 7, str(got))
    # SQLite path: the same INSERTs against the real temp DB return real ids.
    c = conn()
    try:
        for name, sql, params in A01_CASES:
            got = insert_and_get_id(c, sql, params)
            check("a01 sqlite real id: %s" % name,
                  isinstance(got, int) and got > 0, str(got))
    finally:
        c.rollback()
        c.close()


def a02_insert_conflict_returns_none(client):
    """insert_and_get_id with fetchone() None (ON CONFLICT DO NOTHING)
    returns None without raising."""
    with _postgres_mode():
        stub = _StubConn(one=None)
        pg = PostgresConnection(stub)
        got = insert_and_get_id(
            pg,
            "INSERT INTO pending_signups(email, password_hash, subscription_id, created_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(email) DO NOTHING",
            ("a02@example.com", "x", None, "2026-11-15T00:00:00Z"))
        check("a02 conflict -> None", got is None, str(got))


# --- b01/b02/b03: abort resilience -------------------------------------------

class _AbortConn:
    """Models a Postgres connection whose transaction aborts on the first
    failed statement and stays aborted until a ROLLBACK (or rollback())."""
    def __init__(self, tables=(), fail_table=None):
        self.tables = list(tables)
        self.fail_table = fail_table
        self.attempts = []  # (sql, params) for every execute()
        self.rollbacks = 0
        self.aborted = False

    def execute(self, sql, params=()):
        self.attempts.append((sql, params))
        upper = sql.strip().upper()
        if self.aborted and not upper.startswith("ROLLBACK"):
            raise RuntimeError("current transaction is aborted")
        if upper.startswith("ROLLBACK"):
            self.aborted = False
            self.rollbacks += 1
            return _StubCursor()
        if "information_schema" in sql:
            return _StubCursor(rows=[{"table_name": t} for t in self.tables])
        if "setval" in sql and params and params[0] == self.fail_table:
            self.aborted = True
            raise RuntimeError("setval boom on %s" % self.fail_table)
        return _StubCursor()

    def commit(self):
        if self.aborted:
            raise RuntimeError("cannot commit an aborted transaction")

    def rollback(self):
        self.aborted = False
        self.rollbacks += 1

    def close(self):
        pass


def b01_repair_sequences_survives_bad_table(client):
    """_repair_sequences with the 2nd table's setval raising: the remaining
    tables are still attempted, a rollback (savepoint) was used, and the
    connection is not left poisoned."""
    tables = ["store_categories", "store_products", "store_orders", "store_images"]
    stub = _AbortConn(tables=tables, fail_table="store_products")
    with _postgres_mode():
        database._repair_sequences(stub)
    setvals = [(s, p) for (s, p) in stub.attempts if "setval" in s]
    check("b01 all tables attempted", [p[0] for (_, p) in setvals] == tables,
          str(setvals))
    check("b01 savepoint rollback used", stub.rollbacks >= 1, str(stub.rollbacks))
    check("b01 not poisoned", stub.aborted is False, "still aborted")
    stub.execute("SELECT 1")
    check("b01 executes after repair", True)


class _CheckoutAbortConn:
    """Wraps the real SQLite connection; the store_order_items INSERT raises."""
    def __init__(self, real):
        self._real = real
        self.commits = 0
        self.rollbacks = 0

    def execute(self, sql, params=()):
        if "INSERT INTO store_order_items" in sql:
            raise RuntimeError("store_order_items insert boom")
        return self._real.execute(sql, params)

    def commit(self):
        self.commits += 1
        return self._real.commit()

    def rollback(self):
        self.rollbacks += 1
        return self._real.rollback()

    def close(self):
        return self._real.close()


def b02_checkout_items_failure_rolls_back(client):
    """Cart checkout whose store_order_items INSERT raises: the order is
    rolled back (store.py wraps checkout in database.db_transaction, so
    the rollback comes from the code itself) and never committed."""
    import store as store_module
    c = conn()
    cur = c.execute(
        "INSERT INTO store_products(title, slug, author, price_cents, stock_quantity, status, date_created, date_updated) "
        "VALUES ('Audit Checkout Book', 'audit-core-b02', 'Author', 1000, 1, 'active', '11/15/2026 09:00 AM', '11/15/2026 09:00 AM')")
    pid = cur.lastrowid
    c.commit()
    c.close()
    real = conn()
    stub = _CheckoutAbortConn(real)
    orig_get_db = store_module.get_db
    orig_configured = store_module.paypal_configured
    store_module.get_db = lambda: stub
    store_module.paypal_configured = lambda: True
    try:
        with client.session_transaction() as sess:
            sess["store_cart"] = {str(pid): 1}
        raised = None
        try:
            r = client.post("/api/store/cart/checkout", headers=UA)
        except Exception as exc:  # noqa: BLE001 - TESTING=True re-raises
            raised = exc
            r = None
        check("b02 checkout fails loudly", raised is not None or (r is not None and r.status_code >= 500),
              "raised=%r status=%s" % (raised, r.status_code if r else None))
        check("b02 order never committed", stub.commits == 0, "commits=%d" % stub.commits)
        check("b02 rollback called", stub.rollbacks >= 1, "rollbacks=%d" % stub.rollbacks)
        fresh = conn()
        try:
            n = fresh.execute("SELECT COUNT(*) AS n FROM store_orders").fetchone()
            check("b02 no order row persisted", dict(n)["n"] == 0, str(dict(n)))
        finally:
            fresh.close()
    finally:
        store_module.get_db = orig_get_db
        store_module.paypal_configured = orig_configured
        try:
            real.close()
        except Exception:
            pass


class _TrackerFailConn:
    """Wraps the real connection; the page_views INSERT raises."""
    def __init__(self, real):
        self._real = real

    def execute(self, sql, params=()):
        if "INSERT INTO page_views" in sql:
            raise RuntimeError("tracker insert boom")
        return self._real.execute(sql, params)

    def commit(self):
        return self._real.commit()

    def rollback(self):
        return self._real.rollback()

    def close(self):
        return self._real.close()


def b03_tracker_failure_never_breaks_store(client):
    """A failing tracker write must never break a page: GET /store is 200
    even when the page_views INSERT raises."""
    import canonical_analytics_tracker as tracker_module
    real_get_db = tracker_module.get_db
    tracker_module.get_db = lambda: _TrackerFailConn(real_get_db())
    try:
        r = client.get("/store", headers=UA)
        check("b03 store still 200", r.status_code == 200, "status=%s" % r.status_code)
    finally:
        tracker_module.get_db = real_get_db


# --- c01/c02/c03: fresh-DB schema --------------------------------------------

EXPECTED_TABLES = {
    # init_db
    "drafts", "published_posts", "manuscript_books", "manuscript_chapters",
    "members", "subscriptions", "inbox_messages", "site_content",
    "page_views", "find_us_events", "blocked_senders", "push_subscriptions",
    "email_subscribers", "site_sync_tokens", "member_payments",
    "paypal_webhook_events", "pending_signups",
    # store
    "store_categories", "store_products", "store_orders", "store_order_items",
    "store_product_images", "store_images",
    # reviews
    "store_reviews", "store_review_tokens",
    # draft guard
    "draft_save_requests",
}


def _build_fresh_db():
    from database import init_db
    from store import ensure_store_tables
    from store_reviews import ensure_review_tables
    import draft_request_guard
    init_db()
    ensure_store_tables()
    ensure_review_tables()
    draft_request_guard.ensure_table()


def c01_all_tables_exist(client):
    """Fresh temp DB: init_db + store + reviews + draft guard create all
    26 tables."""
    check("c01 26 tables expected", len(EXPECTED_TABLES) == 26, str(len(EXPECTED_TABLES)))
    with _fresh_sqlite_db():
        _build_fresh_db()
        c = conn()
        try:
            rows = c.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            names = {r["name"] for r in rows}
        finally:
            c.close()
        missing = sorted(EXPECTED_TABLES - names)
        check("c01 all tables exist", not missing, "missing=%s" % missing)


def c02_late_added_columns_exist(client):
    """Fresh temp DB: the late-added columns are present via PRAGMA."""
    wanted = {
        "members": {"paid_through_at"},
        "page_views": {"member_id", "access_result"},
        "store_products": {"sale_type"},
        "store_orders": {"tracking_number"},
    }
    with _fresh_sqlite_db():
        _build_fresh_db()
        c = conn()
        try:
            for table, cols in wanted.items():
                rows = c.execute("PRAGMA table_info(%s)" % table).fetchall()
                names = {r["name"] for r in rows}
                missing = sorted(cols - names)
                check("c02 %s columns" % table, not missing, "missing=%s" % missing)
        finally:
            c.close()


def c03_init_db_twice_no_duplicates(client):
    """Ordinary startup is seed-free; explicit maintenance seeds only once."""
    with _fresh_sqlite_db():
        from database import init_db
        init_db()
        c = conn()
        try:
            row = c.execute("SELECT COUNT(*) AS n FROM site_content").fetchone()
            check("c03 ordinary startup does not seed content", dict(row)["n"] == 0, str(dict(row)))
        finally:
            c.close()
        init_db(allow_maintenance=True)
        init_db(allow_maintenance=True)
        c = conn()
        try:
            for key in ("about_content", "member_read_tracking_since"):
                row = c.execute(
                    "SELECT COUNT(*) AS n FROM site_content WHERE key = ?", (key,)).fetchone()
                check("c03 %s seeded once" % key, dict(row)["n"] == 1, str(dict(row)))
        finally:
            c.close()


# --- d01/d02: Postgres-stub HTTP flows ---------------------------------------

def d01_site_sync_token_postgres_stub(client):
    """As admin, POST /api/site-sync/tokens against the Postgres stub:
    201, id 7, and a token is returned."""
    import app as app_module
    stub = _StubConn()
    # The stub cursor reports id 7 both via lastrowid (what
    # mint_site_sync_token reads today) and via fetchone() RETURNING id.
    stub.cursor_obj = _StubCursor(one={"id": 7}, lastrowid=7)
    orig = app_module.database_get_db
    app_module.database_get_db = lambda: stub
    try:
        admin_session(client)
        r = client.post("/api/site-sync/tokens", json={"label": "ScriptSmith"}, headers=UA)
        check("d01 token minted", r.status_code == 201, "status=%s body=%s" % (r.status_code, r.get_data(as_text=True)))
        data = r.get_json()
        check("d01 id is 7", data.get("id") == 7, str(data))
        check("d01 token returned", bool(data.get("token")), str(data))
    finally:
        app_module.database_get_db = orig


def d02_signup_postgres_stub(client):
    """POST /kwsnyderwriting/signup-subscribe with the Postgres stub
    (t27 pattern: lastrowid None on the pending_signups INSERT, recovered
    by email lookup) still reaches the fake PayPal approval URL."""
    import pending_signups

    class _CursorProxy:
        def __init__(self, real, force_none):
            self._real = real
            self._force_none = force_none

        @property
        def lastrowid(self):
            return None if self._force_none else self._real.lastrowid

        @property
        def rowcount(self):
            return self._real.rowcount

        def fetchone(self):
            return self._real.fetchone()

        def fetchall(self):
            return self._real.fetchall()

        def __iter__(self):
            return iter(self._real)

    class _ConnProxy:
        def __init__(self, real):
            self._real = real

        def execute(self, sql, params=()):
            force_none = sql.strip().upper().startswith("INSERT INTO PENDING_SIGNUPS")
            return _CursorProxy(self._real.execute(sql, params), force_none)

        def commit(self):
            return self._real.commit()

        def rollback(self):
            return self._real.rollback()

        def close(self):
            return self._real.close()

    real_get_db = pending_signups.get_db
    pending_signups.get_db = lambda: _ConnProxy(real_get_db())
    try:
        clear_session(client)
        r = client.post("/kwsnyderwriting/signup-subscribe",
                        data={"email": "d02@example.com", "password": "password123", "terms_agreed": "yes"}, headers=UA)
        check("d02 to paypal", r.status_code == 302 and "paypal.test/approve" in (r.headers.get("Location") or ""),
              "status=%s loc=%s" % (r.status_code, r.headers.get("Location")))
    finally:
        pending_signups.get_db = real_get_db


def d03_double_registration(client):
    """Call the boot registration sequence twice on the same app: no
    AssertionError, identical blueprints and view-function sets.

    Runs on a FRESH Flask app, exactly like the sandbox double-boot
    simulation: the shared test app has already handled requests, and
    Flask refuses add_url_rule after the first request, so re-registering
    on it would fail for an unrelated reason. The sequence under test is
    the same boot_app() wsgi.py and post_worker_init both run."""
    from flask import Flask
    fresh = Flask("audit_double_boot")
    fresh.config.update(TESTING=True, SECRET_KEY="test-secret")
    boot_app(fresh)
    before_views = dict(fresh.view_functions)
    before_blueprints = set(fresh.blueprints)
    before_before = {k: list(v) for k, v in (fresh.before_request_funcs or {}).items()}
    before_after = {k: list(v) for k, v in (fresh.after_request_funcs or {}).items()}
    boot_app(fresh)
    after_views = dict(fresh.view_functions)
    check("d03 analytics endpoint survives", "analytics_removed" in after_views)
    check("d03 view functions identical",
          set(before_views) == set(after_views)
          and all(before_views[k] is after_views[k] for k in before_views),
          "before=%d after=%d" % (len(before_views), len(after_views)))
    check("d03 blueprints identical", set(fresh.blueprints) == before_blueprints,
          str(set(fresh.blueprints) ^ before_blueprints))
    check("d03 before_request handlers identical",
          {k: list(v) for k, v in (fresh.before_request_funcs or {}).items()} == before_before,
          "before_request funcs changed on second boot")
    check("d03 after_request handlers identical",
          {k: list(v) for k, v in (fresh.after_request_funcs or {}).items()} == before_after,
          "after_request funcs changed on second boot")


TESTS = [
    a01_insert_and_get_id, a02_insert_conflict_returns_none,
    b01_repair_sequences_survives_bad_table, b02_checkout_items_failure_rolls_back,
    b03_tracker_failure_never_breaks_store,
    c01_all_tables_exist, c02_late_added_columns_exist, c03_init_db_twice_no_duplicates,
    d01_site_sync_token_postgres_stub, d02_signup_postgres_stub, d03_double_registration,
]


def main():
    client = app.test_client()
    passed, failed = 0, []
    for fn in TESTS:
        # Same per-test reset as test_membership: no leaked session or
        # FakePayPal state from a failing test into the next one.
        FAKE.reset()
        clear_session(client)
        try:
            fn(client)
            passed += 1
            print("PASS %s" % fn.__name__)
        except Exception as exc:  # noqa: BLE001 - report and continue
            failed.append((fn.__name__, str(exc)))
            print("FAIL %s: %s" % (fn.__name__, exc))
    print("\n%d passed, %d failed" % (passed, len(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
