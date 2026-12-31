import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import Flask, render_template, request, redirect, url_for, session, jsonify, abort, g, Response, send_from_directory
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db as database_get_db, init_db as database_init_db, insert_and_get_id, using_postgres
from member_payments import get_member_access, parse_time, recheck_member_payments
from pending_signups import (
    SignupEmailTaken,
    get_pending,
    member_has_paypal_history,
    prepare_signup,
    set_pending_subscription,
    try_activate_pending,
)
from analytics_common import is_spam_referrer
from library_availability import WRITING_CATEGORIES, membership_signup_open, writing_library_published

basedir = os.path.abspath(os.path.dirname(__file__))

app = Flask(__name__, template_folder=os.path.join(basedir, "templates"))
app.secret_key = os.environ.get("SECRET_KEY", "snyder-scriptorium-development-key")
app.config.update(
    SESSION_COOKIE_NAME="snyder_scriptorium_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("RENDER", "").lower() == "true" or os.environ.get("FLASK_ENV") == "production",
    SESSION_PERMANENT=False,
    MAIN_DOMAIN=os.environ.get("MAIN_DOMAIN", "snyderscriptorium.com").strip().lower(),
    KWSNYDER_DOMAIN=os.environ.get("KWSNYDER_DOMAIN", "kwsnyderwriting.com").strip().lower(),
)

ADMIN_AUTH_VERSION = "2026-08-16-1"


@app.errorhandler(404)
def handle_not_found(error):
    # API callers get JSON (an HTML page would break .json() parsing);
    # browser visits get a plain error page. No internals are leaked.
    if request.path.startswith("/api/"):
        return jsonify({"error": "Not found."}), 404
    return (
        "<!doctype html><title>Page not found</title>"
        "<h1>Page not found</h1><p>The page you asked for does not exist.</p>",
        404,
    )


@app.errorhandler(500)
def handle_server_error(error):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Something went wrong. Please try again later."}), 500
    return (
        "<!doctype html><title>Something went wrong</title>"
        "<h1>Something went wrong</h1><p>Please try again later.</p>",
        500,
    )


@app.template_filter('time12h')
def time12h(value):
    """Convert 24h time string (e.g. '19:00') to 12h (e.g. '7:00 PM')."""
    if not value:
        return value
    try:
        parts = str(value).strip().split(':')
        h, m = int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
        suffix = 'AM' if h < 12 else 'PM'
        h12 = h % 12 or 12
        return f"{h12}:{m:02d} {suffix}"
    except (ValueError, IndexError):
        return value


def get_db():
    return database_get_db()


def now_string():
    return datetime.now().strftime("%m/%d/%Y %I:%M %p")


