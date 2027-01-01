import unittest
from test_membership_pause import app

import store


class LiteralFooterTests(unittest.TestCase):
    host = 'https://www.snyderscriptorium.com'
    desktop = {'Sec-CH-Viewport-Width': '1280'}
    mobile = {'Sec-CH-Viewport-Width': '390'}

    def setUp(self):
        self.conn = store.get_db()
        self.conn.execute(
            "INSERT INTO published_posts (title, category, category_name, content, "
            "date_published, access_level) VALUES (?, 'journalism', 'Journalism', "
            "'<p>Fixture body.</p>', '12/19/2026', 'public')",
            ('Banner Fixture Post',),
        )
        self.post_id = self.conn.execute(
            "SELECT id FROM published_posts WHERE title = 'Banner Fixture Post'"
        ).fetchone()['id']
        self.conn.execute(
            "INSERT INTO store_products (title, slug, category, status, "
            "stock_quantity, date_created, date_updated) VALUES "
            "('Banner Fixture Book', 'banner-fixture-book', 'New', 'active', 1, '', '')"
        )
        self.conn.commit()
        self.addCleanup(self.cleanup_fixtures)

    def cleanup_fixtures(self):
        self.conn.execute("DELETE FROM published_posts WHERE id = ?", (self.post_id,))
        self.conn.execute("DELETE FROM store_products WHERE slug = 'banner-fixture-book'")
        self.conn.commit()
        self.conn.close()

    def test_plain_snippet_no_sandbox_cage(self):
        with app.test_client() as c:
            # Desktop width -> plain leaderboard snippet, direct script tag.
            r = c.get('/', base_url=self.host, headers=self.desktop)
            self.assertIn(b'<script data-cfasync="false" src="https://bauval.org/22/87d70676bc34642d33ed29147218a06c"></script>', r.data)
            self.assertIn(b"'width' : 728", r.data)
            # Mobile width -> plain mobile snippet.
            r = c.get('/', base_url=self.host, headers=self.mobile)
            self.assertIn(b'<script data-cfasync="false" src="https://bauval.org/22/c0d16a6c788000a64dcdc7011afd4972"></script>', r.data)
            self.assertIn(b"'width' : 320", r.data)
            # No width hint -> mobile unit still serves.
            r = c.get('/', base_url=self.host)
            self.assertIn(b'https://bauval.org/22/c0d16a6c788000a64dcdc7011afd4972', r.data)
            # The sandbox cage must never come back.
            for route in ('/', '/blog', '/store'):
                data = c.get(route, base_url=self.host, headers=self.desktop).data
                self.assertNotIn(b'sandbox=', data, route)
                self.assertNotIn(b'data:text/html', data, route)
                self.assertNotIn(b'srcdoc', data, route)
                self.assertNotIn(b'%3Cscript', data, route)

    def test_footer_banner_on_every_public_page(self):
        routes = (
            '/', '/about', '/blog', '/blog/journalism', '/blog/bookcurations',
            '/blog/bookreviews', '/blog/curiosity_cabinet', '/blog/astrology',
            f'/blog/post/{self.post_id}', '/find-us', '/contact', '/services',
            '/merch', '/search?q=book', '/scriptsmith-beta',
        )
        with app.test_client() as c:
            for route in routes:
                for headers in (self.desktop, self.mobile, {}):
                    r = c.get(route, base_url=self.host, headers=headers)
                    self.assertEqual(r.status_code, 200, route)
                    # Every article also carries the side unit; the page only
                    # loads it in the sidebar layout.
                    side = route.startswith('/blog/post/') or route == '/blog/journalism'
                    # Articles also end with the 300x250.
                    article = route.startswith('/blog/post/')
                    self.assertEqual(r.data.count(b'https://bauval.org/22/'), 1 + side + article,
                                     (route, headers))
                    self.assertEqual(r.data.count(b'https://bauval.org/22/deea84'), int(article),
                                     (route, headers))
                    self.assertIn(b'aria-label="Footer advertisement"', r.data, route)
                    self.assertIn(b'reader-support.js', r.data, route)
                    self.assertNotIn(b'aria-label="Top advertisement"', r.data, route)

    def test_bookstore_pages_get_top_and_bottom_banners(self):
        routes = ('/store', '/store/shelf/new', '/store/book/banner-fixture-book')
        with app.test_client() as c:
            for route in routes:
                for headers in (self.desktop, self.mobile, {}):
                    r = c.get(route, base_url=self.host, headers=headers)
                    self.assertEqual(r.status_code, 200, route)
                    self.assertEqual(r.data.count(b'https://bauval.org/22/'), 2,
                                     (route, headers))
                    top = r.data.index(b'aria-label="Top advertisement"')
                    footer = r.data.index(b'aria-label="Footer advertisement"')
                    self.assertLess(top, footer, route)
                    # Top is always the mobile unit; footer is the leaderboard
                    # on desktop and the rectangle otherwise (distinct units).
                    self.assertIn(b'https://bauval.org/22/c0d16a6c788000a64dcdc7011afd4972', r.data)
                    if headers is self.desktop:
                        self.assertIn(b'https://bauval.org/22/87d70676bc34642d33ed29147218a06c', r.data)
                    else:
                        self.assertIn(b'<script data-cfasync="false" src="https://bauval.org/22/deea84c50e40e79d8b5699e36ae3a7cd"></script>', r.data)

    def test_non_public_pages_stay_ad_free(self):
        with app.test_client() as c:
            for route in ('/store/cart', '/store/checkout/cancel', '/store/unsubscribe',
                          '/admin/login', '/admin', '/kwsnyderwriting/login'):
                data = c.get(route, base_url=self.host, headers=self.desktop).data
                self.assertNotIn(b'bauval.org', data, route)
                self.assertNotIn(b'reader-support.js', data, route)
            self.assertNotIn(b'bauval.org', c.get('/', base_url='https://www.kwsnyderwriting.com', headers=self.desktop).data)


if __name__ == '__main__':
    unittest.main()
