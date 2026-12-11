import unittest
from unittest.mock import patch
from test_membership_pause import app


class DirectBannerTests(unittest.TestCase):
    def test_public_allowlist_and_exclusions(self):
        main = 'https://www.snyderscriptorium.com'
        client = app.test_client()
        with patch.dict('os.environ', PUBLIC_BANNER_ADS='1'):
            for url in ('/', '/blog', '/store'):
                response = client.get(url, base_url=main)
                self.assertIn(b'https://bauval.org/22/', response.data)
            for url in ('/contact','/services','/admin/login','/store/cart','/store/checkout/cancel','/kwsnyderwriting/membership','/kwsnyderwriting/login','/kwsnyderwriting/short-stories','/search?q=book','/api/banner-frame/desktop'):
                response = client.get(url, base_url=main, follow_redirects=True)
                self.assertNotIn(b'https://bauval.org/22/', response.data, url)
            self.assertNotIn(b'https://bauval.org/22/', client.get('/', base_url='https://www.kwsnyderwriting.com').data)
            with client.session_transaction() as session:
                session['member_logged_in'] = True
            self.assertNotIn(b'https://bauval.org/22/', client.get('/').data)
        with patch.dict('os.environ', PUBLIC_BANNER_ADS='0'):
            self.assertNotIn(b'https://bauval.org/22/', client.get('/', base_url=main).data)