def _safe_int(value, default=0):
    """Parse an int from untrusted input (query string / JSON body).

    Returns ``default`` instead of raising on garbage like ``?page=abc``,
    which used to 500 the request.
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def init_db():
    database_init_db()


def require_admin():
    return bool(session.get("admin_logged_in") is True and session.get("admin_auth_version") == ADMIN_AUTH_VERSION)


def require_member():
    return bool(session.get("member_logged_in"))


def member_has_access():
    # Cache per request: novel/chapter views call this once per chapter, and
    # each call used to open a brand-new database connection (N+1). One
    # lookup per request is all we ever need.
    if hasattr(g, "_member_has_access"):
        return g._member_has_access
    if session.get("member_preview") is True and require_admin():
        g._member_has_access = True
        return True
    if not require_member():
        g._member_has_access = False
        return False
    member_id = session.get("member_id")
    if not member_id:
        g._member_has_access = False
        return False
    # The verdict comes from verified payments, never from a session flag
    # or a PayPal status string. A stale session, a cancelled subscription
    # with time left, and an expired subscription are all decided here, on
    # every request, from the database. Fail closed on any lookup error.
    try:
        access = get_member_access(member_id)
    except Exception:
        g._member_has_access = False
        return False
    g._member_has_access = bool(access["has_access"])
    return g._member_has_access


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not require_admin():
            session.pop("admin_logged_in", None)
            session.pop("admin_auth_version", None)
            # API routes get a 401 JSON, not a 302 to an HTML login page:
            # admin JS calling .json() on the redirect body would fail.
            if request.path.startswith("/api/"):
                return jsonify({"error": "Admin session expired. Please log in again."}), 401
            return redirect(url_for("admin_login_page"))
        return view(*args, **kwargs)
    return wrapped


_WRITING_READER_ENDPOINTS = frozenset({
    'kwsnyderwriting_entry', 'view_member_post', 'kwsnyderwriting_section',
    'view_novel', 'view_chapter', 'submit_reader_feedback',
    # Membership info, terms and sign-in pages (owner asked for them down).
    'kwsnyderwriting_membership', 'membership_terms', 'member_login',
    'member_signup',
})


@app.before_request
def enforce_writing_publication():
    if request.endpoint in _WRITING_READER_ENDPOINTS and not writing_library_published():
        return enforce_retired_post()


def enforce_retired_post():
    return Response(render_template('blog_templates/library_retired.html', literal_footer_banner=None), 410, headers={
        'Cache-Control': 'no-store', 'X-Robots-Tag': 'noindex',
    })


@app.after_request
def noindex_writing_billing_support(response):
    if request.endpoint in {'kwsnyderwriting_membership', 'member_login', 'membership_terms'} and not writing_library_published():
        response.headers['X-Robots-Tag'] = 'noindex'
        response.headers['Cache-Control'] = 'no-store'
    return response


def public_post_scope():
    if writing_library_published():
        return '', ()
    placeholders = ','.join('?' for _ in WRITING_CATEGORIES)
    return ' AND (category IS NULL OR category NOT IN (' + placeholders + '))', WRITING_CATEGORIES


def member_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not member_has_access():
            return redirect(url_for("kwsnyderwriting_membership"))
        return view(*args, **kwargs)
    return wrapped


def category_label(category):
    return {"journalism": "Journalism", "curations": "Book Curations", "reviews": "Book Reviews", "curiosity": "Curiosity Cabinet", "astrology": "Astrology", "kwsnyderwriting": "K. W. Snyder Writing", "kw_short_stories": "Short Stories", "kw_poems": "Poems", "kw_vignettes": "Vignettes"}.get(category, "Site Page")


def is_kw_domain():
    configured = app.config.get("KWSNYDER_DOMAIN", "").strip().lower()
    if not configured:
        return False
    host = request.host.split(":")[0].lower()
    return host in {configured, f"www.{configured}"}


def main_site_url(path="/"):
    path = str(path or "/")
    if not path.startswith("/"):
        path = "/" + path
    return f"https://{app.config['MAIN_DOMAIN']}{path}"


def kw_site_url(path="/"):
    path = str(path or "/")
    if not path.startswith("/"):
        path = "/" + path
    return f"https://{app.config['KWSNYDER_DOMAIN']}{path}"


@app.context_processor
def domain_urls():
    return {"main_site_url": main_site_url, "kw_site_url": kw_site_url, "is_kw_domain": is_kw_domain,
            "membership_signup_open": membership_signup_open(),
            "writing_library_published": writing_library_published()}


# Every public-facing page gets a plain Adsterra banner at the bottom;
# bookstore browsing pages get one on top as well. Excluded on purpose:
# admin, member library/login/signup, cart/checkout/review/unsubscribe and
# other transactional or account pages, APIs, and the kw writing domain.
_BANNER_FOOTER_ENDPOINTS = frozenset({
    'the_hearth', 'the_blog', 'journalism', 'book_curations', 'bookreviews',
    'curiosity_cabinet', 'astrology', 'view_post', 'about', 'find_us', 'contact',
    'services', 'merch_shop', 'site_search', 'kwsnyderwriting_membership',
    'membership_terms', 'scriptsmith_beta',
    'scriptsmith_privacy', 'scriptsmith_terms',
    'store.store_home', 'store.store_shelf', 'store.store_book',
})
_BANNER_BOOKSTORE_ENDPOINTS = frozenset({
    'store.store_home', 'store.store_shelf', 'store.store_book',
})
_BANNER_WIDTH_HINT = 'Sec-CH-Viewport-Width'


def _eligible_banner_page():
    host = request.host.split(':', 1)[0].lower()
    main = app.config['MAIN_DOMAIN'].removeprefix('www.')
    return (host in {main, 'www.' + main}
            and request.method in {'GET', 'HEAD'}
            and request.endpoint in _BANNER_FOOTER_ENDPOINTS)


# Slim 160x600 beside journalism articles, desktop only (her request, Dec 31).
# Chrome and Edge send the window width. Firefox and Safari don't, so for them
# a desktop (never a phone or tablet) user agent decides.
_SIDE_BANNER_MIN_WIDTH = 1280


def _wants_side_banner(width):
    if width:
        return width >= _SIDE_BANNER_MIN_WIDTH
    agent = request.headers.get('User-Agent', '')
    if any(token in agent for token in ('Mobi', 'Android', 'iPhone', 'iPad', 'Tablet')):
        return False
    if 'Firefox/' in agent:
        return True
    return 'Safari/' in agent and 'Version/' in agent


@app.context_processor
def literal_banner_footer():
    unit = None
    top_unit = None
    side = False
    if _eligible_banner_page():
        raw = request.headers.get(_BANNER_WIDTH_HINT, '').rsplit(',', 1)[-1].strip()
        width = int(raw) if raw.isascii() and raw.isdecimal() and len(raw) <= 5 else 0
        is_bookstore = request.endpoint in _BANNER_BOOKSTORE_ENDPOINTS
        if width >= 792:
            unit = 'ads/leaderboard.html'
        elif is_bookstore:
            # Distinct unit from the top mobile banner, at any smaller width
            # (including no width hint on a first visit).
            unit = 'rectangle'
        elif not width or width >= 320:
            unit = 'ads/mobile.html'
        else:
            # Narrower than the 320px mobile unit: the 300px rectangle is
            # the closest fit, so the page still carries a banner.
            unit = 'rectangle'
        if is_bookstore:
            top_unit = 'ads/mobile.html'
        side = request.endpoint == 'view_post' and _wants_side_banner(width)
    return {'literal_footer_banner': unit, 'literal_top_banner': top_unit,
            'literal_side_banner': side}


@app.after_request
def declare_banner_viewport_hint(response):
    if _eligible_banner_page() and response.status_code == 200 and response.mimetype == 'text/html':
        response.headers['Accept-CH'] = _BANNER_WIDTH_HINT
        response.headers['Critical-CH'] = _BANNER_WIDTH_HINT
        response.vary.add(_BANNER_WIDTH_HINT)
        if request.endpoint == 'view_post':
            response.vary.add('User-Agent')
    return response


@app.before_request
def block_referrer_spam():
    # Referrer-spam bots forge their domain into the Referer header so it
    # shows up in traffic reports. No real visitor ever sends one of these,
    # so bounce them before they touch anything (approved by K_W. 2026-10-19).
    if is_spam_referrer(request.referrer or ""):
        return ("", 403)
    return None


@app.before_request
def route_kw_domain():
    if not is_kw_domain() or request.path.startswith("/static/"):
        return None
    if request.path.startswith("/kwsnyderwriting"):
        return None
    if request.path == "/":
        if not writing_library_published():
            return enforce_retired_post()
        return redirect(url_for("member_login"))
    return None


@app.route("/")
def the_hearth():
    from store import STORE_VISIBLE
    if not STORE_VISIBLE:
        return render_template("index.html", shelf_books=[], store_visible=False)
    # Featured shelf: K_W.'s picks (Oct 28, 2026). In Five Years is not
    # stocked yet, so Suitable for Hanging holds its slot until it arrives.
    shelf_books = []
    conn = None
    try:
        conn = get_db()
        featured_slugs = [
            '101-essays-that-will-change-the-way-you-think',
            'the-mountain-is-you',
            'how-to-kill-a-guy-in-ten-dates',
            'the-courage-to-be-disliked',
            'suitable-for-hanging',
            'the-hollow-places',
            'you-like-it-darker',
        ]
        placeholders = ','.join('?' for _ in featured_slugs)
        rows = conn.execute(
            f"SELECT id, title, slug, author, price_cents, cover_image_url FROM store_products "
            f"WHERE status = 'active' AND (stock_quantity > 0 OR sale_type = 'repeat') AND slug IN ({placeholders})",
            featured_slugs
        ).fetchall()
        # Preserve the featured order
        by_slug = {r['slug']: dict(r) for r in rows}
        shelf_books = [by_slug[sl] for sl in featured_slugs if sl in by_slug]
    except Exception:
        app.logger.warning("Could not load the Hearth shelf")
    finally:
        if conn is not None:
            conn.close()
    return render_template("index.html", shelf_books=shelf_books)




# Clean share links: snyderscriptorium.com/go/<source> redirects to the
# homepage while tagging the traffic source for analytics. Use these in
# social bios instead of raw ?utm_source= URLs.
_GO_SOURCES = {
    "instagram", "facebook", "pinterest", "tiktok", "twitter", "x",
    "writco", "wattpad", "inkitt", "youtube", "threads", "email",
    "qr", "newsletter", "mewe",
}

@app.route("/go/<source>")
def go_redirect(source):
    src = (source or "").strip().lower()
    if src not in _GO_SOURCES:
        return redirect("/", code=302)
    # The analytics tracker picks up utm_source from the query string.
    return redirect(f"/?utm_source={src}", code=302)


# Static index of the site's main pages so /search works like a
# site-wide engine: posts, books, and pages in one box.
_SITE_PAGES = [
    {"url": "/", "title": "The Hearth", "keywords": "home homepage welcome"},
    {"url": "/about", "title": "About", "keywords": "about who is k.w. snyder story"},
    {"url": "/blog", "title": "The Journal", "keywords": "journal publication writing articles essays nonfiction"},
    {"url": "/blog/journalism", "title": "Journalism", "keywords": "journalism reporting local news features nonfiction articles"},
    {"url": "/blog/bookreviews", "title": "Book Reviews", "keywords": "book reviews review"},
    {"url": "/blog/bookcurations", "title": "Book Curations", "keywords": "curations lists recommendations"},
    {"url": "/blog/curiosity_cabinet", "title": "Curiosity Cabinet", "keywords": "curiosity cabinet oddities"},
    {"url": "/blog/astrology", "title": "Astrology", "keywords": "astrology horoscope horoscopes zodiac transits natal chart stars"},
    {"url": "/store", "title": "The Book Store", "keywords": "store shop books buy antique vintage used new bookstore"},
    {"url": "/store/cart", "title": "Cart", "keywords": "cart checkout basket"},
    {"url": "/find-us", "title": "Find Us", "keywords": "find us location events vendor market where"},
    {"url": "/services", "title": "Writing Services", "keywords": "services writing santa letter custom letter copywriting content creation technical writing estimate hire"},
    {"url": "/contact", "title": "Contact", "keywords": "contact email message request a book"},
    {"url": "/kwsnyderwriting", "title": "K.W. Snyder Writing", "keywords": "writing fiction membership stories novels"},
]


@app.route("/search")
def site_search():
    from store import STORE_VISIBLE
    q = (request.args.get("q") or "").strip()
    post_results = []
    book_results = []
    page_results = []
    # Split into words so "book reviews" finds the review category and
    # "A big nap" finds "A Big Nap" — any single word can match.
    words = [w for w in q.split() if len(w) >= 2]
    if words:
        # --- site pages: match any word in the title or keywords ---
        for p in _SITE_PAGES:
            if not STORE_VISIBLE and p["url"].startswith("/store"):
                continue
            if p["url"] == "/kwsnyderwriting" and not writing_library_published():
                continue
            hay = (p["title"] + " " + p["keywords"]).lower()
            hits = sum(1 for w in words if w.lower() in hay)
            if hits:
                page_results.append({"url": p["url"], "title": p["title"], "relevance": hits})
        page_results.sort(key=lambda p: -p["relevance"])
        conn = get_db()
        # Postgres LIKE is case-sensitive; ILIKE is not. SQLite LIKE is
        # already case-insensitive.
        op = "ILIKE" if using_postgres() else "LIKE"
        # --- blog posts: match any word in title/content/category; title hits rank first ---
        ors, params = [], []
        score, sparams = [], []
        for w in words:
            pat = "%" + w + "%"
            ors.append("(title {o} ? OR content {o} ? OR category {o} ?)".format(o=op))
            params.extend([pat, pat, pat])
            score.append("(CASE WHEN title {o} ? THEN 2 ELSE 0 END)".format(o=op))
            sparams.append(pat)
            score.append("(CASE WHEN content {o} ? OR category {o} ? THEN 1 ELSE 0 END)".format(o=op))
            sparams.extend([pat, pat])
        post_rows = []
        publication_sql, publication_params = public_post_scope()
        try:
            post_rows = conn.execute(
                "SELECT id, title, category, date_published, (" + "+".join(score) + ") AS relevance "
                "FROM published_posts WHERE access_level = 'public'" + publication_sql + " AND (" + " OR ".join(ors) + ") "
                "ORDER BY relevance DESC, date_published DESC LIMIT 20",
                sparams + list(publication_params) + params,
            ).fetchall()
        except Exception:
            post_rows = []
        post_results = [dict(r) for r in post_rows]
        if STORE_VISIBLE:
            # --- store books: match any word in title/author/description/publisher ---
            bors, bparams = [], []
            bscore, bsparams = [], []
            for w in words:
                pat = "%" + w + "%"
                bors.append("(title {o} ? OR author {o} ? OR description {o} ? OR publisher {o} ?)".format(o=op))
                bparams.extend([pat, pat, pat, pat])
                bscore.append("(CASE WHEN title {o} ? THEN 2 ELSE 0 END)".format(o=op))
                bsparams.append(pat)
                bscore.append("(CASE WHEN author {o} ? OR description {o} ? OR publisher {o} ? THEN 1 ELSE 0 END)".format(o=op))
                bsparams.extend([pat, pat, pat])
            try:
                book_rows = conn.execute(
                    "SELECT id, title, slug, author, price_cents, (" + "+".join(bscore) + ") AS relevance "
                    "FROM store_products WHERE status = 'active' AND (" + " OR ".join(bors) + ") "
                    "ORDER BY relevance DESC, title LIMIT 20",
                    bsparams + bparams,
                ).fetchall()
                book_results = [dict(r) for r in book_rows]
            except Exception:
                book_results = []
        conn.close()
    return render_template("search.html", q=q, posts=post_results, books=book_results, pages=page_results)

@app.route("/about")
def about():
    conn = get_db()
    row = conn.execute("SELECT value FROM site_content WHERE key = 'about_content'").fetchone()
    conn.close()
    return render_template("about.html", about_content=row["value"] if row else "")


@app.route("/blog")
def the_blog():
    return render_template("blog_templates/theblog.html")


CABINET_SECTIONS = ("environmental", "books", "miscellaneous")


def cabinet_section_value(value, fallback="miscellaneous"):
    return value if value in CABINET_SECTIONS else fallback


def public_category(category, template, section=None):
    conn = get_db()
    publication_sql, publication_params = public_post_scope()
    posts = conn.execute("SELECT * FROM published_posts WHERE category = ? AND access_level = 'public'" + publication_sql + " ORDER BY id DESC", (category, *publication_params)).fetchall()
    conn.close()
    if section:
        posts = [post for post in posts if post["cabinet_section"] == section]
    try:
        page = int(request.args.get("page", 1))
    except (TypeError, ValueError):
        page = 1
    page = max(1, page)
    per_page = 10
    total = len(posts)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    page_posts = posts[(page - 1) * per_page:page * per_page]
    return render_template(template, posts=page_posts, category_name=category_label(category),
                           page=page, pages=pages, total=total, section=section)


@app.route("/blog/journalism")
def journalism():
    return public_category("journalism", "blog_templates/journalism.html")


@app.route("/blog/bookcurations")
def book_curations():
    return public_category("curations", "blog_templates/book_curations.html")


@app.route("/blog/bookreviews")
def bookreviews():
    return public_category("reviews", "blog_templates/bookreviews.html")


@app.route("/blog/curiosity_cabinet")
def curiosity_cabinet():
    section = cabinet_section_value(request.args.get("topic"), None)
    return public_category("curiosity", "blog_templates/curiosity_cabinet.html", section)


@app.route("/blog/astrology")
def astrology():
    return public_category("astrology", "blog_templates/astrology.html")


# Journal section each post category belongs to, used for the post page's
# own back link so a reader returns to the section they came from.
_POST_SECTION_ENDPOINTS = {
    "journalism": "journalism",
    "curations": "book_curations",
    "reviews": "bookreviews",
    "curiosity": "curiosity_cabinet",
    "astrology": "astrology",
}


@app.route("/blog/post/<int:post_id>")
def view_post(post_id):
    conn = get_db()
    post = conn.execute("SELECT * FROM published_posts WHERE id = ?", (post_id,)).fetchone()
    conn.close()
    if not post or post["access_level"] != "public":
        abort(404)
    if post["category"] in WRITING_CATEGORIES and not writing_library_published():
        return enforce_retired_post()
    section_endpoint = _POST_SECTION_ENDPOINTS.get(post["category"])
    back_url = url_for(section_endpoint) if section_endpoint else url_for("the_blog")
    back_label = post["category_name"] if section_endpoint else None
    return render_template("post.html", post=post, back_url=back_url, back_label=back_label)


@app.route("/sitemap-blog.xml")
def sitemap_blog():
    """Search-engine sitemap for the blog: section pages plus every public post.
    Lives here (not in store.py) so the store restore workflow can't wipe it.
    Submit this URL in Search Console alongside /sitemap.xml."""
    def esc(s):
        return (str(s).replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace('"', "&quot;"))
    conn = get_db()
    publication_sql, publication_params = public_post_scope()
    rows = conn.execute(
        "SELECT id FROM published_posts WHERE access_level = 'public'" + publication_sql + " ORDER BY id", publication_params
    ).fetchall()
    conn.close()
    urls = [url_for("the_blog", _external=True),
            url_for("journalism", _external=True),
            url_for("book_curations", _external=True),
            url_for("bookreviews", _external=True),
            url_for("curiosity_cabinet", _external=True),
            url_for("astrology", _external=True)]
    for row in rows:
        urls.append(url_for("view_post", post_id=row["id"], _external=True))
    seen = set()
    unique = [u for u in urls if not (u in seen or seen.add(u))]
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for u in unique:
        lines.append("  <url><loc>%s</loc></url>" % esc(u))
    lines.append("</urlset>")
    return Response("\n".join(lines), mimetype="application/xml")


@app.route("/sitemap-pages.xml")
def sitemap_pages():
    """Search-engine sitemap for the public static pages that neither
    /sitemap.xml (home/store/books) nor /sitemap-blog.xml (blog/posts)
    covers: Find Us, Merch, the membership landing + terms, and the
    ScriptSmith policy pages. Lives here (not in store.py) so the store
    restore workflow can't wipe it. Deliberately excludes member-gated
    library pages, admin pages, cart/checkout, search results, and
    redirect/utility pages — those must never be indexed."""
    def esc(s):
        return (str(s).replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace('"', "&quot;"))
    urls = [url_for("find_us", _external=True),
            url_for("services", _external=True),
            url_for("merch_shop", _external=True),
            url_for("scriptsmith_privacy", _external=True),
            url_for("scriptsmith_terms", _external=True)]
    if writing_library_published():
        urls.extend((url_for("kwsnyderwriting_membership", _external=True), url_for("membership_terms", _external=True)))
    seen = set()
    unique = [u for u in urls if not (u in seen or seen.add(u))]
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for u in unique:
        lines.append("  <url><loc>%s</loc></url>" % esc(u))
    lines.append("</urlset>")
    return Response("\n".join(lines), mimetype="application/xml")


@app.route("/kwsnyderwriting/membership")
def kwsnyderwriting_membership():
    # Public page: visitors can browse what the membership is before signing up.
    # Only the private library itself stays behind login.
    member_status = None
    has_access = False
    paid_through_display = None
    pending_signup = None
    pending_state = None
    if session.get("member_logged_in") and session.get("member_id"):
        member_id = session["member_id"]
        conn = get_db()
        row = conn.execute("SELECT subscription_status FROM members WHERE id = ?", (member_id,)).fetchone()
        conn.close()
        if row:
            member_status = row["subscription_status"]
        # A subscription approved at PayPal but not yet verified: give this
        # visit a chance to complete verification instead of waiting on a
        # webhook retry. Failures stay silent here; the account simply
        # remains pending until PayPal confirms the payment.
        if member_status == "pending_payment":
            try:
                recheck_member_payments(member_id)
            except Exception:
                pass
            conn = get_db()
            row = conn.execute("SELECT subscription_status FROM members WHERE id = ?", (member_id,)).fetchone()
            conn.close()
            if row:
                member_status = row["subscription_status"]
        try:
            access = get_member_access(member_id)
            has_access = bool(access["has_access"])
            if access.get("paid_through_at"):
                parsed = parse_time(access["paid_through_at"])
                paid_through_display = parsed.strftime("%B %d, %Y").replace(" 0", " ") if parsed else access["paid_through_at"]
        except Exception:
            has_access = False
    elif session.get("pending_signup_id"):
        # A signup waiting on PayPal: no account exists yet. Give this
        # visit a chance to finish activation if the $1 payment has
        # cleared since the buyer approved.
        pending = get_pending(session["pending_signup_id"])
        if pending and pending.get("subscription_id"):
            from paypal_member_routes import _verified_intro_plan_id
            plan_id = _verified_intro_plan_id()
            if plan_id:
                try:
                    member_id = try_activate_pending(pending["id"], plan_id)
                except Exception:
                    member_id = None
                if member_id:
                    session.pop("pending_signup_id", None)
                    session.clear()
                    session.permanent = False
                    session["member_logged_in"] = True
                    session["member_id"] = member_id
                    session["member_reauth_ok"] = True
                    return redirect(url_for("kwsnyderwriting_membership", subscribed=1))
        if pending:
            pending_signup = {"email": pending["email"]}
            if request.args.get("verifying") == "1":
                pending_state = "verifying"
            elif request.args.get("cancelled") == "1":
                pending_state = "cancelled"
        else:
            session.pop("pending_signup_id", None)
    default_tab = "signup" if membership_signup_open() else "signin"
    tab = request.args.get("tab", default_tab)
    allowed_tabs = ("terms", "signup", "signin") if membership_signup_open() else ("terms", "signin")
    if tab not in allowed_tabs:
        tab = default_tab
    return render_template("blog_templates/kwsnyderwriting_membership.html", member_status=member_status, active_tab=tab, has_access=has_access, paid_through_display=paid_through_display, pending_signup=pending_signup, pending_state=pending_state)


@app.route("/kwsnyderwriting/login", methods=["GET", "POST"])
def member_login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        conn = get_db()
        member = conn.execute("SELECT * FROM members WHERE email = ?", (email,)).fetchone()
        conn.close()
        if member and check_password_hash(member["password_hash"], password):
            # Blocked accounts never receive a member session, even with a
            # correct password. (The global before_request bounce in
            # inbox_admin_routes is the second layer; this is the first.)
            if member["status"] == "blocked" or member["blocked_at"]:
                return render_template("blog_templates/kwsnyderwriting_membership.html", active_tab="signin", member_status=None, error="This account has been blocked. Please contact us if you believe this is a mistake.")
            # Never-activated accounts never receive a member session: an
            # account only exists once its $1 PayPal subscription has been
            # through checkout. These rows come from the old signup flow;
            # the owner re-signs up with the same email to finish it.
            if not member_has_paypal_history(member["id"]):
                return render_template("blog_templates/kwsnyderwriting_membership.html", active_tab="signin", member_status=None, error="This account was never activated because the $1 PayPal subscription was never completed. Please sign up again with the same email to finish it.")
            session.clear()
            session.permanent = False
            session["member_logged_in"] = True
            session["member_id"] = member["id"]
            session["member_reauth_ok"] = True
            # Entry is decided by verified paid access, not by a status
            # string: a cancelled member with time left still enters, and
            # an expired member does not.
            if member_has_access():
                return redirect(url_for("kwsnyderwriting_entry"))
            return redirect(url_for("kwsnyderwriting_membership"))
        return render_template("blog_templates/kwsnyderwriting_membership.html", active_tab="signin", member_status=None, error="The email or password was not recognized.")
    return redirect(url_for("kwsnyderwriting_membership", tab="signin"))


@app.route("/kwsnyderwriting/signup", methods=["GET", "POST"])
def member_signup():
    if not membership_signup_open():
        return redirect(url_for("kwsnyderwriting_membership", tab="signin"), code=303)
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not email or len(password) < 8:
            return render_template("blog_templates/kwsnyderwriting_auth.html", active_tab="signup", error="Please provide an email and a password of at least 8 characters.")
        if not request.form.get("terms_agreed"):
            return render_template("blog_templates/kwsnyderwriting_auth.html", active_tab="signup", error="Please agree to the Membership Terms & Conditions to create your account.")
        try:
            pending_id = prepare_signup(email, generate_password_hash(password))
        except SignupEmailTaken:
            return render_template("blog_templates/kwsnyderwriting_auth.html", active_tab="signup", error="An account with that email already exists. Please log in instead.")
        return _start_pending_paypal(pending_id, "blog_templates/kwsnyderwriting_auth.html", "signup")
    return redirect(url_for("kwsnyderwriting_membership", tab="signup"))


def _start_pending_paypal(pending_id, error_template, error_tab):
    """Send a pending signup to PayPal checkout.

    Returns a redirect to PayPal's approval page, or renders the given
    template with an error when checkout cannot start. No member row
    exists at this point, and none is created here: the account is only
    made once PayPal confirms the $1 payment on the return.
    """
    if not membership_signup_open():
        return redirect(url_for("kwsnyderwriting_membership", tab="signin"), code=303)
    from paypal_member_routes import _verified_intro_plan_id
    from paypal_subscriptions import paypal_request

    pending = get_pending(pending_id)
    if not pending:
        return redirect(url_for("kwsnyderwriting_membership", tab="signup"))
    plan_id = _verified_intro_plan_id()
    if not plan_id:
        return render_template(error_template, active_tab=error_tab, member_status=None, error="Your account has not been created yet — the $1 membership plan is not verified with PayPal right now. Please try again.")
    # Already paid on an earlier attempt (approved on PayPal, then closed
    # the tab)? Activate from that subscription instead of charging twice.
    if pending.get("subscription_id"):
        try:
            member_id = try_activate_pending(pending_id, plan_id)
        except Exception:
            member_id = None
        if member_id:
            session.pop("pending_signup_id", None)
            session.clear()
            session.permanent = False
            session["member_logged_in"] = True
            session["member_id"] = member_id
            session["member_reauth_ok"] = True
            return redirect(url_for("kwsnyderwriting_membership", subscribed=1))
    base = request.host_url.rstrip("/")
    try:
        subscription = paypal_request("POST", "/v1/billing/subscriptions", {
            "plan_id": plan_id,
            "application_context": {
                "brand_name": "Snyder Scriptorium",
                "return_url": base + "/kwsnyderwriting/membership/return",
                "cancel_url": base + "/kwsnyderwriting/membership/cancel",
                "user_action": "SUBSCRIBE_NOW",
                "shipping_preference": "NO_SHIPPING",
            },
        })
    except Exception:
        import logging
        logging.getLogger(__name__).exception("PayPal subscription creation failed during signup")
        return render_template(error_template, active_tab=error_tab, member_status=None, error="Your account has not been created yet — PayPal could not start the subscription. Please try again.")
    approval_url = ""
    for link in subscription.get("links", []) or []:
        if link.get("rel") == "approve" and link.get("href"):
            approval_url = link["href"]
            break
    subscription_id = str(subscription.get("id") or "").strip()
    if not approval_url or not subscription_id:
        return render_template(error_template, active_tab=error_tab, member_status=None, error="Your account has not been created yet — PayPal did not return an approval link. Please try again.")
    set_pending_subscription(pending_id, subscription_id)
    session["pending_signup_id"] = pending_id
    return redirect(approval_url)


@app.route("/kwsnyderwriting/signup-resume", methods=["POST"])
def member_signup_resume():
    """Retry PayPal checkout for a pending signup (after cancelling at
    PayPal, or when the first checkout attempt failed). No account
    exists yet; this only restarts checkout."""
    if not membership_signup_open():
        return redirect(url_for("kwsnyderwriting_membership", tab="signin"), code=303)
    pending = get_pending(session.get("pending_signup_id"))
    if not pending:
        return redirect(url_for("kwsnyderwriting_membership", tab="signup"))
    return _start_pending_paypal(pending["id"], "blog_templates/kwsnyderwriting_membership.html", "signup")


@app.route("/kwsnyderwriting/signup-subscribe", methods=["POST"])
def member_signup_subscribe():
    """One-motion signup + subscribe from the membership front page.

    The visitor enters an email, a password, and agrees to the terms,
    then goes straight to PayPal. No account is created yet: the signup
    waits as a pending signup, and the account is only made on the
    PayPal return once a captured $1 payment is verified. If the buyer
    abandons PayPal, no account exists and nothing can be signed in to.
    Fail-closed on the $1 plan, same guard as the standalone subscribe
    button. If PayPal cannot start, no account exists and the visitor
    can try again.
    """
    if not membership_signup_open():
        return redirect(url_for("kwsnyderwriting_membership", tab="signin"), code=303)
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    if not email or len(password) < 8:
        return render_template("blog_templates/kwsnyderwriting_membership.html", active_tab="signup", member_status=None, error="Please provide an email and a password of at least 8 characters.")
    if not request.form.get("terms_agreed"):
        return render_template("blog_templates/kwsnyderwriting_membership.html", active_tab="signup", member_status=None, error="Please agree to the Membership Terms & Conditions to subscribe.")
    try:
        pending_id = prepare_signup(email, generate_password_hash(password))
    except SignupEmailTaken:
        return render_template("blog_templates/kwsnyderwriting_membership.html", active_tab="signup", member_status=None, error="An account with that email already exists. Please log in instead.")
    return _start_pending_paypal(pending_id, "blog_templates/kwsnyderwriting_membership.html", "signup")


@app.route("/kwsnyderwriting/logout")
def member_logout():
    session.clear()
    return redirect(url_for("member_login"))


@app.route("/membership-terms")
def membership_terms():
    return render_template("blog_templates/membership_terms.html")


@app.route("/kwsnyderwriting")
def kwsnyderwriting_entry():
    if not member_has_access():
        return redirect(url_for("kwsnyderwriting_membership"))
    return kwsnyderwriting_content()


def kwsnyderwriting_content():
    conn = get_db()
    posts = conn.execute("SELECT * FROM published_posts WHERE category IN ('kwsnyderwriting', 'kw_short_stories', 'kw_poems', 'kw_vignettes') AND access_level = 'members' ORDER BY id DESC").fetchall()
    books = conn.execute("SELECT b.*, (SELECT COUNT(*) FROM manuscript_chapters c WHERE c.book_id = b.id AND c.published = 1) AS chapter_count FROM manuscript_books b ORDER BY b.id DESC").fetchall()
    conn.close()
    return render_template("blog_templates/kwsnyderwriting.html", posts=posts, books=books, member_logged_in=True, member_preview=session.get("member_preview") is True)


@app.route("/kwsnyderwriting/post/<int:post_id>")
@member_required
def view_member_post(post_id):
    conn = get_db()
    post = conn.execute("SELECT * FROM published_posts WHERE id = ? AND category IN ('kwsnyderwriting', 'kw_short_stories', 'kw_poems', 'kw_vignettes') AND access_level = 'members'", (post_id,)).fetchone()
    conn.close()
    if not post:
        abort(404)
    # The section route takes slugs (short-stories, poems, vignettes),
    # not category codes (kw_short_stories, ...) — passing the category
    # code made every member post's back link 404.
    section_slug = {"kw_short_stories": "short-stories", "kw_poems": "poems", "kw_vignettes": "vignettes"}.get(post["category"])
    back_url = url_for("kwsnyderwriting_section", section=section_slug) if section_slug else url_for("kwsnyderwriting_entry")
    return render_template("post.html", post=post, back_url=back_url)


@app.route("/kwsnyderwriting/<section>")
@member_required
def kwsnyderwriting_section(section):
    section_map = {"short-stories": ("kw_short_stories", "Short Stories"), "poems": ("kw_poems", "Poems"), "vignettes": ("kw_vignettes", "Vignettes")}
    if section not in section_map:
        abort(404)
    category, title = section_map[section]
    conn = get_db()
    posts = conn.execute("SELECT * FROM published_posts WHERE category = ? AND access_level = 'members' ORDER BY id DESC", (category,)).fetchall()
    conn.close()
    return render_template("blog_templates/kwsnyderwriting_section.html", posts=posts, section_title=title, section_slug=section)


@app.route("/admin/preview-member")
@admin_required
def admin_preview_member():
    session["member_preview"] = True
    session["member_reauth_ok"] = True
    return redirect(url_for("kwsnyderwriting_entry"))


@app.route("/admin/preview-member/exit")
@admin_required
def admin_exit_member_preview():
    session.pop("member_preview", None)
    return redirect(url_for("admin_dashboard"))


@app.route("/kwsnyderwriting/novel/<int:book_id>")
@member_required
def view_novel(book_id):
    conn = get_db()
    book = conn.execute("SELECT * FROM manuscript_books WHERE id = ?", (book_id,)).fetchone()
    chapters = conn.execute("SELECT * FROM manuscript_chapters WHERE book_id = ? AND published = 1 ORDER BY chapter_number", (book_id,)).fetchall()
    conn.close()
    if not book:
        abort(404)
    return render_template("blog_templates/novel.html", book=book, chapters=chapters)


@app.route("/kwsnyderwriting/novel/<int:book_id>/chapter/<int:chapter_id>")
@member_required
def view_chapter(book_id, chapter_id):
    conn = get_db()
    chapter = conn.execute("SELECT * FROM manuscript_chapters WHERE id = ? AND book_id = ? AND published = 1", (chapter_id, book_id)).fetchone()
    book = conn.execute("SELECT * FROM manuscript_books WHERE id = ?", (book_id,)).fetchone()
    prev_chapter = conn.execute("SELECT id FROM manuscript_chapters WHERE book_id = ? AND chapter_number < ? AND published = 1 ORDER BY chapter_number DESC LIMIT 1", (book_id, chapter["chapter_number"] if chapter else 0)).fetchone()
    next_chapter = conn.execute("SELECT id FROM manuscript_chapters WHERE book_id = ? AND chapter_number > ? AND published = 1 ORDER BY chapter_number LIMIT 1", (book_id, chapter["chapter_number"] if chapter else 0)).fetchone()
    conn.close()
    if not chapter or not book:
        abort(404)
    return render_template("blog_templates/chapter.html", book=book, chapter=chapter, previous=prev_chapter, next=next_chapter)


@app.route("/kwsnyderwriting/novel/<int:book_id>/chapter/<int:chapter_id>/feedback", methods=["POST"])
@member_required
def submit_reader_feedback(book_id, chapter_id):
    feedback = request.form.get("feedback", "").strip()
    if not feedback:
        return redirect(url_for("view_chapter", book_id=book_id, chapter_id=chapter_id, feedback_error="Please enter your feedback before submitting."))
    if len(feedback) > 20000:
        return redirect(url_for("view_chapter", book_id=book_id, chapter_id=chapter_id, feedback_error="Please keep feedback under 20,000 characters."))
    member_id = session.get("member_id")
    conn = get_db()
    chapter = conn.execute("SELECT id, book_id, chapter_number, title FROM manuscript_chapters WHERE id = ? AND book_id = ? AND published = 1", (chapter_id, book_id)).fetchone()
    book = conn.execute("SELECT id, title FROM manuscript_books WHERE id = ?", (book_id,)).fetchone()
    member = conn.execute("SELECT email FROM members WHERE id = ?", (member_id,)).fetchone()
    if not chapter or not book or not member:
        conn.close()
        abort(404)
    subject = f"Reader Feedback — {book['title']} — Chapter {chapter['chapter_number']}: {chapter['title']}"
    if _is_email_blocked(conn, member["email"]):
        conn.close()
        return redirect(url_for("view_chapter", book_id=book_id, chapter_id=chapter_id, feedback_sent="1"))
    conn.execute("INSERT INTO inbox_messages(message_type, name, email, subject, message, post_id, book_id, chapter_id, member_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", ("reader_feedback", "Subscriber Reader", member["email"], subject, feedback, None, book_id, chapter_id, member_id))
    conn.commit()
    conn.close()
    try:
        from push_notifications import send_push
        send_push("New reader feedback", subject[:90],
                  url="/admin#tab-inbox", tag="inbox-feedback")
    except Exception:
        pass
    return redirect(url_for("view_chapter", book_id=book_id, chapter_id=chapter_id, feedback_sent="1"))


# Contact and services share one fail-closed, server-verified bot check.
def _turnstile_site_key():
    if os.environ.get("TURNSTILE_SECRET_KEY", "").strip():
        return os.environ.get("TURNSTILE_SITE_KEY", "").strip()
    return ""


def _turnstile_ok(message_type):
    import requests

    secret = os.environ.get("TURNSTILE_SECRET_KEY", "").strip()
    token = request.form.get("cf-turnstile-response", "")
    if not _turnstile_site_key() or not token or len(token) > 2048:
        return False
    try:
        res = requests.post(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data={"secret": secret, "response": token}, timeout=(3, 5),
        )
        res.raise_for_status()
        result = res.json()
    except (ValueError, requests.RequestException):
        return False
    host = result.get("hostname") if isinstance(result, dict) else None
    return bool(host in (app.config["MAIN_DOMAIN"], "www." + app.config["MAIN_DOMAIN"])
                and result.get("success") is True
                and result.get("action") == message_type)


def _forward_message_email(name, email, subject, message, message_type):
    """Forward an accepted message to the site owner via the same Resend
    setup the store already uses. Her address stays in SERVICES_NOTIFY_EMAIL_TO on
    the server and never appears on the site. Never raises."""
    try:
        import json as _json
        import urllib.request as _urlreq
        resend_key = (os.environ.get("RESEND_API_KEY") or "").strip()
        notify_to = (os.environ.get("SERVICES_NOTIFY_EMAIL_TO") or "").strip()
        if not resend_key or not notify_to:
            print("[inbox] email forward skipped: RESEND_API_KEY or SERVICES_NOTIFY_EMAIL_TO not set", flush=True)
            return False

        def _clean(s):
            return (s or "").replace("\r", " ").replace("\n", " ").strip()

        kind = "Service request" if message_type == "service" else "Website message"
        body = "\n".join([
            "New %s from snyderscriptorium.com" % kind.lower(),
            "",
            "Name: %s" % _clean(name),
            "Email: %s" % _clean(email),
            "Subject: %s" % _clean(subject),
            "",
            message or "",
            "",
            "---",
            "The sender address is self-reported and has not been verified.",
            "It is also saved in your admin inbox: https://www.snyderscriptorium.com/admin#tab-inbox",
        ])
        payload = {
            "from": (os.environ.get("NOTIFY_EMAIL_FROM") or "").strip() or "orders@snyderscriptorium.com",
            "to": [notify_to],
            "subject": "[Snyder Scriptorium] New " + kind.lower(),
            "text": body,
        }
        req = _urlreq.Request(
            "https://api.resend.com/emails",
            data=_json.dumps(payload).encode("utf-8"),
            headers={"Authorization": "Bearer " + resend_key, "Content-Type": "application/json",
                     "User-Agent": "SnyderScriptorium/1.0"},
            method="POST",
        )
        with _urlreq.urlopen(req, timeout=5):
            return True
    except Exception:
        app.logger.warning("Inbox message saved but email forwarding failed")
        return False


_SERVICE_CHOICES = [
    "Letter from Santa — $5",
    "Custom letter — $15",
    "Copywriting project",
    "Content creation",
    "Technical writing",
    "Something else",
]


def _message_form_context(message_type, **extra):
    ctx = {
        "turnstile_site_key": _turnstile_site_key(),
        "message_type": message_type,
        "service_choices": _SERVICE_CHOICES,
    }
    ctx.update(extra)
    return ctx


def _handle_message_submission(message_type):
    """Shared POST handler for /contact and /services."""
    template = "services.html" if message_type == "service" else "contact.html"
    if request.content_length is None or request.content_length > 32768:
        abort(413)
    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip()
    subject = request.form.get("subject", "").strip()
    message = request.form.get("message", "").strip()
    service = ""
    if message_type == "service":
        service = request.form.get("service", "").strip()
        subject = "Service request: " + service if service else "Service request"

    def render(**extra):
        ctx = _message_form_context(message_type, name=name, email=email,
                                    subject=subject, message=message, service=service, **extra)
        return render_template(template, **ctx)

    if not _turnstile_site_key():
        return render(error="This form is temporarily unavailable."), 503
    if request.form.get("website"):
        return render(error="The request could not be accepted."), 400
    import re
    if (not name or len(name) > 100 or len(email) > 254 or len(subject) > 150
            or not message or len(message) > 4000
            or not re.fullmatch(r"[A-Za-z0-9.!#$&'*+/=^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", email)
            or (message_type == "service" and service not in _SERVICE_CHOICES)):
        return render(error="Check your name, email and message and try again."), 400
    if not _turnstile_ok(message_type):
        return render(error="The bot check did not pass. Please try again."), 400
    conn = get_db()
    if _is_email_blocked(conn, email):
        conn.close()
        return render(error="The request could not be accepted."), 400
    conn.execute(
        "INSERT INTO inbox_messages(message_type, name, email, subject, message) VALUES (?, ?, ?, ?, ?)",
        (message_type, name, email, subject, message),
    )
    conn.commit()
    conn.close()
    try:
        from push_notifications import send_push
        send_push("New service request" if message_type == "service" else "New website message",
                  "Open your admin inbox to read it.",
                  url="/admin#tab-inbox", tag="inbox-" + message_type)
    except Exception:
        pass
    if message_type == "service":
        _forward_message_email(name, email, subject, message, message_type)
    return redirect(url_for("services" if message_type == "service" else "contact", sent="1") + ("#service-request" if message_type == "service" else ""), code=303)


def _message_success():
    if request.args.get("sent") == "1":
        return "Your message was received. Thank you for reaching out."


@app.route("/contact", methods=["GET", "POST"])
def contact():
    if request.method == "POST":
        return _handle_message_submission("contact")
    return render_template("contact.html",
                           **_message_form_context("contact",
                                                   subject=request.args.get("subject", "")[:150],
                                                   message=request.args.get("message", "")[:4000],
                                                   success=_message_success()))


@app.route("/services", methods=["GET", "POST"])
def services():
    if request.method == "POST":
        return _handle_message_submission("service")
    return render_template("services.html", **_message_form_context("service", success=_message_success()))


# NOTE: /store is served by the store blueprint (store.store_home in store.py),
# which renders the storefront with live product data and honors STORE_VISIBLE.
# (STORE_VISIBLE itself lives in store.py; the blueprint gates the routes.)


@app.route("/merch")
def merch_shop():
    return render_template("merch.html")


@app.route("/admin")
def admin_dashboard():
    if not require_admin():
        return redirect(url_for("admin_login_page"))
    return render_template("admin.html", logged_in=True)


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login_page():
    if request.method == "GET":
        if require_admin():
            return redirect(url_for("admin_dashboard"))
        return render_template("admin_login.html")

    password = request.form.get("password", "")
    configured_password = os.environ.get("ADMIN_PASSWORD", "").strip()
    if not configured_password:
        return render_template("admin_login.html", login_error="Admin password is not configured on the server.")
    if password == configured_password:
        session.clear()
        session.permanent = False
        session["admin_logged_in"] = True
        session["admin_auth_version"] = ADMIN_AUTH_VERSION
        return redirect(url_for("admin_dashboard"))
    return render_template("admin_login.html", login_error="The admin password was not recognized.")


@app.route("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login_page"))


@app.route("/admin/inbox")
@admin_required
def admin_inbox():
    return render_template("admin_inbox.html")


@app.route("/api/inbox", methods=["GET"])
@admin_required
def get_inbox():
    status = request.args.get("status", "").strip()
    conn = get_db()
    rows = conn.execute("SELECT * FROM inbox_messages WHERE status = ? ORDER BY id DESC", (status,)).fetchall() if status else conn.execute("SELECT * FROM inbox_messages ORDER BY id DESC").fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])


@app.route("/api/inbox/<int:message_id>", methods=["PATCH"])
@admin_required
def update_inbox_message(message_id):
    data = request.get_json() or {}
    status = str(data.get("status", "")).strip()
    allowed = {"new", "open", "in_progress", "resolved", "archived"}
    conn = get_db()
    row = conn.execute("SELECT id FROM inbox_messages WHERE id = ?", (message_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Inbox message not found."}), 404
    if status and status not in allowed:
        conn.close()
        return jsonify({"error": "Invalid inbox status."}), 400
    is_read = data.get("is_read", None)
    if status:
        conn.execute("UPDATE inbox_messages SET status = ?, is_read = 1 WHERE id = ?", (status, message_id))
    elif is_read is not None:
        conn.execute("UPDATE inbox_messages SET is_read = ? WHERE id = ?", (1 if is_read else 0, message_id))
    else:
        conn.execute("UPDATE inbox_messages SET is_read = 1 WHERE id = ?", (message_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/inbox/count")
@admin_required
def inbox_unread_count():
    conn = get_db()
    # Aliased column + key access: production Postgres returns dict rows,
    # where fetchone()[0] raises KeyError. (Worked on SQLite by accident.)
    unread = conn.execute("SELECT COUNT(*) AS n FROM inbox_messages WHERE is_read = 0").fetchone()
    total = conn.execute("SELECT COUNT(*) AS n FROM inbox_messages").fetchone()
    conn.close()
    return jsonify({"unread": int(unread["n"] or 0), "total": int(total["n"] or 0)})


def _is_email_blocked(conn, email):
    email = (email or "").strip().lower()
    if not email:
        return False
    try:
        row = conn.execute("SELECT 1 FROM blocked_senders WHERE email = ?", (email,)).fetchone()
    except Exception:
        return False
    return bool(row)


@app.route("/api/inbox/<int:message_id>/block-email", methods=["POST"])
@admin_required
def block_inbox_email(message_id):
    conn = get_db()
    msg = conn.execute("SELECT id, email FROM inbox_messages WHERE id = ?", (message_id,)).fetchone()
    if not msg:
        conn.close()
        return jsonify({"error": "Inbox message not found."}), 404
    email = (msg["email"] or "").strip().lower()
    if not email:
        conn.close()
        return jsonify({"error": "This message has no email address to block."}), 400
    if not conn.execute("SELECT 1 FROM blocked_senders WHERE email = ?", (email,)).fetchone():
        conn.execute("INSERT INTO blocked_senders (email) VALUES (?)", (email,))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "email": email})


@app.route("/api/blocked-senders")
@admin_required
def list_blocked_senders():
    conn = get_db()
    rows = conn.execute("SELECT email, created_at FROM blocked_senders ORDER BY created_at DESC").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/blocked-senders/<path:email>", methods=["DELETE"])
@admin_required
def unblock_sender(email):
    conn = get_db()
    conn.execute("DELETE FROM blocked_senders WHERE email = ?", ((email or "").strip().lower(),))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/manifest.webmanifest")
def pwa_manifest():
    import json as _json
    manifest = {
        "name": "K.W. Snyder Writing",
        "short_name": "Snyder Writing",
        "description": "K.W. Snyder Writing: the private writing library. Sign in to read.",
        "start_url": "/kwsnyderwriting/login",
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#F7F1E6",
        "theme_color": "#5C4033",
        "icons": [
            {"src": "/static/pwa/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/pwa/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {"src": "/static/pwa/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    return Response(_json.dumps(manifest), mimetype="application/manifest+json")


@app.route("/sw.js")
def pwa_service_worker():
    return send_from_directory(os.path.join(basedir, "static", "pwa"), "sw.js",
                               mimetype="application/javascript")


@app.route("/api/push/vapid-public-key")
@admin_required
def push_vapid_public_key():
    from push_notifications import vapid_public_key
    key = vapid_public_key()
    if not key:
        return jsonify({"error": "Push notifications are not configured on the server."}), 503
    return jsonify({"publicKey": key})


@app.route("/api/push/subscribe", methods=["POST"])
@admin_required
def push_subscribe():
    data = request.get_json() or {}
    endpoint = (data.get("endpoint") or "").strip()
    keys = data.get("keys") or {}
    p256dh = (keys.get("p256dh") or "").strip()
    auth = (keys.get("auth") or "").strip()
    if not endpoint or not p256dh or not auth:
        return jsonify({"error": "Invalid push subscription."}), 400
    conn = get_db()
    conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
    conn.execute(
        "INSERT INTO push_subscriptions (endpoint, p256dh, auth) VALUES (?, ?, ?)",
        (endpoint, p256dh, auth),
    )
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/push/unsubscribe", methods=["POST"])
@admin_required
def push_unsubscribe():
    data = request.get_json() or {}
    endpoint = (data.get("endpoint") or "").strip()
    conn = get_db()
    if endpoint:
        conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
        conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/push/test", methods=["POST"])
@admin_required
def push_test():
    from push_notifications import send_push
    ok = send_push("Snyder Scriptorium", "Push notifications are working on this device.",
                   url="/admin#tab-inbox", tag="push-test")
    if not ok:
        return jsonify({"error": "No push subscriptions found or push is not configured."}), 400
    return jsonify({"success": True})


@app.route("/api/drafts", methods=["GET"])
@admin_required
def get_drafts():
    conn = get_db()
    rows = conn.execute("SELECT id, title, category, content, date_created AS date, cabinet_section FROM drafts ORDER BY id DESC").fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])


@app.route("/api/drafts", methods=["POST"])
@admin_required
def create_draft():
    data = request.get_json() or {}
    title = str(data.get("title", "Untitled Draft")).strip() or "Untitled Draft"
    category = str(data.get("category", "curations")).strip()
    content = str(data.get("content", ""))
    date_created = str(data.get("date", "")).strip() or now_string()
    conn = get_db()
    draft_id = insert_and_get_id(conn, "INSERT INTO drafts(title, category, content, date_created, cabinet_section) VALUES (?, ?, ?, ?, ?)", (title, category, content, date_created, cabinet_section_value(data.get("cabinetSection"))))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "id": draft_id}), 201


@app.route("/api/drafts/<int:draft_id>", methods=["GET"])
@admin_required
def get_draft(draft_id):
    conn = get_db()
    row = conn.execute("SELECT id, title, category, content, date_created AS date, cabinet_section FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "Draft not found"}), 404
    return jsonify(dict(row))


@app.route("/api/drafts/<int:draft_id>", methods=["PUT"])
@admin_required
def update_draft(draft_id):
    data = request.get_json() or {}
    conn = get_db()
    row = conn.execute("SELECT id, cabinet_section FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Draft not found"}), 404
    conn.execute("UPDATE drafts SET title = ?, category = ?, content = ?, date_created = ?, cabinet_section = ? WHERE id = ?", (str(data.get("title", "Untitled Draft")).strip() or "Untitled Draft", str(data.get("category", "curations")).strip(), str(data.get("content", "")), str(data.get("date", "")).strip() or now_string(), cabinet_section_value(data.get("cabinetSection"), row["cabinet_section"]), draft_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/drafts/<int:draft_id>", methods=["DELETE"])
@admin_required
def delete_draft(draft_id):
    conn = get_db()
    cur = conn.execute("DELETE FROM drafts WHERE id = ?", (draft_id,))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        return jsonify({"error": "Draft not found"}), 404
    return jsonify({"success": True})


@app.route("/api/published", methods=["GET"])
@admin_required
def get_published():
    page = max(1, _safe_int(request.args.get("page", 1), 1))
    per_page = min(1000, max(1, _safe_int(request.args.get("per_page", 15), 15)))
    offset = (page - 1) * per_page
    conn = get_db()
    total = conn.execute("SELECT COUNT(*) AS n FROM published_posts").fetchone()["n"]
    rows = conn.execute("SELECT id, title, category, category_name, content, date_published AS date, access_level, cabinet_section FROM published_posts ORDER BY id DESC LIMIT ? OFFSET ?", (per_page, offset)).fetchall()
    conn.close()
    pages = (total + per_page - 1) // per_page
    return jsonify({"posts": [dict(row) for row in rows], "page": page, "pages": pages, "total": total, "per_page": per_page})


@app.route("/api/published", methods=["POST"])
@admin_required
def create_published():
    data = request.get_json() or {}
    title = str(data.get("title", "Untitled Post")).strip() or "Untitled Post"
    category = str(data.get("category", "curations")).strip()
    content = str(data.get("content", ""))
    date_published = str(data.get("date", "")).strip() or now_string()
    access = "members" if data.get("accessLevel") == "members" or category in WRITING_CATEGORIES else "public"
    conn = get_db()
    post_id = insert_and_get_id(conn, "INSERT INTO published_posts(title, category, category_name, content, date_published, access_level, cabinet_section) VALUES (?, ?, ?, ?, ?, ?, ?)", (title, category, category_label(category), content, date_published, access, cabinet_section_value(data.get("cabinetSection"))))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "id": post_id}), 201


@app.route("/api/blog/upload-image", methods=["POST"])
@admin_required
def blog_upload_image():
    """Upload a photo from the admin blog editor. Stores in DB (survives redeploys)."""
    from store import _validate_upload, store_image_data
    storage = request.files.get("photo") or request.files.get("image") or request.files.get("file")
    if not storage:
        return jsonify({"error": "No photo was attached."}), 400
    try:
        data, mime = _validate_upload(storage)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    conn = get_db()
    try:
        url = store_image_data(conn, data, mime)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"success": True, "url": url}), 201


@app.route("/api/blog/upload-video", methods=["POST"])
@admin_required
def blog_upload_video():
    """Upload a video from the admin blog editor. Stores in DB (survives
    redeploys); served with Range support at /blog/video/<id>."""
    from store import _validate_video_upload, store_video_data
    storage = request.files.get("video") or request.files.get("file")
    if not storage:
        return jsonify({"error": "No video was attached."}), 400
    try:
        data, mime = _validate_video_upload(storage)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    conn = get_db()
    try:
        url = store_video_data(conn, data, mime)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"success": True, "url": url}), 201


@app.route("/api/published/<int:post_id>", methods=["GET"])
@admin_required
def get_published_post(post_id):
    conn = get_db()
    row = conn.execute("SELECT id, title, category, category_name, content, date_published AS date, access_level, cabinet_section FROM published_posts WHERE id = ?", (post_id,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "Published post not found"}), 404
    return jsonify(dict(row))


@app.route("/api/published/<int:post_id>", methods=["PUT"])
@admin_required
def update_published_post(post_id):
    data = request.get_json() or {}
    title = str(data.get("title", "Untitled Post")).strip() or "Untitled Post"
    category = str(data.get("category", "curations")).strip()
    content = str(data.get("content", ""))
    access = "members" if data.get("accessLevel") == "members" or category in WRITING_CATEGORIES else "public"
    conn = get_db()
    row = conn.execute("SELECT id, cabinet_section FROM published_posts WHERE id = ?", (post_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Post not found"}), 404
    conn.execute("UPDATE published_posts SET title = ?, category = ?, category_name = ?, content = ?, access_level = ?, cabinet_section = ? WHERE id = ?", (title, category, category_label(category), content, access, cabinet_section_value(data.get("cabinetSection"), row["cabinet_section"]), post_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


def remember_removed_title(conn, post_id):
    """Keep a removed post's title so the stats can still name it."""
    row = conn.execute("SELECT title FROM published_posts WHERE id = ?", (post_id,)).fetchone()
    if row:
        conn.execute("INSERT INTO site_content(key,value,updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at", ("removed_post_title:%d" % post_id, row["title"] or "", datetime.now().isoformat()))


