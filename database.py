import os
import re
import sqlite3
from datetime import datetime, timezone

DATABASE = os.path.join(os.path.abspath(os.path.dirname(__file__)), "scriptorium.db")
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()


def _ensure_database_url():
    """Fail fast when production is missing its database URL.

    On Render (RENDER is set automatically on every Render service), a missing
    DATABASE_URL must be a loud startup error -- never a silent fall back to a
    local SQLite file, which would serve the live site from an empty database.
    Local development (no RENDER in the environment) keeps the SQLite fallback.
    """
    if os.environ.get("RENDER") and not DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL is not set. On Render this must be configured as an "
            "environment variable; refusing to start rather than silently "
            "falling back to SQLite."
        )


class PostgresCursor:
    def __init__(self, cursor):
        self._cursor = cursor
        self._lastrowid = None

    @property
    def lastrowid(self):
        return self._lastrowid

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor)


class PostgresConnection:
    """Thin psycopg adapter: ONE mechanical rule — translate ``?`` placeholders
    to psycopg's ``%s`` (and escape literal ``%``).

    It deliberately does NOT rewrite SQL for id handling. The old version
    appended ``RETURNING id`` to INSERTs into a hardcoded table list; that
    list failed twice the same way (pending_signups, Nov 6; store_images —
    ``"%d" % None`` → TypeError → 500 on every DB-backed image save) because
    the contract "this INSERT's id is needed" lived far from the call site
    and was invisible to the author of a new INSERT. Id retrieval is now
    explicit at the call site via :func:`insert_and_get_id`.
    """

    def __init__(self, connection):
        self._connection = connection

    def _translate(self, sql):
        """Translate the application's SQLite-style placeholders for psycopg.

        The application uses '?' parameters so the same SQL works with SQLite
        and PostgreSQL. Psycopg also uses '%' for its own placeholders, which
        means literal percent signs in SQL (especially LIKE patterns) must be
        escaped as '%%'. Preserve real psycopg placeholders while escaping
        literal percent signs, then translate '?' to '%s'.
        """
        escaped = re.sub(r"%(?![sbt%])", "%%", sql)
        return escaped.replace("?", "%s")

    def execute(self, sql, params=()):
        normalized = sql.strip()
        upper = normalized.upper()

        if upper.startswith("PRAGMA TABLE_INFO("):
            table = normalized[normalized.find("(") + 1:normalized.rfind(")")].strip().strip('"')
            cursor = self._connection.cursor()
            cursor.execute(
                "SELECT column_name AS name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position",
                (table,),
            )
            return PostgresCursor(cursor)

        translated = self._translate(sql)
        cursor = self._connection.cursor()
        cursor.execute(translated, params)
        return PostgresCursor(cursor)

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()


def using_postgres():
    return bool(DATABASE_URL)


def get_db():
    _ensure_database_url()
    if not using_postgres():
        conn = sqlite3.connect(DATABASE)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    import psycopg
    from psycopg.rows import dict_row
    # Fail fast instead of hanging the worker forever if the database stalls:
    # 10s to establish the connection, 30s max per statement. A stuck query
    # raises loudly instead of wedging a gunicorn worker indefinitely.
    conn = psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=10)
    conn.execute("SET TIME ZONE 'UTC'")
    conn.execute("SET statement_timeout = '30s'")
    return PostgresConnection(conn)


def insert_and_get_id(conn, sql, params=()):
    """Insert one row and return its ``id`` — THE one core id mechanism.

    Every call site that needs the new row's id uses this instead of reading
    ``cursor.lastrowid`` (which is ``None`` on Postgres unless the INSERT
    carries ``RETURNING id``). On Postgres the helper appends ``RETURNING id``
    to the statement and fetches it; on SQLite it returns ``lastrowid``.
    Returns ``None`` when the INSERT inserted no row (e.g. ``ON CONFLICT DO
    NOTHING`` matched) — callers that cannot proceed with ``None`` must
    handle that explicitly instead of passing it on as a foreign key.
    """
    if using_postgres():
        statement = sql.rstrip().rstrip(";")
        if "RETURNING" not in statement.upper():
            statement += " RETURNING id"
        cur = conn.execute(statement, params)
        row = cur.fetchone()
        return row["id"] if row else None
    cur = conn.execute(sql, params)
    return cur.lastrowid


