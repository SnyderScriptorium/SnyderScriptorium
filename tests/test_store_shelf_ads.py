import unittest
from unittest.mock import patch

from jinja2 import ChoiceLoader, DictLoader
from test_membership_pause import app

import store


class StoreShelfAdsTest(unittest.TestCase):
    sections = ('Vintage', 'New', 'Used')
    host = 'https://www.snyderscriptorium.com'

    def setUp(self):
        self.conn = store.get_db()
        for index, section in enumerate(self.sections):
            self.conn.execute(
                "INSERT INTO store_products (title, slug, category, status, "
                "stock_quantity, date_created, date_updated) VALUES (?, ?, ?, 'active', 1, '', '')",
                (f'{section} Shelf Fixture', f'shelf-fixture-{index}', section),
            )
        self.conn.commit()
        self.addCleanup(self.cleanup_products)

    def cleanup_products(self):
        self.conn.execute("DELETE FROM store_products WHERE slug LIKE 'shelf-fixture-%'")
        self.conn.commit()
        self.conn.close()

    def test_shelf_pages_are_separate_and_never_use_shared_code(self):
        fixture_tags = {
            f'ads/store-{shelf.lower()}-{size}.html': f'<p>fixture-ad-{shelf}-{size}</p>'
            for shelf in self.sections for size in ('mobile', 'leaderboard')
        }
        loader = app.jinja_env.loader
        with app.test_client() as client:
            headers = {'Sec-CH-Viewport-Width': '390'}
            store_home = client.get('/store', headers=headers, base_url=self.host)
            for shelf in self.sections:
                self.assertIn(f'href="/store/shelf/{shelf.lower()}"'.encode(), store_home.data)
                page = client.get(f'/store/shelf/{shelf.lower()}', headers=headers, base_url=self.host)
                self.assertEqual(page.status_code, 200)
                self.assertIn(f'{shelf} Shelf Fixture'.encode(), page.data)
                for other in set(self.sections) - {shelf}:
                    self.assertNotIn(f'{other} Shelf Fixture'.encode(), page.data)
                self.assertNotIn(b'aria-label="Footer advertisement"', page.data)
                self.assertIn('Sec-CH-Viewport-Width', page.headers['Vary'])
            with patch.object(app.jinja_env, 'loader', ChoiceLoader([DictLoader(fixture_tags), loader])), patch.object(app.jinja_env, 'cache', None):
                for width, size in [('390', 'mobile'), ('1200', 'leaderboard'), ('', None)]:
                    for shelf in self.sections:
                        page = client.get(f'/store/shelf/{shelf.lower()}', headers={'Sec-CH-Viewport-Width': width}, base_url=self.host)
                        self.assertEqual(page.data.count(b'fixture-ad-'), int(size is not None))
                        if size:
                            self.assertIn(f'fixture-ad-{shelf}-{size}'.encode(), page.data)
                        self.assertNotIn(b'bauval.org', page.data)
                for url in ('/store/cart', '/store/book/shelf-fixture-0', '/admin/store/preview', '/store/shelf/antique'):
                    self.assertNotIn(b'aria-label="Footer advertisement"', client.get(url, headers=headers, base_url=self.host).data)
                with client.session_transaction(base_url=self.host) as session:
                    session['member_logged_in'] = True
                self.assertNotIn(b'fixture-ad-', client.get('/store/shelf/new', headers=headers, base_url=self.host).data)
            with patch.object(app.jinja_env, 'loader', ChoiceLoader([DictLoader({'ads/store-new-mobile.html': 'single-ad-fixture'}), loader])), patch.object(app.jinja_env, 'cache', None):
                self.assertNotIn(b'single-ad-fixture', app.test_client().get('/store/shelf/new', headers=headers, base_url=self.host).data)