@app.route("/api/published/<int:post_id>", methods=["DELETE"])
@admin_required
def delete_published_post(post_id):
    conn = get_db()
    remember_removed_title(conn, post_id)
    cur = conn.execute("DELETE FROM published_posts WHERE id = ?", (post_id,))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        return jsonify({"error": "Published post not found"}), 404
    return jsonify({"success": True})


@app.route("/api/published/<int:post_id>/unpublish", methods=["POST"])
@admin_required
def unpublish_post(post_id):
    conn = get_db()
    row = conn.execute("SELECT title, category, content, date_published, cabinet_section FROM published_posts WHERE id = ?", (post_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Published post not found"}), 404
    conn.execute("INSERT INTO drafts(title, category, content, date_created, cabinet_section) VALUES (?, ?, ?, ?, ?)", (row["title"], row["category"], row["content"], row["date_published"], row["cabinet_section"]))
    remember_removed_title(conn, post_id)
    conn.execute("DELETE FROM published_posts WHERE id = ?", (post_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/manuscripts", methods=["GET"])
@admin_required
def get_manuscripts():
    conn = get_db()
    books = conn.execute("SELECT b.id, b.title, b.description, (SELECT COUNT(*) FROM manuscript_chapters c WHERE c.book_id = b.id) AS chapter_count, (SELECT COUNT(*) FROM manuscript_chapters c WHERE c.book_id = b.id AND c.published = 1) AS published_chapter_count FROM manuscript_books b ORDER BY b.id DESC").fetchall()
    conn.close()
    return jsonify({"books": [dict(row) for row in books]})


@app.route("/api/manuscripts", methods=["POST"])
@admin_required
def create_manuscript():
    data = request.get_json() or {}
    title = str(data.get("title", "")).strip()
    description = str(data.get("description", ""))
    if not title:
        return jsonify({"error": "A title is required."}), 400
    conn = get_db()
    book_id = insert_and_get_id(conn, "INSERT INTO manuscript_books(title, description, date_created, updated_at) VALUES (?, ?, ?, ?)", (title, description, now_string(), now_string()))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "id": book_id}), 201


@app.route("/api/manuscripts/<int:book_id>", methods=["GET"])
@admin_required
def get_manuscript(book_id):
    conn = get_db()
    book = conn.execute("SELECT * FROM manuscript_books WHERE id = ?", (book_id,)).fetchone()
    chapters = conn.execute("SELECT * FROM manuscript_chapters WHERE book_id = ? ORDER BY chapter_number", (book_id,)).fetchall()
    conn.close()
    if not book:
        return jsonify({"error": "Book not found"}), 404
    return jsonify({"book": dict(book), "chapters": [dict(row) for row in chapters]})


@app.route("/api/manuscripts/<int:book_id>", methods=["PUT"])
@admin_required
def update_manuscript(book_id):
    data = request.get_json() or {}
    conn = get_db()
    row = conn.execute("SELECT id FROM manuscript_books WHERE id = ?", (book_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Book not found"}), 404
    conn.execute("UPDATE manuscript_books SET title = ?, description = ?, updated_at = ? WHERE id = ?", (str(data.get("title", "")).strip(), str(data.get("description", "")), now_string(), book_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/manuscripts/<int:book_id>", methods=["DELETE"])
@admin_required
def delete_manuscript(book_id):
    conn = get_db()
    row = conn.execute("SELECT id FROM manuscript_books WHERE id = ?", (book_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Book not found"}), 404
    conn.execute("DELETE FROM manuscript_chapters WHERE book_id = ?", (book_id,))
    conn.execute("DELETE FROM manuscript_books WHERE id = ?", (book_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/manuscripts/<int:book_id>/chapters", methods=["POST"])
@admin_required
def create_chapter(book_id):
    data = request.get_json() or {}
    chapter_number = _safe_int(data.get("chapter_number", 0), 0)
    title = str(data.get("title", "Untitled Chapter")).strip() or "Untitled Chapter"
    content = str(data.get("content", ""))
    published = 1 if data.get("published") else 0
    conn = get_db()
    book = conn.execute("SELECT id FROM manuscript_books WHERE id = ?", (book_id,)).fetchone()
    if not book:
        conn.close()
        return jsonify({"error": "Book not found"}), 404
    chapter_id = insert_and_get_id(conn, "INSERT INTO manuscript_chapters(book_id, chapter_number, title, content, published, date_created, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)", (book_id, chapter_number, title, content, published, now_string(), now_string()))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "id": chapter_id}), 201


@app.route("/api/manuscripts/<int:book_id>/chapters/<int:chapter_id>")
@admin_required
def get_chapter(book_id, chapter_id):
    conn = get_db()
    row = conn.execute("SELECT * FROM manuscript_chapters WHERE id = ? AND book_id = ?", (chapter_id, book_id)).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "Chapter not found"}), 404
    return jsonify(dict(row))


@app.route("/api/manuscripts/<int:book_id>/chapters/<int:chapter_id>", methods=["PUT"])
@admin_required
def update_chapter(book_id, chapter_id):
    data = request.get_json() or {}
    conn = get_db()
    row = conn.execute("SELECT id FROM manuscript_chapters WHERE id = ? AND book_id = ?", (chapter_id, book_id)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Chapter not found"}), 404
    conn.execute("UPDATE manuscript_chapters SET chapter_number = ?, title = ?, content = ?, published = ?, updated_at = ? WHERE id = ? AND book_id = ?", (_safe_int(data.get("chapter_number", 0), 0), str(data.get("title", "Untitled Chapter")).strip() or "Untitled Chapter", str(data.get("content", "")), 1 if data.get("published") else 0, now_string(), chapter_id, book_id))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


@app.route("/api/manuscripts/<int:book_id>/chapters/<int:chapter_id>", methods=["DELETE"])
@admin_required
def delete_chapter(book_id, chapter_id):
    conn = get_db()
    cur = conn.execute("DELETE FROM manuscript_chapters WHERE id = ? AND book_id = ?", (chapter_id, book_id))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        return jsonify({"error": "Chapter not found"}), 404
    return jsonify({"success": True})


# ---------------------------------------------------------------------------
# ScriptSmith website sync (token-authenticated, NOT the admin session).
#
# Only a ScriptSmith holding a token minted from the admin page can use
# these routes. Tokens are stored as SHA-256 hashes only; the plaintext
# token is returned exactly once, at mint time, and is never stored,
# logged, or included in any error response.
# ---------------------------------------------------------------------------

def _site_sync_token_row():
    """Validate the Bearer token; return its row, or None when invalid."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    token = auth[7:].strip()
    if not token:
        return None
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    # A DB failure here must not 500: the caller treats a None row as an
    # invalid/revoked token and answers 401.
    try:
        conn = get_db()
    except Exception:
        return None
    try:
        row = conn.execute(
            "SELECT id, label, created_at, last_used_at, revoked FROM site_sync_tokens WHERE token_hash = ?",
            (token_hash,),
        ).fetchone()
    except Exception:
        return None
    finally:
        conn.close()
    if not row or row["revoked"]:
        return None
    return row


def _require_site_sync_token():
    """Return (row, error_response); error_response is None when valid."""
    row = _site_sync_token_row()
    if row is None:
        return None, (jsonify({"error": "Invalid or revoked sync token."}), 401)
    conn = get_db()
    try:
        conn.execute(
            "UPDATE site_sync_tokens SET last_used_at = ? WHERE id = ?",
            (now_string(), row["id"]),
        )
        conn.commit()
    finally:
        conn.close()
    return row, None


@app.route("/api/site-sync/tokens", methods=["GET"])
@admin_required
def list_site_sync_tokens():
    conn = get_db()
    rows = conn.execute(
        "SELECT id, label, created_at, last_used_at, revoked FROM site_sync_tokens ORDER BY id DESC"
    ).fetchall()
    conn.close()
    # Hashes are never returned; only metadata the admin needs to manage them.
    return jsonify({"tokens": [dict(row) for row in rows]})


@app.route("/api/site-sync/tokens", methods=["POST"])
@admin_required
def mint_site_sync_token():
    data = request.get_json() or {}
    label = str(data.get("label", "")).strip() or "ScriptSmith"
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    conn = get_db()
    token_id = insert_and_get_id(
        conn,
        "INSERT INTO site_sync_tokens(token_hash, label, created_at, revoked) VALUES (?, ?, ?, 0)",
        (token_hash, label, now_string()),
    )
    conn.commit()
    conn.close()
    # Plaintext is returned exactly once, here. It is never stored or logged.
    return jsonify({"success": True, "id": token_id, "label": label, "token": token}), 201


@app.route("/api/site-sync/tokens/<int:token_id>/revoke", methods=["POST"])
@admin_required
def revoke_site_sync_token(token_id):
    conn = get_db()
    cur = conn.execute(
        "UPDATE site_sync_tokens SET revoked = 1 WHERE id = ?", (token_id,)
    )
    conn.commit()
    # Read rowcount BEFORE closing: on psycopg it is unreliable once the
    # connection is closed.
    revoked_rows = cur.rowcount
    conn.close()
    if revoked_rows == 0:
        return jsonify({"error": "Token not found."}), 404
    return jsonify({"success": True})


@app.route("/api/site-sync/manuscripts", methods=["GET"])
def site_sync_list_manuscripts():
    _, error = _require_site_sync_token()
    if error:
        return error
    conn = get_db()
    books = conn.execute(
        "SELECT b.id, b.title, (SELECT COUNT(*) FROM manuscript_chapters c WHERE c.book_id = b.id) AS chapter_count FROM manuscript_books b ORDER BY b.id DESC"
    ).fetchall()
    conn.close()
    return jsonify({"books": [dict(row) for row in books]})


@app.route("/api/site-sync/manuscripts/<int:book_id>", methods=["GET"])
def site_sync_get_manuscript(book_id):
    _, error = _require_site_sync_token()
    if error:
        return error
    conn = get_db()
    book = conn.execute("SELECT * FROM manuscript_books WHERE id = ?", (book_id,)).fetchone()
    chapters = conn.execute("SELECT * FROM manuscript_chapters WHERE book_id = ? ORDER BY chapter_number", (book_id,)).fetchall()
    conn.close()
    if not book:
        return jsonify({"error": "Book not found."}), 404
    return jsonify({"book": dict(book), "chapters": [dict(row) for row in chapters]})


@app.route("/api/site-sync/manuscripts", methods=["POST"])
def site_sync_create_manuscript():
    _, error = _require_site_sync_token()
    if error:
        return error
    data = request.get_json() or {}
    title = str(data.get("title", "")).strip()
    description = str(data.get("description", ""))
    if not title:
        return jsonify({"error": "A title is required."}), 400
    conn = get_db()
    book_id = insert_and_get_id(
        conn,
        "INSERT INTO manuscript_books(title, description, date_created, updated_at) VALUES (?, ?, ?, ?)",
        (title, description, now_string(), now_string()),
    )
    conn.commit()
    conn.close()
    return jsonify({"success": True, "id": book_id}), 201


@app.route("/api/site-sync/manuscripts/<int:book_id>/chapters", methods=["PUT"])
def site_sync_replace_chapters(book_id):
    _, error = _require_site_sync_token()
    if error:
        return error
    data = request.get_json() or {}
    chapters = data.get("chapters", [])
    if not isinstance(chapters, list):
        return jsonify({"error": "chapters must be a list."}), 400
    conn = get_db()
    book = conn.execute("SELECT id FROM manuscript_books WHERE id = ?", (book_id,)).fetchone()
    if not book:
        conn.close()
        return jsonify({"error": "Book not found."}), 404
    existing = conn.execute(
        "SELECT id, chapter_number FROM manuscript_chapters WHERE book_id = ? ORDER BY chapter_number",
        (book_id,),
    ).fetchall()
    for index, chapter in enumerate(chapters):
        number = index + 1
        chapter = chapter if isinstance(chapter, dict) else {}
        title = str(chapter.get("title", "Untitled Chapter")).strip() or "Untitled Chapter"
        content = str(chapter.get("content", ""))
        if index < len(existing):
            # Preserve the existing row (and its published flag). Renumbering
            # in ascending order is safe against the UNIQUE(book_id,
            # chapter_number) constraint: each target number was either free
            # or freed by an earlier row's move.
            conn.execute(
                "UPDATE manuscript_chapters SET chapter_number = ?, title = ?, content = ?, updated_at = ? WHERE id = ?",
                (number, title, content, now_string(), existing[index]["id"]),
            )
        else:
            conn.execute(
                "INSERT INTO manuscript_chapters(book_id, chapter_number, title, content, published, date_created, updated_at) VALUES (?, ?, ?, ?, 0, ?, ?)",
                (book_id, number, title, content, now_string(), now_string()),
            )
    if len(existing) > len(chapters):
        conn.execute(
            "DELETE FROM manuscript_chapters WHERE book_id = ? AND chapter_number > ?",
            (book_id, len(chapters)),
        )
    conn.execute(
        "UPDATE manuscript_books SET updated_at = ? WHERE id = ?", (now_string(), book_id)
    )
    conn.commit()
    conn.close()
    return jsonify({"success": True, "chapter_count": len(chapters)})


@app.route("/api/about", methods=["GET"])
@admin_required
def get_about_content():
    conn = get_db()
    row = conn.execute("SELECT value FROM site_content WHERE key = 'about_content'").fetchone()
    conn.close()
    return jsonify({"content": row["value"] if row else ""})


@app.route("/api/about", methods=["PUT"])
@admin_required
def update_about_content():
    data = request.get_json() or {}
    content = str(data.get("content", ""))
    conn = get_db()
    row = conn.execute("SELECT key FROM site_content WHERE key = 'about_content'").fetchone()
    if row:
        conn.execute("UPDATE site_content SET value = ? WHERE key = 'about_content'", (content,))
    else:
        conn.execute("INSERT INTO site_content(key, value, updated_at) VALUES ('about_content', ?, ?)", (content, now_string()))
    conn.commit()
    conn.close()
    return jsonify({"success": True})


# ---------------------------------------------------------------------------
# ScriptSmith beta download page (private beta — passcode gated).
# Temporary distribution channel until the app ships on the Play Store.
# The APK itself is NOT committed to the repo (~47MB). Set SCRIPTSMITH_APK_URL
# to the current hosted APK link (e.g. a remote-storage URL) whenever a new
# beta build goes out. Leave it empty to show "coming soon".
# ---------------------------------------------------------------------------
SCRIPTSMITH_BETA_PASSCODE = "Trial1"
SCRIPTSMITH_APK_URL = "https://github.com/SnyderScriptorium/Scriptsmith/releases/download/beta/scriptsmith-beta.apk"
# Windows installer URL (GitHub release). Updated when a new Windows build is published.
SCRIPTSMITH_WINDOWS_URL = "https://github.com/SnyderScriptorium/Scriptsmith/releases/download/v0.1.0/ScriptSmith_0.1.0_x64-setup.exe"


@app.route("/scriptsmith-confirmed")
def scriptsmith_confirmed():
    return render_template("scriptsmith_confirmed.html")

@app.route("/scriptsmith-privacy")
def scriptsmith_privacy():
    return render_template("scriptsmith_privacy.html")

@app.route("/scriptsmith-terms")
def scriptsmith_terms():
    return render_template("scriptsmith_terms.html")


@app.route("/scriptsmith-reset-password")
def scriptsmith_reset_password():
    return render_template("scriptsmith_reset_password.html")


@app.route("/scriptsmith-version.json")
def scriptsmith_version():
    from flask import jsonify
    try:
        with open("scriptsmith-build.txt") as f:
            build = int(f.read().strip())
    except:
        build = 8
    return jsonify({"build": build, "apk_url": SCRIPTSMITH_APK_URL})


@app.route("/scriptsmith-beta", methods=["GET", "POST"])
def scriptsmith_beta():
    # Passcode is required on every visit — never remembered via session.
    if request.method == "POST":
        if request.form.get("passcode", "") == SCRIPTSMITH_BETA_PASSCODE:
            return render_template("scriptsmith_beta.html", unlocked=True,
                                   error=None, apk_url=SCRIPTSMITH_APK_URL,
                                   windows_url=SCRIPTSMITH_WINDOWS_URL)
        return render_template("scriptsmith_beta.html", unlocked=False,
                               error="Incorrect passcode. Try again.",
                               apk_url=SCRIPTSMITH_APK_URL,
                               windows_url=SCRIPTSMITH_WINDOWS_URL)
    return render_template("scriptsmith_beta.html", unlocked=False,
                           error=None, apk_url=SCRIPTSMITH_APK_URL,
                           windows_url=SCRIPTSMITH_WINDOWS_URL)


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