def db_transaction(conn):
    """Context manager: commit on success, roll back on any failure.

    Postgres aborts the whole transaction on the first failed statement, so
    a caught error must never leave the connection in an aborted state for
    the next statement to trip over. Use this for every multi-statement
    flow; never swallow a DB error and keep using the same connection.
    """
    from contextlib import contextmanager

    @contextmanager
    def _transaction(connection):
        try:
            yield connection
            connection.commit()
        except Exception:
            try:
                connection.rollback()
            except Exception:
                pass
            raise

    return _transaction(conn)


def _normalize_legacy_data(conn):
    conn.execute(
        "UPDATE published_posts SET category = 'kwsnyderwriting', "
        "category_name = 'K. W. Snyder Writing', access_level = 'members' "
        "WHERE LOWER(COALESCE(category, '')) = 'journal' "
        "OR LOWER(COALESCE(category_name, '')) = 'journal'"
    )
    conn.execute("UPDATE drafts SET category = 'kwsnyderwriting' WHERE LOWER(COALESCE(category, '')) = 'journal'")
    conn.execute("UPDATE page_views SET category = 'kwsnyderwriting' WHERE LOWER(COALESCE(category, '')) = 'journal'")


def _move_writing_posts_to_journalism(conn):
    """One-time owner-requested move (2026-12-22), recorded so it never reruns.

    Published K. W. Snyder Writing posts become Journalism. access_level is left
    alone, so a members-only post stays off the public site.
    """
    marker = "kw_posts_moved_to_journalism"
    if conn.execute("SELECT 1 FROM site_content WHERE key = ?", (marker,)).fetchone():
        return
    conn.execute(
        "UPDATE published_posts SET category = 'journalism', category_name = 'Journalism' "
        "WHERE category = 'kwsnyderwriting'"
    )
    conn.execute(
        "INSERT INTO site_content(key,value,updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO NOTHING",
        (marker, "done", datetime.now(timezone.utc).isoformat()),
    )


def _sort_curiosity_cabinet(conn):
    """One-time owner-requested sort (2026-12-22), recorded so it never reruns.

    Posts start as Miscellaneous; these three existing entries are the
    environmental ones (American Bittern, Save Water for the Tech, extinct plants).
    """
    marker = "curiosity_cabinet_first_sort"
    if conn.execute("SELECT 1 FROM site_content WHERE key = ?", (marker,)).fetchone():
        return
    conn.execute(
        "UPDATE published_posts SET cabinet_section = 'environmental' "
        "WHERE category = 'curiosity' AND id IN (13, 42, 62)"
    )
    conn.execute(
        "INSERT INTO site_content(key,value,updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO NOTHING",
        (marker, "done", datetime.now(timezone.utc).isoformat()),
    )


def _install_access_triggers(conn):
    if using_postgres():
        conn.execute(
            """CREATE OR REPLACE FUNCTION force_kw_members_access() RETURNS trigger AS $$
            BEGIN
                IF NEW.category IN ('kwsnyderwriting','kw_short_stories','kw_poems','kw_vignettes')
                THEN NEW.access_level := 'members';
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql"""
        )
        conn.execute("DROP TRIGGER IF EXISTS trg_force_kw_members_access ON published_posts")
        conn.execute(
            """CREATE TRIGGER trg_force_kw_members_access
            BEFORE INSERT OR UPDATE OF category, access_level ON published_posts
            FOR EACH ROW EXECUTE FUNCTION force_kw_members_access()"""
        )
    else:
        conn.execute("DROP TRIGGER IF EXISTS trg_force_kw_members_access_insert")
        conn.execute("DROP TRIGGER IF EXISTS trg_force_kw_members_access_update")
        conn.execute(
            """CREATE TRIGGER trg_force_kw_members_access_insert
            AFTER INSERT ON published_posts
            WHEN NEW.category IN ('kwsnyderwriting','kw_short_stories','kw_poems','kw_vignettes')
            AND NEW.access_level != 'members'
            BEGIN UPDATE published_posts SET access_level='members' WHERE id=NEW.id; END"""
        )
        conn.execute(
            """CREATE TRIGGER trg_force_kw_members_access_update
            AFTER UPDATE OF category, access_level ON published_posts
            WHEN NEW.category IN ('kwsnyderwriting','kw_short_stories','kw_poems','kw_vignettes')
            AND NEW.access_level != 'members'
            BEGIN UPDATE published_posts SET access_level='members' WHERE id=NEW.id; END"""
        )


