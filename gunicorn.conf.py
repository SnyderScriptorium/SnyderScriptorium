# Two sync workers instead of gunicorn's default of one. With a single
# worker, any request that stalls (slow query, hung upstream, long migration
# lock) blocks the entire site until it finishes. Two workers mean one stuck
# request can never take the whole site down by itself. Sessions are
# cookie-based, so workers are interchangeable.
workers = 2


def post_worker_init(worker):
    # Run the SAME boot sequence as wsgi.py import time (see wsgi.boot_app).
    # Which entry Render actually uses (wsgi:app per the Procfile, or
    # app:app) is an open item needing her Render logs; either way the
    # sequence is idempotent, so running it twice on the same app object
    # is a no-op instead of crashing the worker on a duplicate endpoint.
    from wsgi import boot_app
    boot_app(worker.wsgi)
