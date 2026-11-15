"""Production WSGI entry point for Snyder Scriptorium."""

from app import app


def boot_app(flask_app):
    """Run the full boot/registration sequence on ``flask_app``.

    THE one boot sequence, shared by both entry points: this module calls
    it at import time (``gunicorn wsgi:app`` — what the Procfile uses) and
    ``gunicorn.conf.py:post_worker_init`` calls it too (``gunicorn app:app``).
    Every step is idempotent — register functions guard themselves (see
    ``member_auth_guard`` for the pattern) and the steps whose modules
    have no guard yet are guarded here by an app attribute — so running
    the sequence twice on the same app object is a no-op instead of
    crashing the worker with ``AssertionError: View function mapping is
    overwriting an existing endpoint function``.

    Order matters: ``init_db()`` first, then the store tables, then the
    review tables — ``store_reviews`` has ``REFERENCES store_orders(id)``,
    so creating reviews before the store tables fails on a fresh Postgres.
    """
    from database import init_db

    init_db()

    from store import store_bp, ensure_store_tables
    if "store" not in flask_app.blueprints:
        flask_app.register_blueprint(store_bp)
    ensure_store_tables()

    # Customer reviews live in their own module so the store.py
    # auto-restore workflow can never touch them.
    from store_reviews import reviews_bp, ensure_review_tables
    if "reviews" not in flask_app.blueprints:
        flask_app.register_blueprint(reviews_bp)
    ensure_review_tables()

    # Wire the live admin inbox/member actions after app.py and the base
    # database have been loaded. Module-level routes; re-import is a no-op.
    import inbox_admin_routes  # noqa: F401,E402

    from analytics_dashboard_v3 import register as register_analytics_v3
    register_analytics_v3(flask_app)

    # Apply the live storefront analytics corrections after the dashboard
    # routes exist. This keeps the shared dashboard intact while making
    # Store metrics fresh and book-level reporting reliable.
    # (FOLLOW-UP: fold this patch into analytics_dashboard_v3.py.)
    import store_analytics_patch  # noqa: F401,E402

    from draft_request_guard import register as register_draft_guard
    if not getattr(flask_app, "_draft_guard_registered", False):
        register_draft_guard(flask_app)
        flask_app._draft_guard_registered = True

    from paypal_plan_bootstrap import ensure_paypal_plan
    if not getattr(flask_app, "_paypal_plan_ensured", False):
        ensure_paypal_plan(flask_app)
        flask_app._paypal_plan_ensured = True

    from paypal_member_routes import register_paypal_member
    if not getattr(flask_app, "_paypal_member_registered", False):
        register_paypal_member(flask_app)
        flask_app._paypal_member_registered = True

    from member_auth_guard import register_member_auth_guard
    register_member_auth_guard(flask_app)

    from canonical_analytics_tracker import register as register_canonical_analytics
    register_canonical_analytics(flask_app)

    from subscriber_dashboard import register_subscriber_dashboard
    if not getattr(flask_app, "_subscriber_dashboard_registered", False):
        register_subscriber_dashboard(flask_app)
        flask_app._subscriber_dashboard_registered = True

    if not getattr(flask_app, "_no_cache_admin_registered", False):
        @flask_app.after_request
        def no_cache_admin(response):
            from flask import request
            if request.path.startswith("/admin"):
                response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                response.headers["Pragma"] = "no-cache"
                response.headers["Expires"] = "0"
            elif request.path in {
                "/static/admin_targeted_fixes.js",
                "/static/admin_editor.js",
                "/static/about_editor.js",
                "/static/admin_navigation.js",
                "/static/style.css",
            }:
                response.headers["Cache-Control"] = "no-cache, must-revalidate, max-age=0"
            return response

        flask_app._no_cache_admin_registered = True

    return flask_app


boot_app(app)