def _log_phase(message):
    """Startup-phase logging so a slow/hung boot is visible in Render logs."""
    print(f"[init_db] {message}", flush=True)


def _repair_sequences(conn):
    """Reset any stale PostgreSQL serial sequences to MAX(id).

    Bulk inserts and manual ID assignments can leave a sequence behind the
    table's actual max ID, causing duplicate-key errors on the next insert
    that get misreported as other problems (e.g. 'slug already exists').
    This is a fast metadata-only repair: one query per table.
    SQLite (AUTOINCREMENT) manages this itself; skip it there.

    CORE RULES (audit 2026-11-15 — the old version broke boot):
    - The table list is DERIVED from information_schema (tables whose ``id``
      column is backed by a sequence), never hardcoded. The old hardcoded
      list included ``email_subscribers``, which has no ``id`` column at all:
      its setval raised ``UndefinedColumn``, the per-table ``except: pass``
      swallowed it, and the poisoned transaction then failed every later
      statement — and ``init_db``'s final commit silently rolled back, so
      NO schema shipped via init_db landed on live after 2026-10-16 while
      the boot log claimed success.
    - Each table runs inside its own SAVEPOINT, rolled back on failure, so
      one bad table can never poison the others or the caller's transaction.
    - Empty tables use the 3-argument setval so the first real row gets
      id 1, not id 2.
    - Best-effort: this must never raise and never prevent boot.
    """
    if not using_postgres():
        return
    try:
        rows = conn.execute(
            "SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name = 'id' "
            "AND column_default LIKE '%nextval%' ORDER BY table_name"
        ).fetchall()
        tables = [row["table_name"] for row in rows]
    except Exception:
        return
    for table in tables:
        try:
            conn.execute("SAVEPOINT repair_seq")
            try:
                conn.execute(
                    "SELECT setval(pg_get_serial_sequence(%s, 'id'), "
                    "COALESCE((SELECT MAX(id) FROM "
                    + table + "), 1), "
                    "(SELECT MAX(id) FROM " + table + ") IS NOT NULL)"
                    , (table,),
                )
                conn.execute("RELEASE SAVEPOINT repair_seq")
            except Exception:
                try:
                    conn.execute("ROLLBACK TO SAVEPOINT repair_seq")
                except Exception:
                    pass
                try:
                    conn.execute("RELEASE SAVEPOINT repair_seq")
                except Exception:
                    pass
        except Exception:
            # If even the savepoint itself fails, move on; never block boot.
            pass
    # Performance: index for the admin book-list view stats query.
    # Without this, every admin page load scans all page_views.
    # Same savepoint discipline as the setvals: a failure here must not
    # poison the caller's transaction.
    try:
        conn.execute("SAVEPOINT repair_index")
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_page_views_store_book "
                "ON page_views (page_type, category, content_id)"
            )
            conn.execute("RELEASE SAVEPOINT repair_index")
        except Exception:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT repair_index")
            except Exception:
                pass
            try:
                conn.execute("RELEASE SAVEPOINT repair_index")
            except Exception:
                pass
    except Exception:
        pass


