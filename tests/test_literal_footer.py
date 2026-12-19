import unittest
from test_membership_pause import app


class LiteralFooterTests(unittest.TestCase):
    def test_plain_snippet_no_sandbox_cage(self):
        host = 'https://www.snyderscriptorium.com'
        with app.test_client() as c:
            # Desktop width -> plain leaderboard snippet, direct script tag.
            r = c.get('/', base_url=host, headers={'Sec-CH-Viewport-Width': '1280'})
            self.assertIn(b'<script data-cfasync="false" src="https://bauval.org/22/87d70676bc34642d33ed29147218a06c"></script>', r.data)
            self.assertIn(b"'width' : 728", r.data)
            # Mobile width -> plain mobile snippet.
            r = c.get('/', base_url=host, headers={'Sec-CH-Viewport-Width': '390'})
            self.assertIn(b'<script data-cfasync="false" src="https://bauval.org/22/c0d16a6c788000a64dcdc7011afd4972"></script>', r.data)
            self.assertIn(b"'width' : 320", r.data)
            # No width hint -> mobile unit still serves (c5dd3ac eligibility).
            r = c.get('/', base_url=host)
            self.assertIn(b'https://bauval.org/22/c0d16a6c788000a64dcdc7011afd4972', r.data)
            # Bookstore home: top mobile banner + footer rectangle, both plain.
            r = c.get('/store', base_url=host, headers={'Sec-CH-Viewport-Width': '390'})
            self.assertIn(b'https://bauval.org/22/c0d16a6c788000a64dcdc7011afd4972', r.data)
            self.assertIn(b'<script data-cfasync="false" src="https://bauval.org/22/deea84c50e40e79d8b5699e36ae3a7cd"></script>', r.data)
            self.assertIn(b"'width' : 300", r.data)
            # The sandbox cage must never come back.
            for route in ('/', '/blog', '/store'):
                data = c.get(route, base_url=host, headers={'Sec-CH-Viewport-Width': '1280'}).data
                self.assertNotIn(b'sandbox=', data, route)
                self.assertNotIn(b'data:text/html', data, route)
                self.assertNotIn(b'srcdoc', data, route)
                self.assertNotIn(b'%3Cscript', data, route)
            # Non-eligible pages / other domain stay ad-free.
            for route in ('/store/cart', '/admin/login'):
                self.assertNotIn(b'bauval.org', c.get(route, base_url=host, headers={'Sec-CH-Viewport-Width': '1280'}).data)
            self.assertNotIn(b'bauval.org', c.get('/', base_url='https://www.kwsnyderwriting.com', headers={'Sec-CH-Viewport-Width': '1280'}).data)
