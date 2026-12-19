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

    def test_bookstore_pages_carry_top_and_footer_banners(self):
        # Footer unit by width; the top banner is always the mobile unit, so
        # every bookstore browsing page carries exactly two plain snippets.
        cases = [('390', 'rectangle'), ('1200', 'leaderboard'), ('', 'rectangle')]
        with app.test_client() as client:
            for width, footer_variant in cases:
                headers = {'Sec-CH-Viewport-Width': width} if width else {}
                store_home = client.get('/store', headers=headers, base_url=self.host)
                footer_snippet = app.jinja_env.loader.get_source(
                    app.jinja_env, f'ads/{footer_variant}.html')[0].strip().encode()
                top_snippet = app.jinja_env.loader.get_source(
                    app.jinja_env, 'ads/mobile.html')[0].strip().encode()
                for shelf in self.sections:
                    url = f'/store/shelf/{shelf.lower()}'
                    self.assertIn(f'href="{url}"'.encode(), store_home.data)
                    page = client.get(url, headers=headers, base_url=self.host)
                    self.assertEqual(page.status_code, 200)
                    self.assertIn(f'{shelf} Shelf Fixture'.encode(), page.data)
                    for other in set(self.sections) - {shelf}:
                        self.assertNotIn(f'{other} Shelf Fixture'.encode(), page.data)
                    self.assertEqual(page.data.count(b'https://bauval.org/22/'), 2)
                    self.assertIn(footer_snippet, page.data)
                    self.assertIn(top_snippet, page.data)
                    self.assertIn('Sec-CH-Viewport-Width', page.headers['Vary'])
                # Individual book page: top + bottom too.
                book = client.get('/store/book/shelf-fixture-0', headers=headers,
                                  base_url=self.host)
                self.assertEqual(book.status_code, 200)
                self.assertEqual(book.data.count(b'https://bauval.org/22/'), 2)
                self.assertIn(b'aria-label="Top advertisement"', book.data)
                self.assertIn(b'aria-label="Footer advertisement"', book.data)
            headers = {'Sec-CH-Viewport-Width': '390'}
            # Transactional/admin pages stay ad-free.
            for url in ('/store/cart', '/store/checkout/cancel', '/admin/store/preview',
                        '/store/shelf/antique'):
                self.assertNotIn(b'aria-label="Footer advertisement"',
                                 client.get(url, headers=headers, base_url=self.host).data,
                                 url)
            # A signed-in member browsing the public store still sees the ads:
            # it is a public page either way.
            with client.session_transaction(base_url=self.host) as session:
                session['member_logged_in'] = True
            self.assertEqual(
                client.get('/store/shelf/new', headers=headers,
                           base_url=self.host).data.count(b'https://bauval.org/22/'), 2)


if __name__ == '__main__':
    unittest.main()
