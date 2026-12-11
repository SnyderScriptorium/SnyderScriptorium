import unittest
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

    def test_separate_shelf_documents_use_one_existing_footer_code(self):
        with app.test_client() as client:
            for width, variant in [('390', 'mobile'), ('1200', 'leaderboard'), ('', None)]:
                headers = {'Sec-CH-Viewport-Width': width}
                store_home = client.get('/store', headers=headers, base_url=self.host)
                exact_snippet = app.jinja_env.loader.get_source(app.jinja_env, f'ads/{variant}.html')[0].strip().encode() if variant else None
                for shelf in self.sections:
                    url = f'/store/shelf/{shelf.lower()}'
                    self.assertIn(f'href="{url}"'.encode(), store_home.data)
                    page = client.get(url, headers=headers, base_url=self.host)
                    self.assertEqual(page.status_code, 200)
                    self.assertIn(f'{shelf} Shelf Fixture'.encode(), page.data)
                    for other in set(self.sections) - {shelf}:
                        self.assertNotIn(f'{other} Shelf Fixture'.encode(), page.data)
                    self.assertEqual(page.data.count(b'https://bauval.org/22/'), int(variant is not None))
                    if exact_snippet:
                        self.assertIn(exact_snippet, page.data)
                    self.assertIn('Sec-CH-Viewport-Width', page.headers['Vary'])
            headers = {'Sec-CH-Viewport-Width': '390'}
            for url in ('/store/cart', '/store/checkout/cancel', '/store/book/shelf-fixture-0', '/admin/store/preview', '/store/shelf/antique'):
                self.assertNotIn(b'aria-label="Footer advertisement"', client.get(url, headers=headers, base_url=self.host).data)
            with client.session_transaction(base_url=self.host) as session:
                session['member_logged_in'] = True
            self.assertNotIn(b'bauval.org', client.get('/store/shelf/new', headers=headers, base_url=self.host).data)
