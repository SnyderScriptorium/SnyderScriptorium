"""Run on a fresh, disposable database only (SQLite default or local Postgres socket)."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from urllib.parse import urlparse, parse_qs
url = os.environ.get('DATABASE_URL', '')
if url and (
    urlparse(url).hostname or not parse_qs(urlparse(url).query).get('host', [''])[0].startswith('/tmp/')
    or os.environ.get('SNYDER_TEST_DISPOSABLE_DB') != '1'
):
    raise SystemExit('Refusing anything except an explicitly disposable local Postgres test socket')
import database, store, paypal_plan_bootstrap, canonical_analytics_tracker, requests
from analytics_common import _SPAM_PATTERNS
from base64 import b64decode

class Safeguard(unittest.TestCase):
    def test_existing_rows_unchanged(self):
        # Create schema and controlled fixtures before the ordinary boot under test.
        with tempfile.TemporaryDirectory() as t, patch.dict(os.environ, {'PAYPAL_CLIENT_ID':'test-client','PAYPAL_CLIENT_SECRET':'test-placeholder','PAYPAL_PLAN_INTRO_1':'test-alternate'}), patch.object(store,'STORE_IMAGE_DIR',t):
            if not database.using_postgres(): database.DATABASE=str(Path(t)/'test.db')
            database.init_db(); store.ensure_store_tables()
            from store_reviews import ensure_review_tables
            from draft_request_guard import ensure_table
            ensure_review_tables(); ensure_table()
            (Path(t)/'fixture.png').write_bytes(b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aXPkAAAAASUVORK5CYII='))
            c=database.get_db()
            def insert(table,cols,vals):
                return database.insert_and_get_id(c,'INSERT INTO '+table+'('+','.join(cols)+') VALUES ('+','.join('?' for _ in vals)+')',vals)
            insert('drafts',('title','category','content','date_created'),('Old private draft','journal','fixture draft','fixture date'))
            insert('published_posts',('title','category','category_name','content','date_published','access_level'),('Old published private','journal','journal','fixture private content','fixture date','members'))
            insert('published_posts',('title','category','category_name','content','date_published','access_level'),('A private current category','kw_short_stories','K. W. Snyder Writing','fixture story','fixture date','members'))
            for key,val in [('about_content','fixture custom about'),('paypal_intro_plan_id','test-stored-plan'),('paypal_membership_product_id','test-stored-product')]:
                c.execute('INSERT INTO site_content(key,value,updated_at) VALUES (?,?,?)',(key,val,'kept date'))
            prod=insert('store_products',('title','slug','cover_image_url','status','date_created','date_updated'),('Fixture title','fixture-title','/static/store_images/fixture.png','active','fixture date','fixture date'))
            insert('store_product_images',('product_id','image_url','date_created'),(prod,'/static/store_images/fixture.png','fixture date'))
            insert('page_views',('path','category','referrer','visitor_key','is_bot'),('/blog/journalism','journal','https://'+_SPAM_PATTERNS[0],'fixture visitor',0))
            c.commit(); c.close()
            def snapshot():
                c=database.get_db()
                tables=('drafts','published_posts','site_content','store_categories','store_products','store_product_images','store_images','page_views','members','subscriptions','store_orders')
                out={t:[dict(row) for row in c.execute('SELECT * FROM '+t+' ORDER BY 1').fetchall()] for t in tables}
                if database.using_postgres():
                    out['sequences']=[dict(row) for row in c.execute("SELECT sequencename,last_value FROM pg_sequences WHERE schemaname='public' ORDER BY sequencename").fetchall()]
                c.close(); return out
            before=snapshot()
            with patch.object(requests.sessions.Session,'request',side_effect=AssertionError('External provider calls prohibited')) as net, patch.object(paypal_plan_bootstrap,'ensure_paypal_plan',wraps=paypal_plan_bootstrap.ensure_paypal_plan) as bootstrap, patch.object(store,'_migrate_local_store_images',wraps=store._migrate_local_store_images) as images, patch.object(canonical_analytics_tracker,'run_bot_reclassify',wraps=canonical_analytics_tracker.run_bot_reclassify) as analytics:
                import wsgi
                wsgi.boot_app(wsgi.app)
                self.assertEqual(snapshot(),before)
                for action in (net,bootstrap,images,analytics): action.assert_not_called()
                self.assertEqual(wsgi.app.config['PAYPAL_PLAN_ID'],'test-stored-plan')
                self.assertEqual(os.environ['PAYPAL_PLAN_INTRO_1'],'test-alternate')
                with wsgi.app.test_client() as client:
                    for path in ('/blog/journalism','/store','/store/cart'):
                        self.assertEqual(client.get(path).status_code,200,path)
                    with client.session_transaction() as session:
                        session.update(admin_logged_in=True,admin_auth_version='2026-08-16-1')
                    self.assertEqual(client.get('/admin').status_code,200)
                net.assert_not_called()
            print('Verified on '+('PostgreSQL' if database.using_postgres() else 'SQLite')+': two ordinary boot calls; no outgoing provider calls, same rows/settings/sequences, same chosen plan, Journal/Store/Cart/Admin healthy.')

if __name__=='__main__':
    unittest.main()
