import hashlib
import re
import sys
from flask import request, session, g
from analytics_common import classify_path, traffic_source_label, is_spam_referrer
from database import get_db


def _log_tracker_failure(where, exc):
    """Analytics must never break pages (hence the try/except: pass), but
    a silently-broken tracker is invisible — log it so Render logs show it."""
    print("[analytics-tracker] %s failed: %s" % (where, exc), file=sys.stderr, flush=True)

PUBLIC_CATEGORIES = {
    'curations': 'Book Curations',
    'reviews': 'Book Reviews',
    'curiosity': 'Curiosity Cabinet',
    'kwsnyderwriting': 'K. W. Snyder Writing',
}

# Exclude known crawlers, link-preview fetchers, uptime monitors, and common
# scripted HTTP clients from human pageview counts. This is a practical filter,
# not proof that every remaining request is a human.
BOT_RE = re.compile(
    r'(?:bot|crawler|spider|slurp|google-extended|googleother|googlebot|google-inspectiontool|adsbot-google|bingpreview|bingbot|yandex|baiduspider|duckduckbot|facebookexternalhit|facebot|twitterbot|linkedinbot|pinterestbot|embedly|quora link preview|whatsapp|telegrambot|applebot|semrush|ahrefs|mj12bot|dotbot|petalbot|bytespider|amazonbot|gptbot|claudebot|anthropic|perplexity|cohere-ai|meta-externalagent|meta-externalfetcher|headlesschrome|lighthouse|pagespeed|uptimerobot|statuscake|pingdom|site24x7|curl/|wget/|python-requests|python-urllib|go-http-client|java/|okhttp|scrapy|httpx|aiohttp)',
    re.I
)


def _source(referrer, utm_source=None):
    """Delegate to the shared referrer->source mapping in analytics_common."""
    return traffic_source_label(referrer, utm_source)


def _client_ip():
    # Cloudflare overwrites CF-Connecting-IP, so trust it when present.
    ip = (request.headers.get('CF-Connecting-IP') or '').strip()
    if ip:
        return ip
    fwd = (request.headers.get('X-Forwarded-For') or '').strip()
    if fwd:
        return fwd.split(',')[0].strip()
    return request.remote_addr or ''


def _visitor_key():
    ck = request.cookies.get('snyder_visitor_key')
    if ck:
        return ck
    # Reuse one key for the tracked pageview and Set-Cookie header.
    gk = getattr(g, '_snyder_visitor_key', None)
    if gk:
        return gk
    # Cookieless clients are grouped by IP+UA. This is approximate and may
    # merge people sharing a network or split visitors whose IP/UA changes.
    raw = _client_ip() + '|' + (request.headers.get('User-Agent', '') or '')
    gk = 'fp-' + hashlib.sha256(raw.encode('utf-8', 'ignore')).hexdigest()[:32]
    g._snyder_visitor_key = gk
    return gk


def _classify(path):
    """Classify a path via analytics_common, with a lazy store-slug lookup."""
    store_slug_to_id = None
    if (path or '').startswith('/store/book/'):
        conn = None
        try:
            conn = get_db()
            rows = conn.execute('SELECT slug, id FROM store_products').fetchall()
            store_slug_to_id = {}
            for row in rows:
                try:
                    slug, pid = row['slug'], row['id']
                except (TypeError, KeyError):
                    slug, pid = row[0], row[1]
                store_slug_to_id[slug] = pid
        except Exception:
            store_slug_to_id = None
        finally:
            # The old code closed only on success: an execute() failure
            # leaked the connection.
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return classify_path(path, store_slug_to_id)


def _is_trackable_page(path):
    """Return False for storefront assets/actions that are not page views."""
    path = path or '/'
    if path.startswith('/store/image/'):
        return False
    if path in ('/store/subscribe', '/store/unsubscribe'):
        return False
    return True


def _eligible_public_html_request(response):
    """Only count a successful, public HTML page load—not every HTTP request."""
    path = request.path or '/'
    if request.method != 'GET':
        return False
    if response.status_code != 200 or response.mimetype != 'text/html':
        return False
    if path.startswith(('/static/', '/api/', '/admin')):
        return False
    if not _is_trackable_page(path):
        return False
    if session.get('admin_logged_in') is True:
        return False
    user_agent = request.headers.get('User-Agent', '')
    if not user_agent or BOT_RE.search(user_agent):
        return False
    if is_spam_referrer(request.referrer or ''):
        return False
    return True