def init_db(*, allow_maintenance=False):
    """Ensure the schema exists. Called once per gunicorn worker at boot.

    Ordinary startup runs schema setup only. Historical migration, default
    content seeding and sequence repair require an explicit maintenance run.
    """
    import time

    _ensure_database_url()
    _log_phase("starting schema check")
    start = time.monotonic()
    conn = get_db()
    try:
        if using_postgres():
            # Serialize migrations across gunicorn workers. With 2+ workers
            # booting at once, concurrent DDL on the same tables can deadlock,
            # abort a worker's boot, and take down the whole deploy (gunicorn
            # shuts down if any worker fails to boot). The advisory lock is
            # session-scoped and releases automatically when this connection
            # closes in the finally block below.
            _log_phase("acquiring advisory lock")
            conn.execute("SELECT pg_advisory_lock(hashtext('snyderscriptorium_init_db'))")
            # Don't wait forever on a table lock held by a live request:
            # fail loudly instead of hanging the boot.
            conn.execute("SET lock_timeout = '10s'")
            _log_phase("ensuring tables")
            statements = [
                "CREATE TABLE IF NOT EXISTS drafts (id BIGSERIAL PRIMARY KEY,title TEXT NOT NULL,category TEXT NOT NULL,content TEXT NOT NULL,date_created TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS published_posts (id BIGSERIAL PRIMARY KEY,title TEXT NOT NULL,category TEXT NOT NULL,category_name TEXT NOT NULL,content TEXT NOT NULL,date_published TEXT NOT NULL,access_level TEXT NOT NULL DEFAULT 'public')",
                "CREATE TABLE IF NOT EXISTS manuscript_books (id BIGSERIAL PRIMARY KEY,title TEXT NOT NULL,description TEXT DEFAULT '',date_created TEXT NOT NULL,updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP::text,access_level TEXT NOT NULL DEFAULT 'members')",
                "CREATE TABLE IF NOT EXISTS manuscript_chapters (id BIGSERIAL PRIMARY KEY,book_id BIGINT NOT NULL REFERENCES manuscript_books(id) ON DELETE CASCADE,chapter_number INTEGER NOT NULL,title TEXT NOT NULL,content TEXT NOT NULL,date_created TEXT NOT NULL,updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP::text,published INTEGER NOT NULL DEFAULT 0,UNIQUE(book_id, chapter_number))",
                "CREATE TABLE IF NOT EXISTS members (id BIGSERIAL PRIMARY KEY,email TEXT UNIQUE NOT NULL,password_hash TEXT NOT NULL,subscription_status TEXT NOT NULL DEFAULT 'inactive',date_created TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'active',blocked_at TIMESTAMPTZ)",
                "CREATE TABLE IF NOT EXISTS subscriptions (id BIGSERIAL PRIMARY KEY,member_id BIGINT NOT NULL REFERENCES members(id) ON DELETE CASCADE,provider TEXT,subscription_id TEXT,status TEXT NOT NULL DEFAULT 'inactive',date_started TEXT,date_ends TEXT)",
                "CREATE TABLE IF NOT EXISTS inbox_messages (id BIGSERIAL PRIMARY KEY,message_type TEXT NOT NULL DEFAULT 'contact',name TEXT NOT NULL DEFAULT '',email TEXT NOT NULL DEFAULT '',subject TEXT NOT NULL DEFAULT '',message TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'new',is_read INTEGER NOT NULL DEFAULT 0,post_id BIGINT,book_id BIGINT,chapter_id BIGINT,member_id BIGINT,created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)",
                "CREATE TABLE IF NOT EXISTS site_content (key TEXT PRIMARY KEY,value TEXT NOT NULL DEFAULT '',updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP::text)",
                "CREATE TABLE IF NOT EXISTS page_views (id BIGSERIAL PRIMARY KEY,path TEXT NOT NULL,page_type TEXT NOT NULL DEFAULT 'page',content_id BIGINT,category TEXT,viewed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,visitor_key TEXT,referrer TEXT,traffic_source TEXT,classified INTEGER NOT NULL DEFAULT 0,user_agent TEXT NOT NULL DEFAULT '',is_bot INTEGER NOT NULL DEFAULT 0)",
                "CREATE TABLE IF NOT EXISTS find_us_events (id BIGSERIAL PRIMARY KEY,title TEXT NOT NULL,date TEXT NOT NULL,start_time TEXT NOT NULL DEFAULT '',end_time TEXT NOT NULL DEFAULT '',location TEXT NOT NULL DEFAULT '',address TEXT NOT NULL DEFAULT '',description TEXT NOT NULL DEFAULT '',website_url TEXT NOT NULL DEFAULT '',image_url TEXT NOT NULL DEFAULT '',is_active INTEGER NOT NULL DEFAULT 1,is_featured INTEGER NOT NULL DEFAULT 0,created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)",
                "CREATE TABLE IF NOT EXISTS blocked_senders (email TEXT PRIMARY KEY,created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)",
                "CREATE TABLE IF NOT EXISTS push_subscriptions (endpoint TEXT PRIMARY KEY,p256dh TEXT NOT NULL,auth TEXT NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)",
                "CREATE TABLE IF NOT EXISTS email_subscribers (email TEXT PRIMARY KEY,subscribed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,active INTEGER NOT NULL DEFAULT 1)",
                "CREATE TABLE IF NOT EXISTS site_sync_tokens (id BIGSERIAL PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, label TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, last_used_at TEXT, revoked INTEGER NOT NULL DEFAULT 0)",
                "CREATE TABLE IF NOT EXISTS member_payments (id BIGSERIAL PRIMARY KEY, member_id BIGINT NOT NULL REFERENCES members(id) ON DELETE CASCADE, subscription_id TEXT, paypal_transaction_id TEXT UNIQUE, amount TEXT NOT NULL DEFAULT '', currency TEXT NOT NULL DEFAULT 'USD', status TEXT NOT NULL DEFAULT 'verified', event_type TEXT NOT NULL DEFAULT '', period_start TEXT, period_end TEXT, source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '')",
                "CREATE TABLE IF NOT EXISTS paypal_webhook_events (id BIGSERIAL PRIMARY KEY, paypal_event_id TEXT UNIQUE NOT NULL, event_type TEXT NOT NULL DEFAULT '', subscription_id TEXT, received_at TEXT NOT NULL DEFAULT '', processed INTEGER NOT NULL DEFAULT 1)",
                "CREATE TABLE IF NOT EXISTS pending_signups (id BIGSERIAL PRIMARY KEY,email TEXT UNIQUE NOT NULL,password_hash TEXT NOT NULL,subscription_id TEXT,created_at TEXT NOT NULL DEFAULT '')",
            ]
            for statement in statements:
                conn.execute(statement)
            _log_phase("ensuring columns")
            for statement in [
                "ALTER TABLE members ADD COLUMN IF NOT EXISTS subscription_status TEXT NOT NULL DEFAULT 'inactive'",
                "ALTER TABLE members ADD COLUMN IF NOT EXISTS date_created TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE members ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active'",
                "ALTER TABLE members ADD COLUMN IF NOT EXISTS blocked_at TIMESTAMPTZ",
                "ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS provider TEXT",
                "ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS subscription_id TEXT",
                "ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'inactive'",
                "ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS date_started TEXT",
                "ALTER TABLE subscriptions ADD COLUMN IF NOT EXISTS date_ends TEXT",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS page_type TEXT NOT NULL DEFAULT 'page'",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS content_id BIGINT",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS category TEXT",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS viewed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS visitor_key TEXT",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS referrer TEXT",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS traffic_source TEXT",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS classified INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS user_agent TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS is_bot INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS member_id BIGINT",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS access_result TEXT",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS country TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE page_views ADD COLUMN IF NOT EXISTS region TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE members ADD COLUMN IF NOT EXISTS paid_through_at TEXT",
                "ALTER TABLE members ADD COLUMN IF NOT EXISTS last_verified_payment_at TEXT",
                "ALTER TABLE drafts ADD COLUMN IF NOT EXISTS cabinet_section TEXT NOT NULL DEFAULT 'miscellaneous'",
                "ALTER TABLE published_posts ADD COLUMN IF NOT EXISTS cabinet_section TEXT NOT NULL DEFAULT 'miscellaneous'",
            ]:
                conn.execute(statement)
            # Keeps the "any unclassified rows?" check cheap for the on-demand
            # backfill script (scripts/backfill_page_views.py).
            conn.execute("CREATE INDEX IF NOT EXISTS idx_page_views_classified ON page_views(classified)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_page_views_viewed_at ON page_views(viewed_at)")
        else:
            _log_phase("ensuring tables (sqlite)")
            conn.execute("CREATE TABLE IF NOT EXISTS drafts (id INTEGER PRIMARY KEY AUTOINCREMENT,title TEXT NOT NULL,category TEXT NOT NULL,content TEXT NOT NULL,date_created TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS published_posts (id INTEGER PRIMARY KEY AUTOINCREMENT,title TEXT NOT NULL,category TEXT NOT NULL,category_name TEXT NOT NULL,content TEXT NOT NULL,date_published TEXT NOT NULL,access_level TEXT NOT NULL DEFAULT 'public')")
            conn.execute("CREATE TABLE IF NOT EXISTS manuscript_books (id INTEGER PRIMARY KEY AUTOINCREMENT,title TEXT NOT NULL,description TEXT DEFAULT '',date_created TEXT NOT NULL,updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,access_level TEXT NOT NULL DEFAULT 'members')")
            conn.execute("CREATE TABLE IF NOT EXISTS manuscript_chapters (id INTEGER PRIMARY KEY AUTOINCREMENT,book_id INTEGER NOT NULL,chapter_number INTEGER NOT NULL,title TEXT NOT NULL,content TEXT NOT NULL,date_created TEXT NOT NULL,updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,published INTEGER NOT NULL DEFAULT 0,UNIQUE(book_id,chapter_number),FOREIGN KEY(book_id) REFERENCES manuscript_books(id) ON DELETE CASCADE)")
            conn.execute("CREATE TABLE IF NOT EXISTS members (id INTEGER PRIMARY KEY AUTOINCREMENT,email TEXT UNIQUE NOT NULL,password_hash TEXT NOT NULL,subscription_status TEXT NOT NULL DEFAULT 'inactive',date_created TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'active',blocked_at TEXT)")
            conn.execute("CREATE TABLE IF NOT EXISTS subscriptions (id INTEGER PRIMARY KEY AUTOINCREMENT,member_id INTEGER NOT NULL,provider TEXT,subscription_id TEXT,status TEXT NOT NULL DEFAULT 'inactive',date_started TEXT,date_ends TEXT,FOREIGN KEY(member_id) REFERENCES members(id) ON DELETE CASCADE)")
            conn.execute("CREATE TABLE IF NOT EXISTS inbox_messages (id INTEGER PRIMARY KEY AUTOINCREMENT,message_type TEXT NOT NULL DEFAULT 'contact',name TEXT NOT NULL DEFAULT '',email TEXT NOT NULL DEFAULT '',subject TEXT NOT NULL DEFAULT '',message TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'new',is_read INTEGER NOT NULL DEFAULT 0,post_id INTEGER,book_id INTEGER,chapter_id INTEGER,member_id INTEGER,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("CREATE TABLE IF NOT EXISTS site_content (key TEXT PRIMARY KEY,value TEXT NOT NULL DEFAULT '',updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("CREATE TABLE IF NOT EXISTS page_views (id INTEGER PRIMARY KEY AUTOINCREMENT,path TEXT NOT NULL,page_type TEXT NOT NULL DEFAULT 'page',content_id INTEGER,category TEXT,viewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,visitor_key TEXT,referrer TEXT,traffic_source TEXT,classified INTEGER NOT NULL DEFAULT 0,user_agent TEXT NOT NULL DEFAULT '',is_bot INTEGER NOT NULL DEFAULT 0)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_page_views_classified ON page_views(classified)")
            conn.execute("CREATE TABLE IF NOT EXISTS find_us_events (id INTEGER PRIMARY KEY AUTOINCREMENT,title TEXT NOT NULL,date TEXT NOT NULL,start_time TEXT NOT NULL DEFAULT '',end_time TEXT NOT NULL DEFAULT '',location TEXT NOT NULL DEFAULT '',address TEXT NOT NULL DEFAULT '',description TEXT NOT NULL DEFAULT '',website_url TEXT NOT NULL DEFAULT '',image_url TEXT NOT NULL DEFAULT '',is_active INTEGER NOT NULL DEFAULT 1,is_featured INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("CREATE TABLE IF NOT EXISTS blocked_senders (email TEXT PRIMARY KEY,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("CREATE TABLE IF NOT EXISTS push_subscriptions (endpoint TEXT PRIMARY KEY,p256dh TEXT NOT NULL,auth TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
            conn.execute("CREATE TABLE IF NOT EXISTS email_subscribers (email TEXT PRIMARY KEY,subscribed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,active INTEGER NOT NULL DEFAULT 1)")
            conn.execute("CREATE TABLE IF NOT EXISTS site_sync_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT UNIQUE NOT NULL, label TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, last_used_at TEXT, revoked INTEGER NOT NULL DEFAULT 0)")
            conn.execute("CREATE TABLE IF NOT EXISTS member_payments (id INTEGER PRIMARY KEY AUTOINCREMENT, member_id INTEGER NOT NULL, subscription_id TEXT, paypal_transaction_id TEXT UNIQUE, amount TEXT NOT NULL DEFAULT '', currency TEXT NOT NULL DEFAULT 'USD', status TEXT NOT NULL DEFAULT 'verified', event_type TEXT NOT NULL DEFAULT '', period_start TEXT, period_end TEXT, source TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '', FOREIGN KEY(member_id) REFERENCES members(id) ON DELETE CASCADE)")
            conn.execute("CREATE TABLE IF NOT EXISTS paypal_webhook_events (id INTEGER PRIMARY KEY AUTOINCREMENT, paypal_event_id TEXT UNIQUE NOT NULL, event_type TEXT NOT NULL DEFAULT '', subscription_id TEXT, received_at TEXT NOT NULL DEFAULT '', processed INTEGER NOT NULL DEFAULT 1)")
            conn.execute("CREATE TABLE IF NOT EXISTS pending_signups (id INTEGER PRIMARY KEY AUTOINCREMENT,email TEXT UNIQUE NOT NULL,password_hash TEXT NOT NULL,subscription_id TEXT,created_at TEXT NOT NULL DEFAULT '')")

            def add_columns(table, columns):
                existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                for name, definition in columns:
                    if name not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

            add_columns("members", [("subscription_status", "TEXT NOT NULL DEFAULT 'inactive'"), ("date_created", "TEXT NOT NULL DEFAULT ''"), ("status", "TEXT NOT NULL DEFAULT 'active'"), ("blocked_at", "TEXT"), ("paid_through_at", "TEXT"), ("last_verified_payment_at", "TEXT")])
            add_columns("subscriptions", [("provider", "TEXT"), ("subscription_id", "TEXT"), ("status", "TEXT NOT NULL DEFAULT 'inactive'"), ("date_started", "TEXT"), ("date_ends", "TEXT")])
            add_columns("page_views", [("page_type", "TEXT NOT NULL DEFAULT 'page'"), ("content_id", "INTEGER"), ("category", "TEXT"), ("viewed_at", "TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP"), ("visitor_key", "TEXT"), ("referrer", "TEXT"), ("traffic_source", "TEXT"), ("classified", "INTEGER NOT NULL DEFAULT 0"), ("member_id", "INTEGER"), ("access_result", "TEXT"), ("user_agent", "TEXT NOT NULL DEFAULT ''"), ("is_bot", "INTEGER NOT NULL DEFAULT 0"), ("country", "TEXT NOT NULL DEFAULT ''"), ("region", "TEXT NOT NULL DEFAULT ''")])
            for table in ("drafts", "published_posts"):
                add_columns(table, [("cabinet_section", "TEXT NOT NULL DEFAULT 'miscellaneous'")])
            add_columns("site_content", [("updated_at", "TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP")])

        if allow_maintenance:
            conn.execute(
                "INSERT INTO site_content(key,value,updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO NOTHING",
                ("about_content", "The Snyder Scriptorium is a growing home for books, writing, curiosity, and the stories that bring people together.", "01/01/1970 12:00 AM"),
            )
            # First-boot stamp for member-level read tracking. The member-reads
            # report shows this date so nobody mistakes pre-repair traffic for
            # confirmed per-member reads (the old tracker recorded no member id).
            # ON CONFLICT DO NOTHING keeps the original deploy date forever.
            conn.execute(
                "INSERT INTO site_content(key,value,updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO NOTHING",
                ("member_read_tracking_since", datetime.now(timezone.utc).strftime("%Y-%m-%d"), datetime.now(timezone.utc).isoformat()),
            )
            _log_phase("normalizing legacy data")
            _normalize_legacy_data(conn)
        _move_writing_posts_to_journalism(conn)
        _sort_curiosity_cabinet(conn)
        _log_phase("installing access triggers")
        _install_access_triggers(conn)
        # NOTE: no backfill here. Historical page_view classification runs via
        # scripts/backfill_page_views.py on demand -- never at worker boot.
        # CORE RULE (audit 2026-11-15): schema DDL commits FIRST, and only
        # then do the best-effort sequence repairs run. The old code ran the
        # repairs inside the same transaction: one failed setval poisoned
        # it, and psycopg3's commit() on an aborted transaction silently
        # rolls back instead of raising — so init_db logged "schema check
        # complete" while shipping zero DDL. A DDL failure here must now be
        # loud: roll back and raise so the worker fails to boot visibly
        # instead of serving a site whose schema never landed.
        try:
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            _log_phase("SCHEMA COMMIT FAILED — boot cannot proceed")
            raise
        if allow_maintenance:
            _log_phase("repairing sequences")
            _repair_sequences(conn)
            conn.commit()
    finally:
        conn.close()
    _log_phase(f"schema check complete in {time.monotonic() - start:.2f}s")


try:
    from psycopg import IntegrityError
except ImportError:
    IntegrityError = sqlite3.IntegrityError