def register(app):
    # Idempotent: wsgi import-time boot and gunicorn post_worker_init run
    # the same registration sequence on the same app object. Re-registering
    # would stack duplicate before/after_request handlers and double-count
    # every page view. Same guard pattern as member_auth_guard.
    if getattr(app, "_canonical_analytics_registered", False):
        return

    # Record pageviews after Flask has generated the response. This prevents
    # redirects, 404/500 pages, POST actions, JSON/API responses, and
    # maintenance pages from inflating human pageview totals.
    @app.after_request
    def canonical_analytics_tracker(response):
        if not _eligible_public_html_request(response):
            return response

        path = request.path
        page_type, category, content_id = _classify(path)
        if category == 'kwsnyderwriting':
            # Private-library traffic is recorded in after_request by
            # canonical_analytics_member_reads, once the server has decided
            # the request: a 200 to an authorized member is a read, a
            # redirect to the membership/login page is a blocked attempt.
            # Recording it here would count attempts that never returned
            # content and could never carry a member id on blocked rows.
            return response

        visitor_key = _visitor_key()
        referrer = request.referrer or ''
        utm_source = (request.args.get('utm_source') or '').strip()[:64]
        conn = None
        try:
            conn = get_db()
            conn.execute(
                'INSERT INTO page_views(path,page_type,content_id,category,visitor_key,referrer,traffic_source,classified) VALUES (?,?,?,?,?,?,?,1)',
                (path, page_type, content_id, category, visitor_key, referrer, _source(referrer, utm_source)),
            )
            conn.commit()
        except Exception as exc:
            # Analytics must never break the page — but log it so a
            # silently-broken tracker is visible in Render logs.
            _log_tracker_failure("page_view insert for %s" % path, exc)
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

        return response

    @app.after_request
    def canonical_analytics_member_reads(response):
        # Private-library reads and blocked attempts, recorded only after
        # the server has decided the request. A 200 to an authorized member
        # is a read (with that member's id); a redirect to the membership
        # or login page is a blocked attempt (with the member id when the
        # visitor was signed in, else NULL). Anything else — a 404 for a
        # post that does not exist, an error, an admin preview — is
        # neither a read nor a blocked attempt and is not recorded.
        try:
            path = request.path
            if path.startswith(('/static/', '/api/', '/admin')):
                return response
            if not _is_trackable_page(path):
                return response
            if session.get('admin_logged_in') is True:
                return response
            user_agent = request.headers.get('User-Agent', '')
            if not user_agent or BOT_RE.search(user_agent):
                return response
            page_type, category, content_id = _classify(path)
            if category != 'kwsnyderwriting':
                return response
            location = response.headers.get('Location', '')
            member_id = session.get('member_id')
            if response.status_code == 200:
                try:
                    from app import member_has_access
                    if not member_has_access():
                        return response
                except Exception:
                    return response
                access_result = 'ok'
            elif response.status_code in (301, 302, 303) and (
                '/kwsnyderwriting/membership' in location or '/kwsnyderwriting/login' in location
            ):
                access_result = 'blocked'
            else:
                return response
            visitor_key = _visitor_key()
            referrer = request.referrer or ''
            if is_spam_referrer(referrer):
                return response
            utm_source = (request.args.get('utm_source') or '').strip()[:64]
            conn = None
            try:
                conn = get_db()
                conn.execute(
                    'INSERT INTO page_views(path,page_type,content_id,category,visitor_key,referrer,traffic_source,classified,member_id,access_result) VALUES (?,?,?,?,?,?,?,?,?,?)',
                    (path, page_type, content_id, category, visitor_key, referrer, _source(referrer, utm_source), 1, member_id, access_result),
                )
                conn.commit()
            except Exception as exc:
                # Analytics must never break the page — but log it so a
                # silently-broken tracker is visible in Render logs.
                _log_tracker_failure("member-read insert for %s" % path, exc)
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
        except Exception as exc:
            _log_tracker_failure("member-read tracking for %s" % request.path, exc)
        return response

    @app.after_request
    def canonical_analytics_cookie(response):
        if _is_trackable_page(request.path) and not request.path.startswith(('/static/', '/api/', '/admin')) and not request.cookies.get('snyder_visitor_key'):
            response.set_cookie(
                'snyder_visitor_key', _visitor_key(), max_age=31536000,
                httponly=True, samesite='Lax', secure=True
            )
        return response

    app._canonical_analytics_registered = True
